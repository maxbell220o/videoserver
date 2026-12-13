#!/usr/bin/env python3
import hmac
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlparse, urlsplit, urlunsplit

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
    media_size = sum(
        path.stat().st_size
        for path in MEDIA_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
    )
    return media_size + directory_size_bytes(MEDIA_DIR / ".staging")


def directory_size_bytes(directory):
    if not directory.is_dir():
        return 0
    return sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())


def parse_timestamp(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def media_activity_timestamp(path, downloads):
    activity = path.stat().st_mtime
    for item in downloads:
        if item.get("file") != path.name:
            continue
        for field in ("icloud_uploaded_at", "last_viewed_at"):
            timestamp = parse_timestamp(item.get(field))
            if timestamp is not None:
                activity = max(activity, timestamp)
    return activity


def ensure_local_media_capacity():
    skipped = set()
    with DOWNLOADS_LOCK:
        while local_media_size_bytes() > MAX_LOCAL_STORAGE_BYTES:
            downloads = read_downloads()
            candidates = []
            for path in MEDIA_DIR.iterdir():
                if (
                    not path.is_file()
                    or path.suffix.lower() not in VIDEO_EXTENSIONS
                    or path.name in skipped
                ):
                    continue
                records = [
                    item for item in downloads
                    if item.get("file") == path.name and item.get("icloud_synced") is True
                ]
                if records:
                    candidates.append((media_activity_timestamp(path, records), path, records))
            if not candidates:
                return False

            _, oldest_path, matching_records = min(candidates, key=lambda entry: entry[0])
            try:
                oldest_path.unlink()
            except OSError:
                app.logger.exception(
                    "Die lokale Videokopie %s konnte nicht für Speicherplatz entfernt werden.",
                    oldest_path.name,
                )
                skipped.add(oldest_path.name)
                continue

            removed_at = now()
            for item in matching_records:
                item["local_removed_at"] = removed_at
            write_downloads(downloads)
            app.logger.info(
                "Lokale Cache-Kopie %s entfernt; die iCloud-Kopie bleibt erhalten.",
                oldest_path.name,
            )
    return True


def probe_video_duration(filepath):
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(filepath),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        detail = redact_log_text((result.stderr or result.stdout or "").strip())
        raise RuntimeError(f"ffprobe konnte das Video nicht prüfen: {detail[-300:]}")
    try:
        duration = float(result.stdout.strip())
    except ValueError as exc:
        raise RuntimeError("ffprobe konnte keine Videodauer ermitteln.") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("Die fertige Videodatei hat keine gültige Laufzeit.")
    return duration


def validate_video_duration(expected_duration, actual_duration):
    if (
        expected_duration is not None
        and expected_duration >= 60
        and actual_duration < expected_duration * 0.9
        and expected_duration - actual_duration > 30
    ):
        raise RuntimeError(
            "Die heruntergeladene Datei ist deutlich kürzer als die Quelle "
            f"({actual_duration:.0f} statt {expected_duration:.0f} Sekunden)."
        )


def compress_video(filepath, progress_callback=None):
    if filepath.suffix.lower() != ".mp4":
        return False
    temporary = filepath.with_name(f".{filepath.stem}.compressed.mp4")
    try:
        duration = probe_video_duration(filepath)
        process = subprocess.Popen(
            [
                "ffmpeg", "-nostdin", "-y", "-i", str(filepath),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
                "-progress", "pipe:1", "-nostats", str(temporary),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        started_at = time.monotonic()
        last_progress = -1
        for line in process.stdout or []:
            if line.startswith("out_time_ms=") and duration > 0:
                try:
                    progress = min(
                        100,
                        max(0, round(float(line.split("=", 1)[1]) / 1_000_000 / duration * 100, 1)),
                    )
                    if progress != last_progress and progress_callback:
                        progress_callback(progress)
                        last_progress = progress
                except ValueError:
                    pass
            if time.monotonic() - started_at > 900:
                process.kill()
                break
        process.wait(timeout=30)
        if (
            process.returncode != 0
            or not temporary.exists()
            or temporary.stat().st_size >= filepath.stat().st_size
        ):
            return False
        if progress_callback:
            progress_callback(100)
        os.replace(temporary, filepath)
        return True
    finally:
        temporary.unlink(missing_ok=True)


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
        "icloud_uploaded_at": now(),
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


def parse_ytdlp_progress(line):
    marker = "VIDEOSERVER_PROGRESS="
    if marker not in line:
        return None
    fields = line.split(marker, 1)[1].strip().split("|")
    if len(fields) != 6:
        return None

    def number(value):
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        return parsed if math.isfinite(parsed) else None

    percent = number(fields[0].strip().rstrip("%"))
    downloaded = number(fields[1])
    total = number(fields[2]) or number(fields[3])
    speed = number(fields[4])
    eta = number(fields[5])
    return {
        "progress": round(min(100, max(0, percent)), 1) if percent is not None else 0,
        "downloaded_bytes": int(downloaded) if downloaded is not None else 0,
        "total_bytes": int(total) if total is not None else 0,
        "speed_bytes_per_second": speed or 0,
        "eta_seconds": int(eta) if eta is not None else None,
    }


def parse_episode_title(title):
    patterns = (
        re.compile(
            r"^(?P<series>.+?)[ ._-]+S(?P<season>\d{1,2})E(?P<episode>\d{1,3})(?:$|[ ._-])",
            re.IGNORECASE,
        ),
        re.compile(
            r"^(?P<series>.+?)[ ._-]+(?P<season>\d{1,2})x(?P<episode>\d{1,3})(?:$|[ ._-])",
            re.IGNORECASE,
        ),
        re.compile(
            r"^(?P<series>.+?)[ ._-]+(?:staffel|season)\s*(?P<season>\d{1,2})"
            r"[ ._-]+(?:folge|episode|ep)\s*(?P<episode>\d{1,3})(?:$|[ ._-])",
            re.IGNORECASE,
        ),
    )
    for pattern in patterns:
        match = pattern.search(title.strip())
        if match:
            return {
                "series": re.sub(r"[ ._-]+$", "", match.group("series")).replace(".", " ").strip(),
                "season": match.group("season"),
                "episode": match.group("episode"),
            }
    return {"series": "", "season": "", "episode": ""}


def media_metadata(download, filename):
    title = str(download.get("title") or Path(filename).stem)[:300]
    inferred = (
        {"series": "", "season": "", "episode": ""}
        if download.get("metadata_manually_edited")
        else parse_episode_title(title)
    )
    series = str(download.get("series") or inferred["series"])[:200]
    season = str(download.get("season") or inferred["season"])[:30]
    episode = str(download.get("episode") or inferred["episode"])[:30]
    if not series or not (season or episode):
        series = ""
        season = ""
        episode = ""
    age_rating = download.get("age_rating")
    if age_rating in (None, ""):
        age_rating = download.get("age_limit")
    age_rating = str(age_rating if age_rating is not None else "").strip()
    if age_rating:
        if not age_rating.isdecimal() or int(age_rating) > 99:
            age_rating = ""
        else:
            age_rating = str(int(age_rating))
    return {
        "title": title,
        "series": series,
        "season": season,
        "episode": episode,
        "thumbnail": str(download.get("thumbnail") or "")[:2000],
        "description": str(download.get("description") or "")[:4000],
        "channel": str(download.get("channel") or "")[:200],
        "release_date": str(download.get("release_date") or "")[:40],
        "age_rating": age_rating,
    }


def download_video(download_id, url):
    app.logger.info(
        "Video-Download %s gestartet: %s",
        download_id,
        redact_log_text(url),
    )
    staging_directory = MEDIA_DIR / ".staging" / download_id
    process = None
    try:
        update_download(download_id, {
            "status": "downloading",
            "message": "Download wird vorbereitet.",
        })
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        staging_directory.mkdir(parents=True, exist_ok=True)
        if not ensure_local_media_capacity():
            raise RuntimeError(
                "Nicht genügend lokaler Speicher. Es dürfen nur Videos mit bestätigter "
                "iCloud-Kopie automatisch entfernt werden; diese reichen nicht aus."
            )

        output_template = str(staging_directory / "%(title)s.%(ext)s")
        command = [
            sys.executable, "-m", "yt_dlp",
            "--no-playlist",
            "--force-overwrites",
            "--no-continue",
            "--no-part",
            "--restrict-filenames",
            "--format", "best[ext=mp4]/bestvideo+bestaudio/best",
            "--merge-output-format", "mp4",
            "--recode-video", "mp4",
            "--embed-metadata",
            "--postprocessor-args", "Merger+ffmpeg:-movflags +faststart",
            "--postprocessor-args", "VideoConvertor+ffmpeg:-movflags +faststart",
            "--retries", "10",
            "--fragment-retries", "10",
            "--abort-on-unavailable-fragments",
            "--socket-timeout", "30",
            "--newline",
            "--progress",
            "--progress-delta", "1",
            "--no-color",
            "--verbose",
            "--no-simulate",
            "--progress-template",
            "download:VIDEOSERVER_PROGRESS=%(progress._percent_str)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s",
            "--print", "before_dl:VIDEOSERVER_TITLE=%(title)s",
            "--print", "before_dl:VIDEOSERVER_DURATION=%(duration)s",
            "--print", "before_dl:VIDEOSERVER_SERIES=%(series)s",
            "--print", "before_dl:VIDEOSERVER_SEASON=%(season_number)s",
            "--print", "before_dl:VIDEOSERVER_EPISODE=%(episode_number)s",
            "--print", "before_dl:VIDEOSERVER_DESCRIPTION=%(description)s",
            "--print", "before_dl:VIDEOSERVER_THUMBNAIL=%(thumbnail)s",
            "--print", "before_dl:VIDEOSERVER_CHANNEL=%(channel)s",
            "--print", "before_dl:VIDEOSERVER_RELEASE_DATE=%(release_date)s",
            "--print", "before_dl:VIDEOSERVER_AGE_LIMIT=%(age_limit)s",
            "--output", output_template,
            url,
        ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        output_lines = deque(maxlen=60)
        metadata = {
            "title": "",
            "duration": None,
            "series": "",
            "season": "",
            "episode": "",
            "description": "",
            "thumbnail": "",
            "channel": "",
            "release_date": "",
            "age_rating": "",
        }
        capacity_error = None

        for line in process.stdout or []:
            line = line.rstrip()
            safe_line = redact_log_text(line)
            output_lines.append(safe_line)
            app.logger.info("yt-dlp[%s] %s", download_id, safe_line)

            metadata_markers = {
                "VIDEOSERVER_TITLE": "title",
                "VIDEOSERVER_SERIES": "series",
                "VIDEOSERVER_SEASON": "season",
                "VIDEOSERVER_EPISODE": "episode",
                "VIDEOSERVER_DESCRIPTION": "description",
                "VIDEOSERVER_THUMBNAIL": "thumbnail",
                "VIDEOSERVER_CHANNEL": "channel",
                "VIDEOSERVER_RELEASE_DATE": "release_date",
                "VIDEOSERVER_AGE_LIMIT": "age_rating",
            }
            metadata_marker = next(
                (marker for marker in metadata_markers if f"{marker}=" in line),
                None,
            )
            if metadata_marker:
                value = line.split(f"{metadata_marker}=", 1)[1].strip()
                if metadata_markers[metadata_marker] == "description":
                    value = value[:4000]
                metadata[metadata_markers[metadata_marker]] = (
                    "" if value.upper() in {"NA", "N/A", "NONE"} else value
                )
            elif "VIDEOSERVER_DURATION=" in line:
                try:
                    duration_value = line.split("VIDEOSERVER_DURATION=", 1)[1].strip()
                    metadata["duration"] = float(duration_value)
                except ValueError:
                    metadata["duration"] = None

            progress = parse_ytdlp_progress(line)
            if progress is not None:
                update_download(download_id, {
                    **progress,
                    "title": metadata["title"] or "",
                    "message": "Video wird heruntergeladen.",
                })
                if not ensure_local_media_capacity():
                    capacity_error = (
                        "Nicht genügend lokaler Speicher. Nicht synchronisierte Videos "
                        "wurden geschützt; entfernbare iCloud-Kopien reichen nicht aus."
                    )
                    process.terminate()
                    break

        try:
            return_code = process.wait(timeout=30 if capacity_error else 1800)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.wait(timeout=30)
            raise RuntimeError("Der Video-Download hat das Zeitlimit überschritten.") from exc

        if capacity_error:
            raise RuntimeError(capacity_error)
        if return_code != 0:
            details = [
                line for line in output_lines
                if "VIDEOSERVER_PROGRESS=" not in line
            ]
            detail = "\n".join(details[-8:]).strip()
            raise RuntimeError(
                redact_log_text(detail)[-1000:]
                or f"yt-dlp wurde mit Fehlercode {return_code} beendet."
            )

        video_files = [
            path for path in staging_directory.iterdir()
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        ]
        if len(video_files) != 1:
            raise RuntimeError(
                "yt-dlp hat keine eindeutige fertige MP4-Datei erzeugt."
            )
        staged_video = video_files[0]
        if not ensure_local_media_capacity():
            raise RuntimeError(
                "Nicht genügend lokaler Speicher für das fertige Video. "
                "Nicht synchronisierte Dateien wurden nicht gelöscht."
            )
        actual_duration = probe_video_duration(staged_video)
        validate_video_duration(metadata["duration"], actual_duration)
        update_download(download_id, {
            "status": "compressing",
            "compression_progress": 0,
            "message": "Download abgeschlossen. Video wird wie im ReiseServer komprimiert.",
        })

        def report_compression(progress):
            update_download(download_id, {
                "compression_progress": progress,
                "message": f"Komprimierung: {progress:.1f} %",
            })

        compressed = compress_video(staged_video, report_compression)
        if compressed:
            app.logger.info("Download %s: Video mit FFmpeg komprimiert.", download_id)
        actual_duration = probe_video_duration(staged_video)
        validate_video_duration(metadata["duration"], actual_duration)

        target = MEDIA_DIR / staged_video.name
        if target.exists():
            raise FileExistsError(f"Die lokale Videodatei {target.name} existiert bereits.")
        staged_video.replace(target)
        update_download(download_id, {
            "status": "uploading",
            "progress": 100,
            "title": metadata["title"] or target.stem,
            "series": metadata["series"],
            "season": metadata["season"],
            "episode": metadata["episode"],
            "description": metadata["description"],
            "thumbnail": metadata["thumbnail"],
            "channel": metadata["channel"],
            "release_date": metadata["release_date"],
            "age_rating": metadata["age_rating"],
            "file": target.name,
            "size": target.stat().st_size,
            "duration_seconds": round(actual_duration),
            "message": "Video fertig. Wird jetzt in iCloud Drive gespeichert.",
        })
        upload_to_icloud(download_id, target)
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
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=30)
        if staging_directory.exists():
            try:
                shutil.rmtree(staging_directory)
            except OSError:
                app.logger.exception(
                    "Temporäre Dateien für Download %s konnten nicht entfernt werden.",
                    download_id,
                )


def cleanup_staging_files():
    staging_root = MEDIA_DIR / ".staging"
    if not staging_root.is_dir():
        return
    for path in staging_root.iterdir():
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError:
            app.logger.exception("Unvollständige temporäre Videodatei konnte nicht entfernt werden: %s", path)


def recover_interrupted_downloads():
    cleanup_staging_files()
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


def list_media(include_admin=False, downloads=None):
    media = []
    if downloads is None:
        downloads = read_downloads()
    downloads_by_filename = {}
    for item in downloads:
        filename = item.get("file")
        if isinstance(filename, str):
            downloads_by_filename.setdefault(filename, []).append(item)
    entries_by_filename = {}

    for path in MEDIA_DIR.iterdir():
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
            stat = path.stat()
            matching_items = downloads_by_filename.get(path.name, [])
            entry = {
                "name": path.name,
                **media_metadata(matching_items[0] if matching_items else {}, path.name),
                "size": stat.st_size,
                "updated_at": datetime.fromtimestamp(
                    stat.st_mtime, timezone.utc
                ).isoformat(timespec="seconds"),
                "icloud_synced": any(
                    item.get("icloud_synced") is True for item in matching_items
                ),
                "local_available": True,
            }
            if include_admin:
                entry["download_id"] = matching_items[0].get("id", "") if matching_items else ""
                entry["status"] = matching_items[0].get("status", "") if matching_items else ""
            entries_by_filename[path.name] = entry

    for item in downloads:
        filename = item.get("file")
        if (
            not isinstance(filename, str)
            or Path(filename).name != filename
            or Path(filename).suffix.lower() not in VIDEO_EXTENSIONS
        ):
            continue
        if filename in entries_by_filename:
            continue
        if item.get("status") in {"queued", "downloading", "compressing", "deleting"}:
            continue
        if not item.get("icloud_synced"):
            continue
        entry = {
            "name": filename,
            **media_metadata(item, filename),
            "size": item.get("size") or 0,
            "updated_at": (
                item.get("icloud_uploaded_at")
                or item.get("updated_at")
                or item.get("created_at")
                or "1970-01-01T00:00:00+00:00"
            ),
            "icloud_synced": True,
            "local_available": False,
            "local_removed_at": item.get("local_removed_at"),
        }
        if include_admin:
            entry["download_id"] = item.get("id", "")
            entry["status"] = item.get("status", "")
        entries_by_filename[filename] = entry

    media = list(entries_by_filename.values())
    return sorted(media, key=lambda item: item["updated_at"], reverse=True)


def record_media_viewed(filename):
    target = (MEDIA_DIR / filename).resolve()
    if (
        target.parent != MEDIA_DIR.resolve()
        or target.suffix.lower() not in VIDEO_EXTENSIONS
        or not target.is_file()
    ):
        return False
    with DOWNLOADS_LOCK:
        downloads = read_downloads()
        matches = [item for item in downloads if item.get("file") == target.name]
        if not matches:
            return False
        viewed_at = now()
        for item in matches:
            item["last_viewed_at"] = viewed_at
        write_downloads(downloads)
    return True


def restore_from_icloud(filename):
    if (
        not isinstance(filename, str)
        or Path(filename).name != filename
        or Path(filename).suffix.lower() not in VIDEO_EXTENSIONS
    ):
        raise RuntimeError("Der gespeicherte Videopfad ist ungültig.")

    target = (MEDIA_DIR / filename).resolve()
    if target.is_file():
        return target
    if not icloud_is_configured():
        raise RuntimeError("Die iCloud-Kopie kann nicht geladen werden, weil iCloud nicht verbunden ist.")

    with DOWNLOADS_LOCK:
        downloads = read_downloads()
        matching_items = [
            item for item in downloads
            if item.get("file") == filename and item.get("icloud_synced") is True
        ]
    if not matching_items:
        raise RuntimeError("Für dieses Video ist keine bestätigte iCloud-Kopie vorhanden.")

    if not ensure_local_media_capacity():
        raise RuntimeError(
            "Nicht genügend lokaler Speicher, um das Video zurückzuladen."
        )

    temporary = MEDIA_DIR / f".restoring-{uuid.uuid4().hex}-{filename}"
    try:
        result = subprocess.run(
            [
                RCLONE_BINARY, "copyto",
                f"icloud:Video Server/{filename}",
                str(temporary),
                "--config", str(RCLONE_CONFIG_FILE),
                "--retries", "2",
                "--low-level-retries", "3",
            ],
            capture_output=True,
            text=True,
            timeout=6 * 60 * 60,
            check=False,
        )
        if result.returncode != 0:
            detail = redact_log_text((result.stderr or result.stdout or "").strip())[-300:]
            raise RuntimeError(
                f"Die iCloud-Kopie konnte nicht zurückgeladen werden: {detail or 'Unbekannter Fehler.'}"
            )
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError("Die iCloud-Kopie wurde als leere Datei zurückgeladen.")
        os.replace(temporary, target)

        restored_at = now()
        with DOWNLOADS_LOCK:
            latest = read_downloads()
            for item in latest:
                if item.get("file") == filename:
                    item["local_restored_at"] = restored_at
                    item.pop("local_removed_at", None)
            write_downloads(latest)
        app.logger.info("iCloud-Videokopie %s wieder auf den Pi geladen.", filename)
        return target
    finally:
        temporary.unlink(missing_ok=True)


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
    downloads = read_downloads()
    active_statuses = {"queued", "downloading", "compressing", "uploading", "deleting"}
    return jsonify({
        "downloads": [
            item for item in downloads
            if item.get("status") in active_statuses
        ],
        "media": list_media(include_admin=True, downloads=downloads),
        "local_storage_used": local_media_size_bytes(),
        "local_storage_limit": MAX_LOCAL_STORAGE_BYTES,
        "icloud_configured": icloud_is_configured(),
        "icloud_auth_pending": PENDING_ICLOUD_AUTH is not None,
    })


@app.patch("/api/media/<path:filename>/metadata")
@admin_required
def api_update_media_metadata(filename):
    if (
        not isinstance(filename, str)
        or Path(filename).name != filename
        or Path(filename).suffix.lower() not in VIDEO_EXTENSIONS
    ):
        return jsonify({"ok": False, "error": "Der Videopfad ist ungültig."}), 400

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not payload:
        return jsonify({"ok": False, "error": "Bitte Metadaten zum Speichern angeben."}), 400

    field_limits = {
        "title": 300,
        "series": 200,
        "season": 30,
        "episode": 30,
        "description": 4000,
        "channel": 200,
        "release_date": 40,
        "age_rating": 2,
        "thumbnail": 2000,
    }
    if any(field not in field_limits for field in payload):
        return jsonify({"ok": False, "error": "Unbekanntes Metadatenfeld."}), 400

    changes = {}
    for field, value in payload.items():
        if not isinstance(value, str):
            return jsonify({"ok": False, "error": "Metadaten müssen Textwerte sein."}), 400
        value = value.strip()
        if len(value) > field_limits[field]:
            return jsonify({"ok": False, "error": f"Das Feld „{field}“ ist zu lang."}), 400
        changes[field] = value
    if "title" in changes and not changes["title"]:
        return jsonify({"ok": False, "error": "Der Titel darf nicht leer sein."}), 400
    age_rating = changes.get("age_rating")
    if age_rating and (not age_rating.isdecimal() or int(age_rating) > 99):
        return jsonify({"ok": False, "error": "Das Mindestalter muss zwischen 0 und 99 liegen."}), 400
    if changes.get("thumbnail") and not validate_video_url(changes["thumbnail"]):
        return jsonify({"ok": False, "error": "Das Titelbild muss eine gültige HTTP- oder HTTPS-URL sein."}), 400

    target_path = MEDIA_DIR / filename
    if target_path.is_symlink():
        return jsonify({"ok": False, "error": "Symbolische Videopfade dürfen nicht bearbeitet werden."}), 400
    target = target_path.resolve()
    if target.parent != MEDIA_DIR.resolve():
        return jsonify({"ok": False, "error": "Der Videopfad liegt außerhalb des Medienspeichers."}), 400

    with DOWNLOADS_LOCK:
        downloads = read_downloads()
        matching_items = [item for item in downloads if item.get("file") == filename]
        if not matching_items:
            if not target.is_file():
                return jsonify({"ok": False, "error": "Das Video wurde nicht gefunden."}), 404
            matching_items = [{
                "id": uuid.uuid4().hex,
                "file": filename,
                "title": target.stem,
                "status": "done",
                "icloud_synced": False,
                "created_at": now(),
            }]
            downloads.insert(0, matching_items[0])
        if any(
            item.get("status") in {"queued", "downloading", "compressing", "uploading", "deleting"}
            for item in matching_items
        ):
            return jsonify({"ok": False, "error": "Das Video wird gerade verarbeitet und kann nicht bearbeitet werden."}), 409
        updated_at = now()
        for item in matching_items:
            item.update(changes)
            item["metadata_manually_edited"] = True
            item["updated_at"] = updated_at
        write_downloads(downloads)

    updated_media = next(
        (item for item in list_media(include_admin=True) if item["name"] == filename),
        None,
    )
    return jsonify({"ok": True, "media": updated_media})


@app.delete("/api/media/<path:filename>")
@admin_required
def api_delete_media(filename):
    if (
        not isinstance(filename, str)
        or Path(filename).name != filename
        or Path(filename).suffix.lower() not in VIDEO_EXTENSIONS
    ):
        return jsonify({"ok": False, "error": "Der Videopfad ist ungültig."}), 400

    with DOWNLOADS_LOCK:
        items = read_downloads()
        matching_items = [item for item in items if item.get("file") == filename]
        if not matching_items:
            target_path = MEDIA_DIR / filename
            if target_path.is_symlink():
                return jsonify({"ok": False, "error": "Symbolische Videopfade dürfen nicht gelöscht werden."}), 400
            target = target_path.resolve()
            if target.parent != MEDIA_DIR.resolve() or not target.is_file():
                return jsonify({"ok": False, "error": "Das Video wurde nicht gefunden."}), 404
            new_item = {
                "id": uuid.uuid4().hex,
                "file": filename,
                "title": target.stem,
                "status": "done",
                "icloud_synced": False,
                "created_at": now(),
            }
            items.insert(0, new_item)
            write_downloads(items)
            download_id = new_item["id"]
        else:
            download_id = next(
                (item.get("id") for item in matching_items if item.get("id")),
                None,
            )

    if not download_id:
        return jsonify({"ok": False, "error": "Das Video kann nicht eindeutig zugeordnet werden."}), 409
    return api_delete_download(download_id)


@app.post("/api/download")
@admin_required
def api_download():
    payload = request.get_json(silent=True) or {}
    url = validate_video_url(payload.get("url") if isinstance(payload, dict) else None)
    if not url:
        return jsonify({"ok": False, "error": "Bitte eine gültige Video-URL mit http:// oder https:// eingeben."}), 400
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


@app.post("/api/media/<path:filename>/viewed")
def api_media_viewed(filename):
    if not record_media_viewed(filename):
        return jsonify({"ok": False, "error": "Das Video wurde nicht gefunden."}), 404
    return jsonify({"ok": True})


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


@app.delete("/api/download/<download_id>")
@admin_required
def api_delete_download(download_id):
    with DOWNLOADS_LOCK:
        items = read_downloads()
        item = next((entry for entry in items if entry.get("id") == download_id), None)
        if not item or not item.get("file"):
            return jsonify({"ok": False, "error": "Das Video wurde nicht gefunden."}), 404

        filename = item["file"]
        if (
            not isinstance(filename, str)
            or Path(filename).name != filename
            or Path(filename).suffix.lower() not in VIDEO_EXTENSIONS
        ):
            return jsonify({"ok": False, "error": "Der gespeicherte Videopfad ist ungültig."}), 400

        target_path = MEDIA_DIR / filename
        if target_path.is_symlink():
            return jsonify({"ok": False, "error": "Symbolische Videopfade dürfen nicht gelöscht werden."}), 400
        target = target_path.resolve()
        if target.parent != MEDIA_DIR.resolve():
            return jsonify({"ok": False, "error": "Der Videopfad liegt außerhalb des Medienspeichers."}), 400
        if target.exists() and not target.is_file():
            return jsonify({"ok": False, "error": "Der gespeicherte Videopfad ist keine Datei."}), 400

        matching_items = [entry for entry in items if entry.get("file") == filename]
        if any(
            entry.get("status") in {"queued", "downloading", "compressing", "uploading", "deleting"}
            for entry in matching_items
        ):
            return jsonify({"ok": False, "error": "Das Video wird gerade verarbeitet und kann noch nicht gelöscht werden."}), 409

        icloud_synced = any(entry.get("icloud_synced") is True for entry in matching_items)
        if icloud_synced and not icloud_is_configured():
            return jsonify({
                "ok": False,
                "error": "iCloud ist nicht verbunden. Die lokale Datei bleibt zum Schutz erhalten.",
            }), 409

        for entry in matching_items:
            entry["status"] = "deleting"
            entry["message"] = "Video und vorhandene iCloud-Kopie werden gelöscht."
            entry["updated_at"] = now()
        write_downloads(items)

    def record_delete_failure(message, cloud_deleted=False):
        with DOWNLOADS_LOCK:
            latest_items = read_downloads()
            for entry in latest_items:
                if entry.get("file") == filename:
                    entry["status"] = "error"
                    entry["message"] = message
                    if cloud_deleted:
                        entry["icloud_synced"] = False
                    entry["updated_at"] = now()
            write_downloads(latest_items)

    cloud_deleted = False
    if icloud_synced:
        try:
            result = subprocess.run(
                [
                    RCLONE_BINARY, "deletefile",
                    f"icloud:Video Server/{filename}",
                    "--config", str(RCLONE_CONFIG_FILE),
                    "--retries", "2",
                    "--low-level-retries", "3",
                ],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            message = "Die iCloud-Kopie konnte nicht gelöscht werden. Die lokale Datei bleibt erhalten."
            app.logger.error("iCloud-Löschung für %s fehlgeschlagen: %s", filename, redact_log_text(exc))
            record_delete_failure(message)
            return jsonify({"ok": False, "error": message}), 502

        if result.returncode != 0:
            detail = redact_log_text((result.stderr or result.stdout or "").strip())[-300:]
            if any(
                phrase in detail.lower()
                for phrase in ("not found", "doesn't exist", "does not exist")
            ):
                app.logger.info("iCloud-Kopie %s war bereits gelöscht.", filename)
            else:
                message = f"Die iCloud-Kopie konnte nicht gelöscht werden: {detail or 'Unbekannter Fehler.'}"
                app.logger.error("iCloud-Löschung für %s fehlgeschlagen: %s", filename, message)
                record_delete_failure(message)
                return jsonify({"ok": False, "error": message}), 502
        cloud_deleted = True

    try:
        if target.is_file():
            target.unlink()
    except OSError as exc:
        message = "Die iCloud-Kopie wurde gelöscht, aber die lokale Videodatei konnte nicht entfernt werden."
        app.logger.error("Lokale Löschung für %s fehlgeschlagen: %s", filename, exc)
        record_delete_failure(message, cloud_deleted=cloud_deleted)
        return jsonify({"ok": False, "error": message}), 500

    with DOWNLOADS_LOCK:
        latest_items = read_downloads()
        write_downloads([entry for entry in latest_items if entry.get("file") != filename])
    app.logger.info("Video %s und seine Download-Einträge wurden gelöscht.", filename)
    return jsonify({"ok": True, "message": "Video gelöscht."})


@app.get("/media/<path:filename>")
def media_file(filename):
    if Path(filename).suffix.lower() not in VIDEO_EXTENSIONS:
        return jsonify({"error": "Nur MP4-Dateien sind verfügbar."}), 404
    target = (MEDIA_DIR / filename).resolve()
    if not target.is_file():
        try:
            restore_from_icloud(filename)
        except RuntimeError as exc:
            app.logger.error("Video-Rückholung für %s fehlgeschlagen: %s", filename, exc)
            return jsonify({"error": str(exc)}), 503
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
