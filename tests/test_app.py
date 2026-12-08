import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "videoserver"))
import app


class VideoServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.media_directory = Path(self.temporary_directory.name) / "media"
        self.data_directory = Path(self.temporary_directory.name) / "data"
        self.media_directory.mkdir()
        self.data_directory.mkdir()
        self.patches = [
            patch.object(app, "MEDIA_DIR", self.media_directory),
            patch.object(app, "DATA_DIR", self.data_directory),
            patch.object(app, "DOWNLOADS_FILE", self.data_directory / "downloads.json"),
            patch.object(app, "RCLONE_CONFIG_FILE", self.data_directory / "rclone.conf"),
            patch.object(app, "ADMIN_OPTIONS_FILE", self.data_directory / "options.json"),
            patch.object(app.DOWNLOAD_EXECUTOR, "submit"),
        ]
        for item in self.patches:
            item.start()
        app.PENDING_ICLOUD_AUTH = None
        app.app.config.update(TESTING=True)
        self.client = app.app.test_client()
        with self.client.session_transaction() as session:
            session["admin_authenticated"] = True

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temporary_directory.cleanup()

    def test_rejects_non_http_video_urls(self):
        response = self.client.post("/api/download", json={"url": "file:///etc/passwd"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["ok"], False)
        self.assertEqual(app.read_downloads(), [])

    def test_rejects_malformed_url_and_non_object_payload(self):
        malformed = self.client.post("/api/download", json={"url": "http://["})
        non_object = self.client.post("/api/download", json=["https://example.com/video"])

        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(non_object.status_code, 400)

    def test_redacts_sensitive_values_from_diagnostic_logs(self):
        message = (
            "URL https://cdn.example/video.m3u8?token=secret&session=private\n"
            "Authorization: Bearer private-token\n"
            "access_token=secret-token\n"
            "password=secret-password"
        )

        redacted = app.redact_log_text(message)

        self.assertNotIn("secret", redacted)
        self.assertNotIn("private", redacted)
        self.assertIn("cdn.example/video.m3u8?[redacted]", redacted)
        self.assertIn("Authorization: [redacted]", redacted)

    def test_yt_dlp_logger_writes_sanitized_debug_and_warning_entries(self):
        logger = app.YtDlpLogger("download-id")
        with patch.object(app.app.logger, "info") as info_log:
            with patch.object(app.app.logger, "warning") as warning_log:
                logger.debug("URL https://cdn.example/stream?token=secret")
                logger.warning("HTTP 403 on https://cdn.example/stream?sig=private")

        self.assertEqual(info_log.call_args.args[0], "yt-dlp[%s] %s")
        self.assertEqual(info_log.call_args.args[1], "download-id")
        self.assertNotIn("secret", str(info_log.call_args))
        self.assertNotIn("private", str(warning_log.call_args))

    def test_application_logger_allows_yt_dlp_info_diagnostics(self):
        self.assertTrue(app.app.logger.isEnabledFor(logging.INFO))

    def test_accepts_http_video_url_and_queues_it(self):
        response = self.client.post("/api/download", json={"url": "https://example.com/video"})

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["download"]["status"], "queued")
        app.DOWNLOAD_EXECUTOR.submit.assert_called_once()

    def test_library_is_homepage_and_admin_api_requires_password(self):
        app.write_downloads([{"id": "private", "url": "https://example.com/private"}])
        self.client.post("/logout")

        homepage = self.client.get("/")
        public_status = self.client.get("/api/status")
        admin_status = self.client.get("/api/admin/status")
        download = self.client.post("/api/download", json={"url": "https://example.com/video"})

        self.assertEqual(homepage.status_code, 200)
        self.assertIn(b"Deine Mediathek", homepage.data)
        self.assertNotIn(b"download-form", homepage.data)
        self.assertNotIn("downloads", public_status.get_json())
        self.assertEqual(admin_status.status_code, 401)
        self.assertEqual(download.status_code, 401)

    def test_admin_login_uses_addon_configuration(self):
        app.ADMIN_OPTIONS_FILE.write_text(
            json.dumps({"admin_username": "owner", "admin_password": "correct horse"}),
            encoding="utf-8",
        )
        self.client.post("/logout")

        invalid = self.client.post("/login", data={"username": "owner", "password": "wrong"})
        self.assertEqual(invalid.status_code, 401)

        accepted = self.client.post(
            "/login",
            data={"username": "owner", "password": "correct horse"},
        )
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(self.client.get("/admin").status_code, 200)

    def test_rejects_download_when_local_storage_is_full(self):
        with patch("app.local_media_size_bytes", return_value=app.MAX_LOCAL_STORAGE_BYTES):
            response = self.client.post("/api/download", json={"url": "https://example.com/video"})

        self.assertEqual(response.status_code, 507)
        self.assertIn("5 GB", response.get_json()["error"])
        app.DOWNLOAD_EXECUTOR.submit.assert_not_called()

    def test_worker_stops_download_when_it_exceeds_remaining_local_storage(self):
        record = {"id": "test-download", "status": "queued"}
        app.write_downloads([record])

        class FakeDownloader:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, _url, download):
                assert download is True
                self.options["progress_hooks"][0]({
                    "status": "downloading",
                    "total_bytes": 100,
                    "downloaded_bytes": 5,
                    "speed": 2.5,
                    "eta": 38,
                })
                self.options["progress_hooks"][0]({
                    "status": "downloading",
                    "total_bytes": 100,
                    "downloaded_bytes": 11,
                    "speed": 2.5,
                    "eta": 35,
                })

        with patch("app.local_media_size_bytes", return_value=app.MAX_LOCAL_STORAGE_BYTES - 10):
            with patch("app.yt_dlp.YoutubeDL", side_effect=lambda options: FakeDownloader(options)):
                with patch("app.upload_to_icloud") as upload:
                    app.download_video("test-download", "https://example.com/video")

        saved = app.read_downloads()[0]
        self.assertEqual(saved["status"], "error")
        self.assertIn("noch verfügbaren lokalen Speicher", saved["message"])
        self.assertEqual(saved["progress"], 5.0)
        self.assertEqual(saved["speed_bytes_per_second"], 2.5)
        self.assertEqual(saved["eta_seconds"], 38)
        upload.assert_not_called()

    def test_worker_explains_empty_video_source(self):
        record = {"id": "empty-source", "status": "queued"}
        app.write_downloads([record])
        failure = app.yt_dlp.utils.DownloadError("ERROR: The downloaded file is empty")

        with patch("app.yt_dlp.YoutubeDL", side_effect=failure):
            app.download_video("empty-source", "https://example.com/episode")

        saved = app.read_downloads()[0]
        self.assertEqual(saved["status"], "error")
        self.assertIn("leere Datei geliefert", saved["message"])

    def test_existing_empty_source_error_is_made_readable(self):
        app.write_downloads([{
            "id": "old-empty-source",
            "status": "error",
            "message": "ERROR: The downloaded file is empty",
        }])

        app.recover_interrupted_downloads()

        self.assertIn("leere Datei geliefert", app.read_downloads()[0]["message"])

    def test_worker_saves_successful_download_as_mediathek_item(self):
        record = {
            "id": "test-download",
            "status": "queued",
            "progress": 0,
            "message": "Wartet.",
        }
        app.write_downloads([record])
        video = self.media_directory / "test.mp4"

        class FakeDownloader:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, _url, download):
                assert download is True
                video.write_bytes(b"mp4 content")
                return {"filepath": str(video), "title": "Testvideo"}

        with patch("app.yt_dlp.YoutubeDL", return_value=FakeDownloader()):
            with patch(
                "app.upload_to_icloud",
                side_effect=lambda download_id, _path: app.update_download(
                    download_id,
                    {"status": "done", "icloud_synced": True},
                ),
            ) as upload:
                app.download_video("test-download", "https://example.com/video")

        saved = app.read_downloads()[0]
        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["file"], "test.mp4")
        upload.assert_called_once_with("test-download", str(video))
        self.assertTrue(video.is_file())

    def test_icloud_auth_completes_two_factor(self):
        def fake_rc(endpoint, payload):
            if endpoint == "config/create":
                self.data_directory.joinpath("rclone.conf").write_text(
                    "[icloud]\ntype = iclouddrive\n",
                    encoding="utf-8",
                )
                output = {"State": "pending-state", "Option": {"Help": "Enter Apple code"}}
            else:
                output = {"State": ""}
            return output

        with patch("app.rclone_rc_call", side_effect=fake_rc) as rc_call:
            setup = self.client.post("/api/icloud/setup", json={
                "apple_id": "person@example.com",
                "password": "test-password",
            })
            verify = self.client.post("/api/icloud/verify", json={"code": "123456"})

        self.assertEqual(setup.status_code, 200)
        self.assertTrue(setup.get_json()["needs_2fa"])
        self.assertEqual(verify.status_code, 200)
        self.assertFalse(verify.get_json()["needs_2fa"])
        self.assertEqual(rc_call.call_args_list[0].args[1]["parameters"]["password"], "test-password")
        self.assertEqual(rc_call.call_args_list[1].args[1]["opt"]["result"], "123456")
        self.assertIsNone(app.PENDING_ICLOUD_AUTH)

    def test_icloud_upload_records_success_and_failure(self):
        app.write_downloads([{
            "id": "test-upload",
            "file": "clip.mp4",
            "status": "uploading",
        }])
        app.RCLONE_CONFIG_FILE.write_text("[icloud]\ntype = iclouddrive\n", encoding="utf-8")
        video = self.media_directory / "clip.mp4"
        video.write_bytes(b"mp4 content")

        with patch("app.subprocess.run", return_value=CompletedProcess([], 0, "", "")) as run:
            app.upload_to_icloud("test-upload", video)

        self.assertEqual(app.read_downloads()[0]["status"], "done")
        self.assertTrue(app.read_downloads()[0]["icloud_synced"])
        self.assertEqual(run.call_args.args[0][3], "icloud:Video Server/clip.mp4")

        app.update_download("test-upload", {"status": "uploading", "icloud_synced": False})
        with patch("app.subprocess.run", return_value=CompletedProcess([], 1, "", "iCloud unavailable")):
            with self.assertRaisesRegex(RuntimeError, "iCloud unavailable"):
                app.upload_to_icloud("test-upload", video)
        self.assertEqual(app.read_downloads()[0]["status"], "error")

    def test_mediathek_only_lists_mp4_and_serves_download(self):
        video = self.media_directory / "clip.mp4"
        video.write_bytes(b"mp4 content")
        (self.media_directory / "notes.txt").write_text("not a video", encoding="utf-8")

        response = self.client.get("/api/status")
        self.assertEqual([item["name"] for item in response.get_json()["media"]], ["clip.mp4"])

        download_response = self.client.get("/media/clip.mp4?download=1")
        self.assertEqual(download_response.status_code, 200)
        self.assertIn("attachment", download_response.headers["Content-Disposition"])
        download_response.close()

    def test_ingress_path_is_used_for_browser_assets(self):
        response = self.client.get("/", headers={"X-Ingress-Path": "/api/hassio_ingress/token"})

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"/api/hassio_ingress/token/static/app.js", response.data)


if __name__ == "__main__":
    unittest.main()
