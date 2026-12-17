# SPDX-License-Identifier: AGPL-3.0-only
import base64
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from ilb.api import Client
from ilb.runner import archive_account, due, lock, run, run_engine, database, recover_interrupted
from ilb.storage import BackupError, atomic_json, hashes, private_text, safe_path, verify_archive, reconcile_incomplete
from ilb.web import make_server
from tests.http_session import login_cookie, request as dashboard_request
from ilb.notify import send


PHOTO = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j2ioAAAAASUVORK5CYII=")


def uid(value):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, value))


def asset(name="photo.png", content=PHOTO, ident="photo"):
    return {"id": uid(ident), "originalFileName": name,
            "checksum": base64.b64encode(hashlib.sha1(content).digest()).decode(),
            "fileCreatedAt": "2020-01-02T03:04:05Z", "fileModifiedAt": "2020-01-02T03:04:05Z",
            "updatedAt": "2020-01-02T03:04:05Z", "type": "IMAGE", "isTrashed": False}


class FakeImmich:
    def __init__(self):
        self.items = [asset(), asset("photo.png", PHOTO + b"second", "photo2"), asset("ísland.png", PHOTO, "photo3")]
        self.content = {self.items[0]["id"]: PHOTO, self.items[1]["id"]: PHOTO + b"second", self.items[2]["id"]: PHOTO}
        self.downloads = 0
        self.requests = []
        self.repeat_page = False
        self.redirect = False
        self.active_accounts = set()
        self.omit_owners = False
        self.extra_assets = {}
        source = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, code, value, binary=False):
                data = value if binary else json.dumps(value).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Type", "application/octet-stream" if binary else "application/json")
                self.end_headers()
                self.wfile.write(data)

            def asset_response(self, item):
                value = dict(item)
                if not source.omit_owners:
                    value.setdefault('ownerId', uid(self.headers.get('x-api-key', '')))
                return value

            def do_GET(self):
                source.requests.append(("GET", self.path))
                key = self.headers.get("x-api-key", "")
                if key.startswith("invalid"):
                    return self.answer(401, {"message": "synthetic-key-should-not-leak"})
                if source.redirect:
                    self.send_response(302)
                    self.send_header("Location", "/elsewhere")
                    self.end_headers()
                    return
                if self.path.endswith("/users/me"):
                    return self.answer(200, {"id": uid(key), "isAdmin": False})
                if self.path.endswith("/server/ping"):
                    return self.answer(200, {"res": "pong"})
                if self.path.endswith("/original"):
                    source.downloads += 1
                    ident = self.path.split("/")[-2]
                    if ident in source.content:
                        return self.answer(200, source.content[ident], binary=True)
                ident = self.path.rsplit("/", 1)[-1]
                for item in source.items:
                    if item["id"] == ident:
                        return self.answer(200, self.asset_response(item))
                if ident in source.extra_assets:
                    return self.answer(200, self.asset_response(source.extra_assets[ident]))
                return self.answer(404, {})

            def do_POST(self):
                source.requests.append(("POST", self.path))
                if self.path != "/api/search/metadata":
                    return self.answer(403, {})
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                page = data.get("page", 1)
                items = source.items[(page-1)*2:page*2]
                next_page = "1" if source.repeat_page else (str(page+1) if page*2 < len(source.items) else "")
                self.answer(200, {"assets": {"items": [self.asset_response(item) for item in items], "nextPage": next_page, "total": len(source.items)}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class MVPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def fixture(self):
        metadata = asset()
        (self.root / "photo.png").write_bytes(PHOTO)
        atomic_json(self.root / "photo.png.json", metadata)
        return {metadata["id"]: metadata}

    def config(self, url, names=("john",)):
        config_dir = self.root / "config"
        config_dir.mkdir()
        backups = self.root / "backups"
        backups.mkdir()
        (backups / ".immich-local-backup").write_text("test-storage")
        accounts = []
        for name in names:
            path = config_dir / f"{name}.key"
            path.write_text("key-" + name)
            path.chmod(0o600)
            accounts.append({"name": name, "url": url, "key_file": path.name})
        config = {"accounts": accounts, "backup_root": str(backups), "destination_id": "test-storage",
                  "minimum_free_bytes": 0, "daily_at": "03:00", "timezone": "UTC", "email": {"enabled": False}}
        atomic_json(config_dir / "settings.json", config)
        return config_dir, config

    def test_verification_and_corruption(self):
        inventory = self.fixture()
        previous = verify_archive(self.root, inventory)
        self.assertEqual(previous["verified_files"], 1)
        (self.root / "photo.png").write_bytes(b"damaged")
        with self.assertRaisesRegex(BackupError, "corrupt"):
            verify_archive(self.root, inventory, previous)

    def test_remote_deletion_preserves_media_and_metadata(self):
        inventory = self.fixture()
        previous = verify_archive(self.root, inventory)
        current = verify_archive(self.root, {}, previous)
        self.assertEqual(current["verified_files"], 1)
        self.assertEqual((self.root / "photo.png").read_bytes(), PHOTO)

    def test_missing_original_and_incomplete_inventory(self):
        inventory = self.fixture()
        (self.root / "photo.png").unlink()
        with self.assertRaisesRegex(BackupError, "Missing original"):
            verify_archive(self.root, inventory)
        (self.root / "photo.png.json").unlink()
        with self.assertRaisesRegex(BackupError, "Incomplete archive"):
            verify_archive(self.root, inventory)

    def test_checksum_and_livephoto_component(self):
        inventory = self.fixture()
        inventory[next(iter(inventory))]["livePhotoVideoId"] = uid("motion")
        with self.assertRaisesRegex(BackupError, "motion component"):
            verify_archive(self.root, inventory)
        (self.root / "photo.png").write_bytes(b"bad")
        with self.assertRaisesRegex(BackupError, "checksum mismatch"):
            verify_archive(self.root, inventory)

    def test_paths_and_private_secrets(self):
        (self.root / "escape").symlink_to("/tmp", target_is_directory=True)
        for path in ("../outside", "/tmp/outside", "escape/outside"):
            with self.assertRaises(BackupError):
                safe_path(self.root, path)
        key = self.root / "key"
        key.write_text("synthetic")
        key.chmod(0o644)
        with self.assertRaises(BackupError):
            private_text(key)
        key.chmod(0o600)
        self.assertEqual(private_text(key), "synthetic")

    def test_crash_between_original_and_sidecar_preserves_orphan(self):
        original = self.root / "orphan.png"
        original.write_bytes(PHOTO)
        result = reconcile_incomplete(self.root)
        self.assertEqual(result["orphan_files_preserved"], 1)
        self.assertFalse(original.exists())
        recovered = list((self.root / ".ilb/quarantine").iterdir())
        self.assertEqual(recovered[0].read_bytes(), PHOTO)

    def test_missing_sidecar_rebuilt_from_verified_history(self):
        inventory = self.fixture()
        previous = verify_archive(self.root, inventory)
        (self.root / "photo.png.json").unlink()
        result = reconcile_incomplete(self.root, previous)
        self.assertEqual(result["sidecars_recovered"], 1)
        self.assertEqual(verify_archive(self.root, inventory, previous)["verified_files"], 1)

    def test_duplicate_run_lock(self):
        with lock(self.root):
            with self.assertRaisesRegex(BackupError, "is running"):
                lock(self.root)

    def test_schedule_catchup_once_per_configured_occurrence(self):
        config = {"timezone": "Atlantic/Reykjavik", "daily_at": "03:00"}
        now = dt.datetime(2026, 12, 6, 4, tzinfo=dt.timezone.utc)
        self.assertTrue(due(config, now, "2026-12-04T03:00:00+00:00"))
        self.assertFalse(due(config, now, "2026-12-06T03:01:00+00:00"))
        self.assertFalse(due(config, now.replace(hour=2), None))
        self.assertTrue(due(config, now, '2026-12-06T02:59:00+00:00'))
        self.assertFalse(due(config, now, '2026-12-06T03:00:00+00:00'))

    def test_dst_fall_back_does_not_repeat_daily_job(self):
        config = {"timezone": "America/New_York", "daily_at": "01:00"}
        now = dt.datetime(2026, 11, 1, 6, 30, tzinfo=dt.timezone.utc)
        self.assertFalse(due(config, now, "2026-11-01T05:00:00+00:00"))

    def test_partial_run_is_marked_interrupted_and_alerted(self):
        config_dir, config = self.config("https://example.invalid")
        with patch("ilb.runner.archive_account", side_effect=KeyboardInterrupt), patch("ilb.runner.send", return_value="sent") as notify:
            with self.assertRaises(KeyboardInterrupt):
                run(config_dir, "unused")
        with sqlite3.connect(config_dir / "history.sqlite") as db:
            self.assertEqual(db.execute("SELECT status,notification FROM runs").fetchone(), ("interrupted", "sent"))
        notify.assert_called_once()

    def test_restart_detects_abandoned_running_job(self):
        config_dir, config = self.config("https://example.invalid")
        with contextlib.closing(database(config_dir)) as db:
            db.execute("INSERT INTO runs VALUES ('old','2026-12-05',NULL,'running','[]','pending')")
            db.commit()
        with patch("ilb.runner.send", return_value="sent") as notify:
            recover_interrupted(config_dir)
            recover_interrupted(config_dir)
        notify.assert_called_once()
        with sqlite3.connect(config_dir / "history.sqlite") as db:
            self.assertEqual(db.execute("SELECT status,notification FROM runs").fetchone(), ("interrupted", "sent"))

    def test_engine_timeout_terminates_child(self):
        sleeper = self.root / "sleeper"
        sleeper.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n")
        sleeper.chmod(0o700)
        with self.assertRaises(subprocess.TimeoutExpired):
            run_engine(str(sleeper), {"url": "https://example.invalid"}, "secret", self.root, 0.05)

    def test_low_space_prevents_engine_start(self):
        config_dir, config = self.config("https://example.invalid")
        config["minimum_free_bytes"] = 2**62
        with self.assertRaisesRegex(BackupError, "insufficient free space"):
            archive_account(config, config_dir, config["accounts"][0], "unused", "test")

    def test_pagination_throttling_and_redirects_fail_closed(self):
        with FakeImmich() as source:
            client = Client(source.url, "key")
            self.assertEqual(len(client.inventory()), 3)
            source.repeat_page = True
            with self.assertRaisesRegex(BackupError, "repeated a pagination"):
                client.inventory()
            source.redirect = True
            with self.assertRaisesRegex(BackupError, "HTTP 302"):
                client.identity()
            self.assertNotIn(("GET", "/elsewhere"), source.requests)

    def test_owned_inventory_continues_past_partner_only_pages(self):
        with FakeImmich() as source:
            mine = uid('key-john')
            partner = dict(asset('../partner.jpg', ident='partner'), ownerId=uid('partner'))
            source.items = [partner, dict(partner, id=uid('partner2')), dict(asset(), ownerId=mine.upper())]
            client = Client(source.url, 'key-john')
            progress = []
            found = client.inventory(lambda page, count: progress.append((page, count)), owner_id=mine)
            self.assertEqual(set(found), {asset()['id']})
            self.assertEqual(progress, [(1, 0), (2, 1)])
            self.assertEqual(source.downloads, 0)
            source.items = source.items[:2]
            self.assertEqual(client.inventory(owner_id=mine), {})

    def test_owned_inventory_rejects_unknown_owners_without_running_downloader(self):
        with FakeImmich() as source:
            config_dir, config = self.config(source.url)
            for owner in (None, '', 'not-an-owner-id'):
                source.items = [dict(asset(), ownerId=owner)]
                with self.subTest(owner=owner), patch('ilb.runner.run_engine') as engine:
                    with self.assertRaisesRegex(BackupError, 'did not identify the media owner'):
                        archive_account(config, config_dir, config['accounts'][0], 'unused', 'bad-owner')
                    engine.assert_not_called()
            source.omit_owners = True
            source.items = [asset()]
            with self.assertRaisesRegex(BackupError, 'did not identify the media owner'):
                Client(source.url, 'key-john').inventory(owner_id=uid('key-john'))

    @unittest.skipUnless(os.environ.get('ILB_TEST_ENGINE'), 'Set ILB_TEST_ENGINE')
    def test_actual_engine_backs_up_only_owned_media_with_partner_timeline_enabled(self):
        with FakeImmich() as source:
            owner = uid('key-john')
            source.items = [dict(item, ownerId=owner) for item in source.items]
            own_ids = {item['id'] for item in source.items}
            partner = dict(asset('../partner.jpg', ident='partner'), ownerId=uid('partner'))
            source.items[:0] = [partner, dict(partner, id=uid('partner2'))]
            config_dir, config = self.config(source.url)
            account = config['accounts'][0]
            result = archive_account(config, config_dir, account, os.environ['ILB_TEST_ENGINE'], 'partners')
            self.assertEqual((result['status'], result['files'], result['current_assets'], result['added_files']), ('verified', 3, 3, 3))
            downloaded = {path.split('/')[-2] for method, path in source.requests if path.endswith('/original')}
            self.assertEqual(downloaded, own_ids)
            # A change in shared media must not invalidate the owned inventory.
            from ilb.runner import run_engine as real_engine
            def download_then_change_partner(*args, **kwargs):
                real_engine(*args, **kwargs)
                source.items[0]['updatedAt'] = '2026-12-16T20:00:00Z'
            with patch('ilb.runner.run_engine', side_effect=download_then_change_partner):
                repeat = archive_account(config, config_dir, account, os.environ['ILB_TEST_ENGINE'], 'partners-repeat')
            self.assertEqual((repeat['status'], repeat['added_files']), ('verified', 0))
            self.assertEqual(source.downloads, 3)
            def download_then_change_owned(*args, **kwargs):
                real_engine(*args, **kwargs)
                source.items[2]['updatedAt'] = '2026-12-16T20:01:00Z'
            with patch('ilb.runner.run_engine', side_effect=download_then_change_owned):
                with self.assertRaisesRegex(BackupError, 'Source changed during backup'):
                    archive_account(config, config_dir, account, os.environ['ILB_TEST_ENGINE'], 'owned-change')
            latest = Path(config['backup_root']) / account['name'] / '.ilb/latest.json'
            self.assertEqual(json.loads(latest.read_text())['run'], 'partners-repeat')

    @unittest.skipUnless(os.environ.get('ILB_TEST_ENGINE'), 'Set ILB_TEST_ENGINE')
    def test_actual_engine_rejects_foreign_live_photo_video_and_keeps_owned_motion(self):
        with FakeImmich() as source:
            source.items = source.items[:1]
            video = dict(asset('motion.mov', b'motion', 'motion'), type='VIDEO', ownerId=uid('partner'))
            source.items[0]['livePhotoVideoId'] = video['id']
            source.extra_assets[video['id']] = video
            source.content[video['id']] = b'motion'
            config_dir, config = self.config(source.url)
            account = config['accounts'][0]
            with self.assertRaisesRegex(BackupError, 'Archiver failed'):
                archive_account(config, config_dir, account, os.environ['ILB_TEST_ENGINE'], 'foreign-motion')
            self.assertFalse(any(path.endswith(video['id'] + '/original') for _, path in source.requests))
            destination = Path(config['backup_root']) / account['name']
            self.assertFalse((destination / '.ilb/latest.json').exists())
            video['ownerId'] = uid('key-john')
            result = archive_account(config, config_dir, account, os.environ['ILB_TEST_ENGINE'], 'owned-motion')
            self.assertEqual((result['status'], result['files'], result['current_assets']), ('verified', 2, 1))

    def test_four_accounts_continue_after_failure(self):
        config_dir, config = self.config("https://example.invalid", ("john", "jane", "alex", "sam"))
        def execute(config, directory, account, engine, ident):
            if account["name"] == "jane":
                raise BackupError("Immich API HTTP 401; check key")
            return {"account": account["name"], "status": "verified"}
        with patch("ilb.runner.archive_account", side_effect=execute), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(run(config_dir, "unused"))
        with sqlite3.connect(config_dir / "history.sqlite") as db:
            status, summary, notification = db.execute("SELECT status,summary,notification FROM runs").fetchone()
        self.assertEqual(status, "failed")
        self.assertEqual(len(json.loads(summary)), 4)
        self.assertEqual(notification, "disabled")

    def test_missing_destination_never_runs_engine(self):
        config_dir, config = self.config("https://example.invalid")
        (Path(config["backup_root"]) / ".immich-local-backup").unlink()
        with patch("ilb.runner.run_engine") as engine:
            with self.assertRaisesRegex(BackupError, "missing or wrong"):
                archive_account(config, config_dir, config["accounts"][0], "unused", "test")
            engine.assert_not_called()

    def test_email_delivery_and_failure_are_separate(self):
        config = {"email": {"enabled": True, "host": "smtp.invalid", "from": "a@example.com", "to": "b@example.com"}}
        with patch("ilb.notify.smtplib.SMTP") as smtp:
            smtp.return_value.__enter__.return_value.send_message.return_value = {}
            self.assertEqual(send(config, self.root, "test", "body"), "sent")
            smtp.return_value.__enter__.return_value.starttls.assert_called_once()
        with patch("ilb.notify.smtplib.SMTP", side_effect=OSError("secret")), patch("ilb.notify.time.sleep"):
            result = send(config, self.root, "test", "body")
            self.assertIn("failed", result)
            self.assertNotIn("secret", result)

    def test_dashboard_auth_and_no_secret_content(self):
        config_dir, config = self.config("https://example.invalid")
        server = make_server(config_dir, "dashboard-secret", ("127.0.0.1", 0))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            self.assertEqual(dashboard_request(url.rstrip('/'), '/')[0], 303)
            cookie = login_cookie(url.rstrip('/'), 'admin', 'dashboard-secret')
            req = urllib.request.Request(url, headers={"Cookie": cookie})
            with urllib.request.urlopen(req) as response:
                page = response.read().decode()
            self.assertIn("john", page)
            self.assertNotIn("key-john", page)
            self.assertNotIn("dashboard-secret", page)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    @unittest.skipUnless(os.environ.get("ILB_TEST_ENGINE"), "Set ILB_TEST_ENGINE to the patched archiver binary")
    def test_actual_engine_automatically_retries_source_changes_and_preserves_last_verified_manifest(self):
        with FakeImmich() as source:
            directory, config = self.config(source.url)
            engine = os.environ['ILB_TEST_ENGINE']
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(run(directory, engine))
            from ilb.runner import run_engine as real_engine
            calls = 0
            extra = asset('arrived-during-backup.png', PHOTO + b'new', 'arrived-during-backup')
            def download_then_add(*args, **kwargs):
                nonlocal calls
                real_engine(*args, **kwargs)
                calls += 1
                if calls == 1:
                    source.items.append(extra)
                    source.content[extra['id']] = PHOTO + b'new'
            with patch('ilb.runner.run_engine', side_effect=download_then_add), patch('ilb.runner.wait_source_retry') as waiting, contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(run(directory, engine))
            waiting.assert_called_once_with(60)
            self.assertEqual((calls, source.downloads), (2, 4))
            with contextlib.closing(database(directory)) as db:
                rows = db.execute('SELECT id,status,summary FROM runs ORDER BY rowid').fetchall()
            result = json.loads(rows[-1][2])[0]
            self.assertEqual((result['source_retries'], result['files'], result['added_files']), (1, 4, 1))
            latest = Path(config['backup_root']) / 'john/.ilb/latest.json'
            saved = latest.read_bytes()
            calls = 0
            def download_then_keep_changing(*args, **kwargs):
                nonlocal calls
                real_engine(*args, **kwargs)
                calls += 1
                source.items[0]['updatedAt'] = f'2026-12-17T01:00:0{calls}Z'
            with patch('ilb.runner.run_engine', side_effect=download_then_keep_changing), patch('ilb.runner.wait_source_retry'), contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(run(directory, engine))
            self.assertEqual((calls, source.downloads), (3, 4))
            self.assertEqual(latest.read_bytes(), saved)
            manifest = json.loads(saved)
            for relative, record in manifest['files'].items():
                self.assertEqual(hashes(latest.parent.parent / relative)[1], record['sha256'])

    @unittest.skipUnless(os.environ.get("ILB_TEST_ENGINE"), "Set ILB_TEST_ENGINE to the patched archiver binary")
    def test_actual_engine_incremental_collision_deleted_media_and_portability(self):
        with FakeImmich() as source:
            config_dir, config = self.config(source.url)
            engine = os.environ["ILB_TEST_ENGINE"]
            account = config["accounts"][0]
            result = archive_account(config, config_dir, account, engine, "first")
            self.assertEqual(result["files"], 3)
            self.assertEqual(result["added_files"], 3)
            self.assertEqual(result["added_bytes"], sum(len(v) for v in source.content.values()))
            self.assertEqual(source.downloads, 3)
            result = archive_account(config, config_dir, account, engine, "second")
            self.assertEqual((result["added_files"], result["added_bytes"]), (0, 0))
            self.assertEqual(source.downloads, 3)
            extra = asset("new-photo.png", PHOTO + b"new-original", "new-photo")
            source.items.append(extra)
            source.content[extra["id"]] = PHOTO + b"new-original"
            added = archive_account(config, config_dir, account, engine, "added")
            self.assertEqual((added["added_files"], added["added_bytes"]), (1, len(source.content[extra["id"]])))
            self.assertEqual(source.downloads, 4)
            source.items = []
            result = archive_account(config, config_dir, account, engine, "third")
            self.assertEqual(result["added_files"], 0)
            self.assertEqual(result["files"], 4)
            archive = Path(config["backup_root"]) / "john"
            manifest = json.loads((archive / ".ilb/latest.json").read_text())
            for relative, record in manifest["files"].items():
                self.assertEqual(hashes(archive / relative)[1], record["sha256"])
            self.assertEqual(len(list((archive / ".ilb/manifests").glob("*.json"))), 4)
            self.assertFalse(any(path.startswith("/api/jobs") for _, path in source.requests))

    @unittest.skipUnless(os.environ.get("ILB_TEST_ENGINE"), "Set ILB_TEST_ENGINE")
    def test_actual_engine_checksum_failure_no_final_original(self):
        with FakeImmich() as source:
            source.items = source.items[:1]
            source.content[source.items[0]["id"]] = b"wrong bytes"
            env = {**os.environ, "IMMICH_API_KEY": "test-key"}
            result = subprocess.run([os.environ["ILB_TEST_ENGINE"], "--url", source.url,
                                     "--dir", str(self.root), "--retries", "0"], env=env, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(list(self.root.rglob("*.png")))

    @unittest.skipUnless(os.environ.get("ILB_TEST_ENGINE"), "Set ILB_TEST_ENGINE")
    def test_actual_engine_identity_change_rejected_and_corruption_reported(self):
        with FakeImmich() as source:
            config_dir, config = self.config(source.url)
            account = config["accounts"][0]
            engine = os.environ["ILB_TEST_ENGINE"]
            archive_account(config, config_dir, account, engine, "first")
            key = config_dir / "john.key"
            key.write_text("different-account-key")
            with self.assertRaisesRegex(BackupError, "identity changed"):
                archive_account(config, config_dir, account, engine, "second")
            key.write_text("key-john")
            original = next((Path(config["backup_root"]) / "john").rglob("*.png"))
            original.write_bytes(b"corrupt")
            with self.assertRaisesRegex(BackupError, "corrupt"):
                archive_account(config, config_dir, account, engine, "third")


if __name__ == "__main__":
    unittest.main()
