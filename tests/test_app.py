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

    def test_application_logger_allows_yt_dlp_info_diagnostics(self):
        self.assertTrue(app.app.logger.isEnabledFor(logging.INFO))

    def test_progress_parser_reads_percent_and_byte_counters(self):
        progress = app.parse_ytdlp_progress(
            "download: VIDEOSERVER_PROGRESS=42.5%|425|1000|1200|25.5|30"
        )

        self.assertEqual(progress, {
            "progress": 42.5,
            "downloaded_bytes": 425,
            "total_bytes": 1000,
            "speed_bytes_per_second": 25.5,
            "eta_seconds": 30,
        })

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
        delete = self.client.delete("/api/download/private")
        metadata = self.client.patch(
            "/api/media/private.mp4/metadata",
            json={"title": "Private"},
        )
        media_delete = self.client.delete("/api/media/private.mp4")

        self.assertEqual(homepage.status_code, 200)
        self.assertIn(b"Deine Mediathek", homepage.data)
        self.assertIn(b'id="media-home"', homepage.data)
        self.assertIn(b'id="detail-page"', homepage.data)
        self.assertIn(b'id="media-library" class="section library-section" hidden', homepage.data)
        self.assertLess(
            homepage.data.index(b'id="media-search"'),
            homepage.data.index(b'id="media-home"'),
        )
        self.assertIn(b'Filme und Serien', homepage.data)
        self.assertNotIn(b"download-form", homepage.data)
        self.assertNotIn("downloads", public_status.get_json())
        self.assertEqual(admin_status.status_code, 401)
        self.assertEqual(download.status_code, 401)
        self.assertEqual(delete.status_code, 401)
        self.assertEqual(metadata.status_code, 401)
        self.assertEqual(media_delete.status_code, 401)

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

    def test_queues_download_when_local_storage_is_full_for_safe_cache_rotation(self):
        with patch("app.local_media_size_bytes", return_value=app.MAX_LOCAL_STORAGE_BYTES):
            response = self.client.post("/api/download", json={"url": "https://example.com/video"})

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["download"]["status"], "queued")
        app.DOWNLOAD_EXECUTOR.submit.assert_called_once()

    def test_worker_protects_unsynced_videos_when_storage_is_full(self):
        record = {"id": "test-download", "status": "queued"}
        app.write_downloads([record])
        existing_video = self.media_directory / "local-only.mp4"
        existing_video.write_bytes(b"x" * 90)

        class FakeProcess:
            stdout = iter([
                "VIDEOSERVER_PROGRESS=11.0%|11|100|100|2.5|35\n",
            ])
            returncode = 0

            def wait(self, timeout=None):
                return self.returncode

            def poll(self):
                return self.returncode

            def terminate(self):
                self.returncode = -15

        def fake_popen(command, **_kwargs):
            output_directory = Path(command[command.index("--output") + 1]).parent
            output_directory.mkdir(parents=True, exist_ok=True)
            (output_directory / "partial.mp4").write_bytes(b"x" * 11)
            return FakeProcess()

        with patch.object(app, "MAX_LOCAL_STORAGE_BYTES", 100):
            with patch("app.subprocess.Popen", side_effect=fake_popen):
                with patch("app.upload_to_icloud") as upload:
                    app.download_video("test-download", "https://example.com/video")

        saved = app.read_downloads()[0]
        self.assertEqual(saved["status"], "error")
        self.assertIn("geschützt", saved["message"])
        self.assertEqual(saved["progress"], 11.0)
        self.assertEqual(saved["speed_bytes_per_second"], 2.5)
        self.assertEqual(saved["eta_seconds"], 35)
        self.assertTrue(existing_video.is_file())
        upload.assert_not_called()

    def test_worker_explains_empty_video_source(self):
        record = {"id": "empty-source", "status": "queued"}
        app.write_downloads([record])

        class FakeProcess:
            stdout = iter(["ERROR: The downloaded file is empty\n"])
            returncode = 1

            def wait(self, timeout=None):
                return self.returncode

            def poll(self):
                return self.returncode

        with patch("app.subprocess.Popen", return_value=FakeProcess()):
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

        class FakeProcess:
            returncode = 0

            def __init__(self):
                self.stdout = iter([
                    "[download] VIDEOSERVER_TITLE=Testvideo\n",
                    "[download] VIDEOSERVER_DURATION=120.0\n",
                    "[download] VIDEOSERVER_SERIES=Beispielserie\n",
                    "[download] VIDEOSERVER_SEASON=2\n",
                    "[download] VIDEOSERVER_EPISODE=4\n",
                    "[download] VIDEOSERVER_THUMBNAIL=https://example.com/poster.jpg\n",
                    "[download] VIDEOSERVER_AGE_LIMIT=12\n",
                    "[download] VIDEOSERVER_PROGRESS=100.0%|100|100|100|20|0\n",
                ])

            def wait(self, timeout=None):
                return self.returncode

            def poll(self):
                return self.returncode

        def fake_popen(command, **_kwargs):
            output_directory = Path(command[command.index("--output") + 1]).parent
            output_directory.mkdir(parents=True, exist_ok=True)
            (output_directory / video.name).write_bytes(b"mp4 content")
            return FakeProcess()

        with patch("app.subprocess.Popen", side_effect=fake_popen) as popen:
            with patch(
                "app.subprocess.run",
                return_value=CompletedProcess([], 0, "120.0\n", ""),
            ):
                with patch(
                    "app.compress_video",
                    side_effect=lambda _path, callback: callback(100) or False,
                ) as compress:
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
        self.assertEqual(saved["duration_seconds"], 120)
        self.assertEqual(saved["series"], "Beispielserie")
        self.assertEqual(saved["season"], "2")
        self.assertEqual(saved["episode"], "4")
        self.assertEqual(saved["thumbnail"], "https://example.com/poster.jpg")
        self.assertEqual(saved["age_rating"], "12")
        upload.assert_called_once_with("test-download", video)
        compress.assert_called_once()
        self.assertTrue(video.is_file())
        command = popen.call_args.args[0]
        self.assertIn("--fragment-retries", command)
        self.assertIn("--abort-on-unavailable-fragments", command)
        self.assertIn("--force-overwrites", command)
        self.assertIn("--no-part", command)
        self.assertIn("--embed-metadata", command)
        self.assertNotIn("--no-overwrites", command)

    def test_compression_uses_reiseserver_ffmpeg_settings(self):
        video = self.media_directory / "clip.mp4"
        video.write_bytes(b"x" * 100)

        class FakeProcess:
            stdout = iter(["out_time_ms=60000000\n"])
            returncode = 0

            def wait(self, timeout=None):
                return self.returncode

        def fake_popen(command, **_kwargs):
            Path(command[-1]).write_bytes(b"compressed")
            return FakeProcess()

        progress = []
        with patch("app.probe_video_duration", return_value=120):
            with patch("app.subprocess.Popen", side_effect=fake_popen) as popen:
                compressed = app.compress_video(video, progress.append)

        command = popen.call_args.args[0]
        self.assertTrue(compressed)
        self.assertEqual(video.read_bytes(), b"compressed")
        self.assertEqual(progress, [50.0, 100])
        self.assertEqual(command[command.index("-preset") + 1], "veryfast")
        self.assertEqual(command[command.index("-crf") + 1], "28")
        self.assertEqual(command[command.index("-b:a") + 1], "96k")
        self.assertIn("+faststart", command)

    def test_worker_rejects_video_that_is_much_shorter_than_source(self):
        app.write_downloads([{"id": "short-video", "status": "queued"}])

        class FakeProcess:
            returncode = 0

            def __init__(self):
                self.stdout = iter([
                    "[download] VIDEOSERVER_TITLE=Episode\n",
                    "[download] VIDEOSERVER_DURATION=2700.0\n",
                    "[download] VIDEOSERVER_PROGRESS=100.0%|100|100|100|20|0\n",
                ])

            def wait(self, timeout=None):
                return self.returncode

            def poll(self):
                return self.returncode

        def fake_popen(command, **_kwargs):
            output_directory = Path(command[command.index("--output") + 1]).parent
            output_directory.mkdir(parents=True, exist_ok=True)
            (output_directory / "episode.mp4").write_bytes(b"short clip")
            return FakeProcess()

        with patch("app.subprocess.Popen", side_effect=fake_popen):
            with patch(
                "app.subprocess.run",
                return_value=CompletedProcess([], 0, "3.0\n", ""),
            ):
                with patch("app.compress_video") as compress:
                    with patch("app.upload_to_icloud") as upload:
                        app.download_video("short-video", "https://example.com/episode")

        saved = app.read_downloads()[0]
        self.assertEqual(saved["status"], "error")
        self.assertIn("deutlich kürzer", saved["message"])
        self.assertFalse(any(self.media_directory.glob("*.mp4")))
        compress.assert_not_called()
        upload.assert_not_called()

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
        self.assertTrue(app.read_downloads()[0]["icloud_uploaded_at"])
        self.assertEqual(run.call_args.args[0][3], "icloud:Video Server/clip.mp4")

        app.update_download("test-upload", {"status": "uploading", "icloud_synced": False})
        with patch("app.subprocess.run", return_value=CompletedProcess([], 1, "", "iCloud unavailable")):
            with self.assertRaisesRegex(RuntimeError, "iCloud unavailable"):
                app.upload_to_icloud("test-upload", video)
        self.assertEqual(app.read_downloads()[0]["status"], "error")

    def test_status_lists_cloud_only_download_after_local_cache_removal(self):
        app.write_downloads([{
            "id": "cloud-only",
            "file": "cloud-only.mp4",
            "title": "Cloud Titel",
            "status": "done",
            "icloud_synced": True,
            "icloud_uploaded_at": "2026-12-09T12:00:00+00:00",
            "local_removed_at": "2026-12-09T13:00:00+00:00",
        }])

        response = self.client.get("/api/status")

        self.assertEqual(response.status_code, 200)
        item = response.get_json()["media"][0]
        self.assertEqual(item["name"], "cloud-only.mp4")
        self.assertEqual(item["title"], "Cloud Titel")
        self.assertFalse(item["local_available"])
        self.assertTrue(item["icloud_synced"])

    def test_status_detects_episodes_and_keeps_standalone_movies(self):
        (self.media_directory / "episode.mp4").write_bytes(b"episode")
        (self.media_directory / "movie.mp4").write_bytes(b"movie")
        app.write_downloads([
            {
                "id": "episode",
                "file": "episode.mp4",
                "title": "The Example Show S02E03 - The Return",
                "status": "done",
            },
            {
                "id": "movie",
                "file": "movie.mp4",
                "title": "A Standalone Movie",
                "status": "done",
            },
        ])

        response = self.client.get("/api/status")
        media = {item["name"]: item for item in response.get_json()["media"]}

        self.assertEqual(media["episode.mp4"]["series"], "The Example Show")
        self.assertEqual(media["episode.mp4"]["season"], "02")
        self.assertEqual(media["episode.mp4"]["episode"], "03")
        self.assertEqual(media["movie.mp4"]["series"], "")
        self.assertEqual(media["movie.mp4"]["title"], "A Standalone Movie")

    def test_restore_from_icloud_fetches_missing_video_back_to_pi(self):
        app.write_downloads([{
            "id": "cloud-only",
            "file": "cloud-only.mp4",
            "status": "done",
            "icloud_synced": True,
        }])
        self.data_directory.joinpath("rclone.conf").write_text(
            "[icloud]\ntype = iclouddrive\n",
            encoding="utf-8",
        )

        def fake_run(command, **_kwargs):
            temporary = Path(command[3])
            temporary.write_bytes(b"restored mp4")
            return CompletedProcess(command, 0, "", "")

        with patch("app.subprocess.run", side_effect=fake_run) as run:
            target = app.restore_from_icloud("cloud-only.mp4")

        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), b"restored mp4")
        self.assertEqual(run.call_args.args[0][1:3], ["copyto", "icloud:Video Server/cloud-only.mp4"])
        self.assertTrue(app.read_downloads()[0]["local_restored_at"])
        self.assertNotIn("local_removed_at", app.read_downloads()[0])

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

    def test_admin_status_returns_active_downloads_and_media_for_management(self):
        video = self.media_directory / "clip.mp4"
        video.write_bytes(b"mp4 content")
        app.write_downloads([
            {"id": "active", "file": "clip.mp4", "title": "Clip", "status": "uploading"},
            {"id": "done", "file": "finished.mp4", "status": "done"},
            {"id": "failed", "file": "failed.mp4", "status": "error"},
        ])

        response = self.client.get("/api/admin/status")
        data = response.get_json()

        self.assertEqual([item["id"] for item in data["downloads"]], ["active"])
        self.assertEqual(data["media"][0]["name"], "clip.mp4")
        self.assertEqual(data["media"][0]["download_id"], "active")
        public_media = self.client.get("/api/status").get_json()["media"][0]
        self.assertNotIn("download_id", public_media)

    def test_admin_can_edit_media_metadata_and_clear_auto_detected_series(self):
        video = self.media_directory / "Example S01E02.mp4"
        video.write_bytes(b"mp4 content")
        app.write_downloads([{
            "id": "episode",
            "file": video.name,
            "title": "Example S01E02",
            "status": "done",
        }])

        response = self.client.patch(
            f"/api/media/{video.name}/metadata",
            json={
                "title": "A standalone film",
                "series": "",
                "season": "",
                "episode": "",
                "description": "Edited description",
                "channel": "Studio",
                "release_date": "2026",
                "age_rating": "16",
                "thumbnail": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["ok"])
        self.assertEqual(response.get_json()["media"]["title"], "A standalone film")
        public_media = self.client.get("/api/status").get_json()["media"][0]
        self.assertEqual(public_media["series"], "")
        self.assertEqual(public_media["description"], "Edited description")
        self.assertEqual(public_media["age_rating"], "16")
        self.assertTrue(app.read_downloads()[0]["metadata_manually_edited"])

        invalid_rating = self.client.patch(
            f"/api/media/{video.name}/metadata",
            json={"age_rating": "100"},
        )
        self.assertEqual(invalid_rating.status_code, 400)
        no_age_limit = self.client.patch(
            f"/api/media/{video.name}/metadata",
            json={"age_rating": "0"},
        )
        self.assertEqual(no_age_limit.status_code, 200)
        self.assertEqual(no_age_limit.get_json()["media"]["age_rating"], "0")

    def test_admin_can_delete_local_media_from_management_list(self):
        video = self.media_directory / "untracked.mp4"
        video.write_bytes(b"mp4 content")

        response = self.client.delete(f"/api/media/{video.name}")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(video.exists())
        self.assertEqual(app.read_downloads(), [])

    def test_admin_can_delete_icloud_video_from_management_list(self):
        video = self.media_directory / "cloud-clip.mp4"
        video.write_bytes(b"mp4 content")
        self.data_directory.joinpath("rclone.conf").write_text(
            "[icloud]\ntype = iclouddrive\n",
            encoding="utf-8",
        )
        app.write_downloads([{
            "id": "cloud-clip",
            "file": video.name,
            "title": "Cloud Clip",
            "status": "done",
            "icloud_synced": True,
        }])

        with patch("app.subprocess.run", return_value=CompletedProcess([], 0, "", "")) as run:
            response = self.client.delete(f"/api/media/{video.name}")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(video.exists())
        self.assertEqual(run.call_args.args[0][1:3], ["deletefile", "icloud:Video Server/cloud-clip.mp4"])
        self.assertEqual(app.read_downloads(), [])

    def test_video_play_updates_last_viewed_timestamp(self):
        video = self.media_directory / "clip.mp4"
        video.write_bytes(b"mp4 content")
        app.write_downloads([{"id": "clip-download", "file": "clip.mp4"}])

        response = self.client.post("/api/media/clip.mp4/viewed")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(app.read_downloads()[0]["last_viewed_at"])

    def test_admin_delete_removes_local_and_confirmed_icloud_video(self):
        video = self.media_directory / "clip.mp4"
        video.write_bytes(b"mp4 content")
        self.data_directory.joinpath("rclone.conf").write_text(
            "[icloud]\ntype = iclouddrive\n",
            encoding="utf-8",
        )
        app.write_downloads([{
            "id": "clip-download",
            "file": "clip.mp4",
            "status": "done",
            "icloud_synced": True,
        }])

        with patch("app.subprocess.run", return_value=CompletedProcess([], 0, "", "")) as run:
            response = self.client.delete("/api/download/clip-download")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(app.read_downloads(), [])
        self.assertFalse(video.exists())
        self.assertEqual(run.call_args.args[0][1:3], ["deletefile", "icloud:Video Server/clip.mp4"])

    def test_admin_delete_keeps_local_copy_if_icloud_delete_fails(self):
        video = self.media_directory / "clip.mp4"
        video.write_bytes(b"mp4 content")
        self.data_directory.joinpath("rclone.conf").write_text(
            "[icloud]\ntype = iclouddrive\n",
            encoding="utf-8",
        )
        app.write_downloads([{
            "id": "clip-download",
            "file": "clip.mp4",
            "status": "done",
            "icloud_synced": True,
        }])

        with patch(
            "app.subprocess.run",
            return_value=CompletedProcess([], 1, "", "iCloud unavailable"),
        ):
            response = self.client.delete("/api/download/clip-download")

        self.assertEqual(response.status_code, 502)
        self.assertTrue(video.is_file())
        saved = app.read_downloads()[0]
        self.assertEqual(saved["status"], "error")
        self.assertTrue(saved["icloud_synced"])

    def test_admin_delete_removes_local_only_video_without_rclone(self):
        video = self.media_directory / "local-only.mp4"
        video.write_bytes(b"mp4 content")
        app.write_downloads([{
            "id": "local-download",
            "file": "local-only.mp4",
            "status": "error",
            "icloud_synced": False,
        }])

        with patch("app.subprocess.run") as run:
            response = self.client.delete("/api/download/local-download")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(video.exists())
        self.assertEqual(app.read_downloads(), [])
        run.assert_not_called()

    def test_admin_cannot_delete_video_while_upload_is_running(self):
        video = self.media_directory / "clip.mp4"
        video.write_bytes(b"mp4 content")
        app.write_downloads([{
            "id": "uploading",
            "file": "clip.mp4",
            "status": "uploading",
            "icloud_synced": False,
        }])

        response = self.client.delete("/api/download/uploading")

        self.assertEqual(response.status_code, 409)
        self.assertTrue(video.is_file())
        self.assertEqual(app.read_downloads()[0]["status"], "uploading")

    def test_cache_rotation_removes_oldest_confirmed_icloud_copy(self):
        oldest = self.media_directory / "oldest.mp4"
        newest = self.media_directory / "newest.mp4"
        oldest.write_bytes(b"x" * 4)
        newest.write_bytes(b"x" * 4)
        staging = self.media_directory / ".staging" / "active"
        staging.mkdir(parents=True)
        (staging / "partial.download").write_bytes(b"x" * 3)
        app.write_downloads([
            {
                "id": "oldest",
                "file": "oldest.mp4",
                "icloud_synced": True,
                "last_viewed_at": "2099-01-01T00:00:00+00:00",
            },
            {
                "id": "newest",
                "file": "newest.mp4",
                "icloud_synced": True,
                "last_viewed_at": "2100-01-01T00:00:00+00:00",
            },
        ])

        with patch.object(app, "MAX_LOCAL_STORAGE_BYTES", 10):
            has_capacity = app.ensure_local_media_capacity()

        self.assertTrue(has_capacity)
        self.assertFalse(oldest.exists())
        self.assertTrue(newest.exists())
        records = app.read_downloads()
        self.assertTrue(records[0]["local_removed_at"])
        self.assertNotIn("local_removed_at", records[1])

    def test_startup_removes_abandoned_staging_files(self):
        staging = self.media_directory / ".staging" / "abandoned"
        staging.mkdir(parents=True)
        partial = staging / "unfinished.mp4.part"
        partial.write_bytes(b"partial")
        app.write_downloads([{"id": "stopped", "status": "downloading"}])

        app.recover_interrupted_downloads()

        self.assertFalse(partial.exists())
        self.assertEqual(app.read_downloads()[0]["status"], "error")

    def test_ingress_path_is_used_for_browser_assets(self):
        response = self.client.get("/", headers={"X-Ingress-Path": "/api/hassio_ingress/token"})

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"/api/hassio_ingress/token/static/app.js", response.data)


if __name__ == "__main__":
    unittest.main()
