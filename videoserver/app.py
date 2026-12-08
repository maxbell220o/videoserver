#!/usr/bin/env python3
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlparse, urlsplit, urlunsplit

import yt_dlp
from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, session
from waitress import serve

BASE_DIR = Path(__file__).resolve().parent
MEDIA_DIR = Path(os.environ.get("VIDEO_DIR", str(BASE_DIR / "media"))).resolve()
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE_DIR / "data"))).resolve()
DOWNLOADS_FILE = DATA_DIR / "downloads.json"
RCLONE_CONFIG_FILE = DATA_DIR / "rclone.conf"
ADMIN_OPTIONS_FILE = DATA_DIR / "options.json"
SESSION_SECRET_FILE = DATA_DIR / "session.key"
RCLONE_BINARY = os.environ.get("RCLONE_BINARY", "rclone")
RCLONE_RC_ADDRESS = "http://127.0.0.1:5579/"
MAX_LOCAL_STORAGE_BYTES = 5_000_000_000
EMPTY_SOURCE_MESSAGE = (
    "Die Videoquelle hat eine leere Datei geliefert. Prüfe, ob die URL direkt "
    "zu einer einzelnen, öffentlich abspielbaren Folge führt. Manche Inhalte "
    "sind für den Downloader nicht verfügbar."
)
VIDEO_EXTENSIONS = {".mp4"}
DOWNLOADS_LOCK = threading.RLock()
DOWNLOAD_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video-download")
ICLOUD_AUTH_LOCK = threading.RLock()
RCLONE_RC_LOCK = threading.Lock()
RCLONE_RC_PROCESS = None
PENDING_ICLOUD_AUTH = None

MEDIA_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.logger.setLevel(logging.INFO)
app.secret_key = os.environ.get("FLASK_SECRET_KEY")
if not app.secret_key:
    if SESSION_SECRET_FILE.is_file():
        app.secret_key = SESSION_SECRET_FILE.read_text(encoding="ascii").strip()
    else:
        app.secret_key = secrets.token_hex(32)
        SESSION_SECRET_FILE.write_text(app.secret_key, encoding="ascii")
        SESSION_SECRET_FILE.chmod(0o600)
app.config.update(
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

LOG_URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+")
SENSITIVE_HEADER_PATTERN = re.compile(
    r"(?i)(\b(?:authorization|cookie|set-cookie|api-auth|x-api-key|x-auth-token)\s*:\s*).+"
)
SENSITIVE_VALUE_PATTERN = re.compile(
    r"(?i)\b(password|passwd|(?:access|refresh)[_-]?token|token|secret|"
    r"session(?:[_-]?(?:token|id))?|api[-_]?key|client[_-]?secret)\b"
    r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)


def redact_log_text(value):
    text = str(value)

    def redact_url(match):
        raw_url = match.group(0)
        trailing = ""
        while raw_url and raw_url[-1] in ".,);]":
            trailing = raw_url[-1] + trailing
            raw_url = raw_url[:-1]
        try:
            parsed = urlsplit(raw_url)
            host = parsed.hostname or ""
            if parsed.port:
                host = f"{host}:{parsed.port}"
            query = "[redacted]" if parsed.query else ""
            safe_url = urlunsplit((parsed.scheme, host, parsed.path, query, ""))
        except ValueError:
            safe_url = "[URL redacted]"
        return safe_url + trailing

    text = LOG_URL_PATTERN.sub(redact_url, text)
    text = SENSITIVE_HEADER_PATTERN.sub(r"\1[redacted]", text)
    return SENSITIVE_VALUE_PATTERN.sub(r"\1\2[redacted]", text)


class YtDlpLogger:
    def __init__(self, download_id):
        self.download_id = download_id

    def debug(self, message):
        app.logger.info("yt-dlp[%s] %s", self.download_id, redact_log_text(message))

    def warning(self, message):
        app.logger.warning("yt-dlp[%s] %s", self.download_id, redact_log_text(message))

    def error(self, message):
        app.logger.error("yt-dlp[%s] %s", self.download_id, redact_log_text(message))


def ingress_base_path():
    return request.headers.get("X-Ingress-Path", "").rstrip("/")


def read_admin_credentials():
    if not ADMIN_OPTIONS_FILE.is_file():
        return "", ""
    try:
        options = json.loads(ADMIN_OPTIONS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        app.logger.error("Die Add-on-Konfiguration kann nicht gelesen werden: %s", exc)
        return "", ""
    if not isinstance(options, dict):
        app.logger.error("Die Add-on-Konfiguration hat ein ungültiges Format.")
        return "", ""
    return str(options.get("admin_username") or ""), str(options.get("admin_password") or "")


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin_authenticated"):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Admin-Anmeldung erforderlich."}), 401
            return render_template(
                "login.html",
                base_path=ingress_base_path(),
                error="",
            ), 401
        return view(*args, **kwargs)
    return wrapped


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_downloads():
    with DOWNLOADS_LOCK:
        if not DOWNLOADS_FILE.exists():
            return []
        try:
            data = json.loads(DOWNLOADS_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            app.logger.error("Die Download-Liste ist ungültig: %s", exc)
            raise RuntimeError("Die Download-Liste kann nicht gelesen werden.") from exc
        if not isinstance(data, list):
            app.logger.error("Die Download-Liste muss eine JSON-Liste sein.")
            raise RuntimeError("Die Download-Liste hat ein ungültiges Format.")
        return data


def write_downloads(items):
    with DOWNLOADS_LOCK:
        temporary = DOWNLOADS_FILE.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(DOWNLOADS_FILE)


def local_media_size_bytes():
    return sum(
        path.stat().st_size
        for path in MEDIA_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
    )


def update_download(download_id, changes):
    with DOWNLOADS_LOCK:
        items = read_downloads()
        item = next((entry for entry in items if entry.get("id") == download_id), None)
        if item is None:
            return
        previous_status = item.get("status")
        item.update(changes)
        item["updated_at"] = now()
        write_downloads(items)
        if item.get("status") != previous_status:
            app.logger.info(
                "Download %s: Status %s -> %s",
                download_id,
                previous_status or "unbekannt",
                item.get("status"),
            )


def icloud_is_configured():
    if not RCLONE_CONFIG_FILE.is_file():
        return False
    try:
        return "[icloud]" in RCLONE_CONFIG_FILE.read_text(encoding="utf-8")
    except OSError:
        app.logger.exception("Die iCloud-Konfiguration kann nicht gelesen werden.")
        return False


def ensure_rclone_rc():
    global RCLONE_RC_PROCESS
    with RCLONE_RC_LOCK:
        if RCLONE_RC_PROCESS is None or RCLONE_RC_PROCESS.poll() is not None:
            RCLONE_RC_PROCESS = subprocess.Popen(
                [
                    RCLONE_BINARY, "rcd",
                    "--rc-addr", "127.0.0.1:5579",
                    "--rc-no-auth",
                    "--config", str(RCLONE_CONFIG_FILE),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if RCLONE_RC_PROCESS.poll() is not None:
                raise RuntimeError("Der iCloud-Verbindungsdienst konnte nicht gestartet werden.")
            try:
                with urlopen(
                    Request(
                        RCLONE_RC_ADDRESS + "rc/noop",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                    ),
                    timeout=1,
                ):
                    return
            except (OSError, URLError):
                time.sleep(0.1)
        raise RuntimeError("Der iCloud-Verbindungsdienst antwortet nicht.")


def rclone_rc_call(endpoint, payload):
    ensure_rclone_rc()
    request_data = json.dumps(payload).encode("utf-8")
    try:
        with urlopen(
            Request(
                RCLONE_RC_ADDRESS + endpoint,
                data=request_data,
                headers={"Content-Type": "application/json"},
            ),
            timeout=120,
        ) as response:
            result = json.loads(response.read().decode("utf-8") or "{}")
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error", "")
        except (json.JSONDecodeError, AttributeError):
            detail = ""
        raise RuntimeError(detail or "Die iCloud-Anmeldung ist fehlgeschlagen.") from exc
    except (OSError, URLError, json.JSONDecodeError) as exc:
        raise RuntimeError("Der iCloud-Verbindungsdienst ist nicht erreichbar.") from exc
    return result


def run_rclone_config(action, apple_id, password, state=None, code=None):
    payload = {
        "name": "icloud",
        "parameters": {
            "service": "drive",
            "apple_id": apple_id,
            "password": password,
        },
        "opt": {"nonInteractive": True},
    }
    if action == "create":
        payload["type"] = "iclouddrive"
    else:
        payload["opt"].update({
            "continue": True,
            "state": state,
            "result": code,
        })
    try:
        response = rclone_rc_call(f"config/{action}", payload)
    except RuntimeError as exc:
        detail = str(exc)
        for secret in (apple_id, password):
            if secret:
                detail = detail.replace(secret, "[geschützt]")
        raise RuntimeError(detail) from exc
    finally:
        if RCLONE_CONFIG_FILE.exists():
            RCLONE_CONFIG_FILE.chmod(0o600)
    state = response.get("State")
    if state:
        if RCLONE_CONFIG_FILE.exists():
            RCLONE_CONFIG_FILE.chmod(0o600)
        return {
            "needs_2fa": True,
            "state": state,
            "prompt": (response.get("Option") or {}).get("Help") or "Gib den von Apple gesendeten Bestätigungscode ein.",
            "error": response.get("Error") or "",
        }
    if response.get("Error"):
        raise RuntimeError(str(response["Error"]))
    if not icloud_is_configured():
        raise RuntimeError("Rclone hat keine iCloud-Konfiguration gespeichert.")
    RCLONE_CONFIG_FILE.chmod(0o600)
    return {"needs_2fa": False}


def start_icloud_auth(apple_id, password):
    global PENDING_ICLOUD_AUTH
    if not apple_id or not password:
        raise ValueError("Apple-ID und Passwort müssen angegeben werden.")

    with ICLOUD_AUTH_LOCK:
        PENDING_ICLOUD_AUTH = None
        RCLONE_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        response = run_rclone_config("create", apple_id, password)
        if response["needs_2fa"]:
            PENDING_ICLOUD_AUTH = {
                "apple_id": apple_id,
                "password": password,
                "state": response["state"],
            }
        else:
            PENDING_ICLOUD_AUTH = None
    return response


def complete_icloud_auth(code):
    global PENDING_ICLOUD_AUTH
    with ICLOUD_AUTH_LOCK:
        pending = PENDING_ICLOUD_AUTH
        if not pending:
            raise ValueError("Bitte starte zuerst die iCloud-Anmeldung erneut.")
        if not code or len(code) > 64:
            raise ValueError("Bitte gib den Apple-Bestätigungscode ein.")
        if not re.fullmatch(r"(?:\d{4,8}|sms)", code, flags=re.IGNORECASE):
            raise ValueError("Gib den Apple-Code ein oder „sms“, falls Apple einen SMS-Code senden soll.")

        response = run_rclone_config(
            "update",
            pending["apple_id"],
            pending["password"],
            pending["state"],
            code.lower() if code.lower() == "sms" else code,
        )
        if response["needs_2fa"]:
            PENDING_ICLOUD_AUTH["state"] = response["state"]
        else:
            PENDING_ICLOUD_AUTH = None
    return response


def upload_to_icloud(download_id, filepath):
    if not icloud_is_configured():
        raise RuntimeError("iCloud Drive ist noch nicht verbunden.")
    target = f"icloud:Video Server/{Path(filepath).name}"
    update_download(download_id, {
        "status": "uploading",
        "progress": 100,
        "icloud_synced": False,
        "message": "Video fertig. Wird jetzt in iCloud Drive gespeichert.",
    })
    try:
        result = subprocess.run(
            [
                RCLONE_BINARY, "copyto",
                str(filepath), target,
                "--config", str(RCLONE_CONFIG_FILE),
                "--retries", "2",
                "--low-level-retries", "3",
            ],
            capture_output=True,
            text=True,
            timeout=6 * 60 * 60,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        update_download(download_id, {
            "status": "error",
            "icloud_synced": False,
            "message": "Der iCloud-Upload hat das Zeitlimit überschritten.",
        })
        raise RuntimeError("Der iCloud-Upload hat das Zeitlimit überschritten.") from exc
    except OSError as exc:
        update_download(download_id, {
            "status": "error",
            "icloud_synced": False,
            "message": "Der iCloud-Upload konnte nicht gestartet werden. Prüfe die Add-on-Installation.",
        })
        raise RuntimeError("Der iCloud-Upload konnte nicht gestartet werden.") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        error = f"Upload zu iCloud Drive fehlgeschlagen: {detail[-300:] or 'Unbekannter Fehler.'}"
        update_download(download_id, {
            "status": "error",
            "icloud_synced": False,
            "message": error,
        })
        raise RuntimeError(error)
    update_download(download_id, {
        "status": "done",
        "icloud_synced": True,
        "message": "In iCloud Drive gespeichert und in der Mediathek verfügbar.",
    })


def validate_video_url(value):
    url = value.strip() if isinstance(value, str) else ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return url


def download_video(download_id, url):
    app.logger.info(
        "Video-Download %s gestartet: %s",
        download_id,
        redact_log_text(url),
    )
    update_download(download_id, {"status": "downloading", "message": "Download wird vorbereitet."})
    used_bytes = local_media_size_bytes()
    available_bytes = MAX_LOCAL_STORAGE_BYTES - used_bytes
    if available_bytes <= 0:
        message = (
            "Der lokale Videospeicher auf dem Raspberry Pi ist voll (5 GB). "
            "Lösche dort ein Video, bevor du ein weiteres herunterlädst."
        )
        update_download(download_id, {
            "status": "error",
            "icloud_synced": False,
            "message": message,
        })
        return
    existing_media_paths = {
        path.resolve()
        for path in MEDIA_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
    }
    last_progress_log_at = [0.0]

    def report_progress(info):
        if info.get("status") == "downloading":
            total = info.get("total_bytes") or info.get("total_bytes_estimate") or 0
            downloaded = info.get("downloaded_bytes") or 0
            if downloaded > available_bytes:
                raise yt_dlp.utils.DownloadError(
                    "Das Video passt nicht in den noch verfügbaren lokalen Speicher "
                    "auf dem Raspberry Pi (insgesamt maximal 5 GB)."
                )
            progress = round(min(100, downloaded * 100 / total), 1) if total else 0
            update_download(download_id, {
                "progress": progress,
                "downloaded_bytes": downloaded,
                "total_bytes": total,
                "speed_bytes_per_second": info.get("speed") or 0,
                "eta_seconds": info.get("eta"),
                "title": (info.get("info_dict") or {}).get("title") or info.get("filename", ""),
                "message": "Video wird heruntergeladen.",
            })
            current_time = time.monotonic()
            if current_time - last_progress_log_at[0] >= 10 or (total and downloaded >= total):
                last_progress_log_at[0] = current_time
                app.logger.info(
                    "Download %s Fortschritt: %s/%s Bytes, %.1f%%, Geschwindigkeit %s B/s, "
                    "Restzeit %s Sekunden, Fragment %s/%s",
                    download_id,
                    downloaded,
                    total or "unbekannt",
                    progress,
                    info.get("speed") or 0,
                    info.get("eta") if info.get("eta") is not None else "unbekannt",
                    info.get("fragment_index") or "unbekannt",
                    info.get("fragment_count") or "unbekannt",
                )
        elif info.get("status") == "finished":
            app.logger.info("Download %s: Video-Stream vollständig empfangen.", download_id)
            update_download(download_id, {
                "progress": 100,
                "message": "Download abgeschlossen, MP4 wird vorbereitet.",
            })

    options = {
        "format": "best[ext=mp4]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        "merge_output_format": "mp4",
        "recodevideo": "mp4",
        "noplaylist": True,
        "windowsfilenames": True,
        "restrictfilenames": True,
        "max_filesize": available_bytes,
        "overwrites": False,
        "outtmpl": str(MEDIA_DIR / "%(title).180B [%(id)s].%(ext)s"),
        "progress_hooks": [report_progress],
        "logger": YtDlpLogger(download_id),
        "verbose": True,
        "quiet": True,
        "no_warnings": False,
    }

    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(url, download=True)
            if not info:
                raise RuntimeError("yt-dlp hat keine Videodaten zurückgegeben.")
            filepath = info.get("filepath")
            if not filepath:
                filepath = downloader.prepare_filename(info)
                if Path(filepath).suffix.lower() != ".mp4":
                    filepath = str(Path(filepath).with_suffix(".mp4"))
        if not Path(filepath).is_file():
            raise FileNotFoundError("Die fertige MP4-Datei wurde nicht gefunden.")
        if local_media_size_bytes() > MAX_LOCAL_STORAGE_BYTES:
            app.logger.error("Der lokale Videospeicher hat die Grenze von 5 GB überschritten.")
            output_path = Path(filepath)
            if output_path.resolve() not in existing_media_paths:
                try:
                    output_path.unlink()
                except OSError:
                    app.logger.exception("Die zu große lokale Videodatei konnte nicht entfernt werden.")
            raise RuntimeError(
                "Das fertige Video überschreitet die lokale Speichergrenze von 5 GB "
                "auf dem Raspberry Pi."
            )
        update_download(download_id, {
            "status": "uploading",
            "progress": 100,
            "title": info.get("title") or Path(filepath).stem,
            "file": Path(filepath).name,
            "message": "Video fertig. Wird jetzt in iCloud Drive gespeichert.",
        })
        upload_to_icloud(download_id, filepath)
    except Exception as exc:
        app.logger.error(
            "Video-Download %s fehlgeschlagen: %s\n%s",
            download_id,
            redact_log_text(exc),
            redact_log_text(traceback.format_exc()),
        )
        message = redact_log_text(exc)[:500] or "Download oder iCloud-Upload fehlgeschlagen."
        if "downloaded file is empty" in message.lower():
            message = EMPTY_SOURCE_MESSAGE
        update_download(download_id, {
            "status": "error",
            "icloud_synced": False,
            "message": message,
        })


def recover_interrupted_downloads():
    items = read_downloads()
    changed = False
    for item in items:
        if item.get("status") in {"queued", "downloading", "uploading"}:
            item.update({
                "status": "error",
                "message": "Der Server wurde während Download oder iCloud-Upload neu gestartet. Bitte erneut versuchen.",
                "updated_at": now(),
            })
            changed = True
        elif (
            item.get("status") == "error"
            and "downloaded file is empty" in str(item.get("message") or "").lower()
        ):
            item.update({
                "message": EMPTY_SOURCE_MESSAGE,
                "updated_at": now(),
            })
            changed = True
    if changed:
        write_downloads(items)


def list_media():
    media = []
    downloads = read_downloads()
    for path in MEDIA_DIR.iterdir():
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
            stat = path.stat()
            media.append({
                "name": path.name,
                "title": path.stem,
                "size": stat.st_size,
                "updated_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds"),
                "icloud_synced": any(
                    item.get("file") == path.name and item.get("icloud_synced")
                    for item in downloads
                ),
            })
    return sorted(media, key=lambda item: item["updated_at"], reverse=True)


@app.get("/")
def index():
    return render_template("index.html", base_path=ingress_base_path())


@app.get("/admin")
@admin_required
def admin():
    return render_template("admin.html", base_path=ingress_base_path())


@app.route("/login", methods=["GET", "POST"])
def login():
    base_path = ingress_base_path()
    error = ""
    if request.method == "POST":
        configured_username, configured_password = read_admin_credentials()
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        authenticated = False
        if not configured_username or not configured_password:
            error = "Lege zuerst Admin-Benutzername und Passwort in der Add-on-Konfiguration fest."
        else:
            username_matches = hmac.compare_digest(
                username.encode("utf-8"),
                configured_username.encode("utf-8"),
            )
            password_matches = hmac.compare_digest(
                password.encode("utf-8"),
                configured_password.encode("utf-8"),
            )
            authenticated = username_matches and password_matches
        if authenticated:
            session.clear()
            session["admin_authenticated"] = True
            session.permanent = True
            return redirect(f"{base_path}/admin")
        if not error:
            error = "Benutzername oder Passwort ist falsch."
    return render_template("login.html", base_path=base_path, error=error), 401 if error else 200


@app.post("/logout")
def logout():
    session.clear()
    return redirect(f"{ingress_base_path()}/")


@app.get("/api/status")
def api_status():
    return jsonify({
        "media": list_media(),
        "local_storage_used": local_media_size_bytes(),
        "local_storage_limit": MAX_LOCAL_STORAGE_BYTES,
    })


@app.get("/api/admin/status")
@admin_required
def api_admin_status():
    return jsonify({
        "downloads": read_downloads(),
        "local_storage_used": local_media_size_bytes(),
        "local_storage_limit": MAX_LOCAL_STORAGE_BYTES,
        "icloud_configured": icloud_is_configured(),
        "icloud_auth_pending": PENDING_ICLOUD_AUTH is not None,
    })


@app.post("/api/download")
@admin_required
def api_download():
    payload = request.get_json(silent=True) or {}
    url = validate_video_url(payload.get("url") if isinstance(payload, dict) else None)
    if not url:
        return jsonify({"ok": False, "error": "Bitte eine gültige Video-URL mit http:// oder https:// eingeben."}), 400
    if local_media_size_bytes() >= MAX_LOCAL_STORAGE_BYTES:
        return jsonify({
            "ok": False,
            "error": "Der lokale Videospeicher auf dem Raspberry Pi ist voll (5 GB). "
            "Lösche dort ein Video, bevor du ein weiteres herunterlädst.",
        }), 507

    item = {
        "id": uuid.uuid4().hex,
        "url": url,
        "title": "",
        "file": "",
        "status": "queued",
        "progress": 0,
        "message": "Wartet auf den Download.",
        "created_at": now(),
        "updated_at": now(),
    }
    items = read_downloads()
    items.insert(0, item)
    write_downloads(items)
    DOWNLOAD_EXECUTOR.submit(download_video, item["id"], url)
    return jsonify({"ok": True, "download": item}), 202


@app.post("/api/icloud/setup")
@admin_required
def api_icloud_setup():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "Ungültige Anmeldedaten."}), 400
    apple_id = str(payload.get("apple_id") or "").strip()
    password = str(payload.get("password") or "")
    try:
        result = start_icloud_auth(apple_id, password)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        app.logger.error("Die iCloud-Anmeldung konnte nicht gestartet werden: %s", exc)
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, **result})


@app.post("/api/icloud/verify")
@admin_required
def api_icloud_verify():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "Ungültiger Bestätigungscode."}), 400
    code = str(payload.get("code") or "").strip()
    try:
        result = complete_icloud_auth(code)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        app.logger.error("Die iCloud-Bestätigung ist fehlgeschlagen: %s", exc)
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, **result})


@app.post("/api/icloud/upload/<download_id>")
@admin_required
def api_icloud_upload(download_id):
    items = read_downloads()
    item = next((entry for entry in items if entry.get("id") == download_id), None)
    if not item or not item.get("file"):
        return jsonify({"ok": False, "error": "Kein heruntergeladenes Video zum Synchronisieren gefunden."}), 404
    if item.get("status") == "uploading":
        return jsonify({"ok": False, "error": "Der iCloud-Upload läuft bereits."}), 409
    target = (MEDIA_DIR / item["file"]).resolve()
    if target.parent != MEDIA_DIR.resolve() or not target.is_file() or target.suffix.lower() != ".mp4":
        return jsonify({"ok": False, "error": "Die MP4-Datei wurde nicht gefunden."}), 404
    DOWNLOAD_EXECUTOR.submit(upload_to_icloud, download_id, target)
    return jsonify({"ok": True}), 202


@app.get("/media/<path:filename>")
def media_file(filename):
    if Path(filename).suffix.lower() not in VIDEO_EXTENSIONS:
        return jsonify({"error": "Nur MP4-Dateien sind verfügbar."}), 404
    return send_from_directory(
        MEDIA_DIR,
        filename,
        mimetype=mimetypes.guess_type(filename)[0] or "video/mp4",
        as_attachment=request.args.get("download") == "1",
        conditional=True,
    )


recover_interrupted_downloads()

if __name__ == "__main__":
    serve(app, host="0.0.0.0", port=5000, threads=8)
