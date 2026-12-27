"""TASK-C1: workspace initialisation + SQLite (WAL) repositories."""
import shutil
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.db import Database, init_workspace  # noqa: E402
from backend.db import repositories as repo  # noqa: E402


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"c1_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestWorkspaceInit(TempDir):
    def test_creates_layout_and_db(self):
        ws = init_workspace(self.tmp / "ws")
        root = Path(ws["path"])
        for name in ("recordings", "outputs", "emotes",
                     ".emote-app", ".emote-app/logs",
                     ".emote-app/temp/biliup", ".emote-app/secrets"):
            self.assertTrue((root / name).is_dir(), name)
        self.assertTrue((root / ".emote-app" / "app.db").is_file())
        self.assertEqual(ws["schema_version"], 2)
        self.assertIsNotNone(ws["default_profile_id"])

    def test_wal_mode_and_tables(self):
        ws = init_workspace(self.tmp / "ws")
        db = Database(ws["db"])
        mode = db.scalar("PRAGMA journal_mode")
        self.assertEqual(str(mode).lower(), "wal")
        tables = {r["name"] for r in db.query(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for expected in ("workspaces", "profiles", "rooms", "sessions",
                         "tasks", "upload_chunks", "accounts"):
            self.assertIn(expected, tables)
        db.close()

    def test_missing_dir_rejected_when_create_false(self):
        from backend.db.workspace import WorkspaceError
        with self.assertRaises(WorkspaceError):
            init_workspace(self.tmp / "nope", create=False)

    def test_switch_current_workspace(self):
        ws1 = init_workspace(self.tmp / "ws1")
        ws2 = init_workspace(self.tmp / "ws2")
        db = Database(ws2["db"])
        # each workspace has its own DB; current is per DB
        cur = repo.get_current_workspace(db)
        self.assertEqual(cur["path"], ws2["path"])
        repo.set_current_workspace(db, ws1["path"])
        self.assertEqual(repo.get_current_workspace(db)["path"], ws1["path"])
        db.close()


class TestRepositories(TempDir):
    def setUp(self):
        super().setUp()
        self.ws = init_workspace(self.tmp / "ws")
        self.db = Database(self.ws["db"])

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def test_profile_crud(self):
        profiles = repo.list_profiles(self.db)
        self.assertEqual(len(profiles), 1)
        p = repo.create_profile(
            self.db, "夜间预设", emote={"enable_raw_harvest": False},
            encode={"encoder": "libx265"}, upload={"dryRun": True})
        self.assertEqual(p["emote"]["enable_raw_harvest"], False)
        updated = repo.update_profile(self.db, p["id"], name="夜间2",
                                      split={"enabled": True})
        self.assertEqual(updated["name"], "夜间2")
        self.assertTrue(updated["split"]["enabled"])
        self.assertTrue(repo.delete_profile(self.db, p["id"]))
        self.assertIsNone(repo.get_profile(self.db, p["id"]))

    def test_room_session_task_flow(self):
        room = repo.upsert_room(self.db, 12345, name="示例主播",
                                auto_record=True, auto_pipeline=True)
        self.assertEqual(room["room_id"], 12345)
        self.assertEqual(room["auto_pipeline"], 1)
        room = repo.upsert_room(self.db, 12345, name="改名")
        self.assertEqual(room["name"], "改名")
        self.assertEqual(len(repo.list_rooms(self.db)), 1)

        sess = repo.upsert_session(self.db, 12345, "12345_20261227",
                                   record_date="20261227",
                                   live_title="示例直播")
        repo.add_session_file(self.db, sess["id"], "/tmp/a.flv")
        repo.add_session_file(self.db, sess["id"], "/tmp/a.xml")
        sess = repo.get_session(self.db, sess["id"])
        self.assertEqual(len(sess["raw_files"]), 2)

        t1 = repo.create_task(self.db, sess["id"], "align")
        t2 = repo.create_task(self.db, sess["id"], "upload")
        self.assertEqual(t1["status"], "PENDING")
        repo.update_task(self.db, t1["id"], status="RUNNING")
        repo.update_task(self.db, t2["id"], status="RUNNING")
        self.assertEqual(repo.reset_running_tasks(self.db), 2)
        self.assertEqual(repo.get_task(self.db, t1["id"])["status"], "PENDING")
        self.assertEqual(repo.get_task(self.db, t1["id"])["error_code"],
                         "restarted")
        repo.update_task(self.db, t2["id"], status="SUCCEEDED",
                         external_id="BV1xx411c7mD", output={"bvid": "BV1xx411c7mD"})
        done = repo.get_task(self.db, t2["id"])
        self.assertEqual(done["external_id"], "BV1xx411c7mD")
        self.assertEqual(done["output"]["bvid"], "BV1xx411c7mD")

    def test_upload_chunks_and_accounts(self):
        sess = repo.upsert_session(self.db, 1, "1_20261227")
        task = repo.create_task(self.db, sess["id"], "upload")
        chunk = repo.upsert_upload_chunk(
            self.db, task["id"], "a.mp4", 100, 12345,
            upload_id="up-1", upos_uri="bucket/a.mp4",
            endpoint="https://upos.example", auth="sign",
            chunk_size=10, done_parts=[1, 2])
        self.assertEqual(chunk["done_parts"], [1, 2])
        chunk = repo.upsert_upload_chunk(
            self.db, task["id"], "a.mp4", 100, 12345,
            upload_id="up-1", upos_uri="bucket/a.mp4",
            endpoint="https://upos.example", auth="sign",
            chunk_size=10, done_parts=[1, 2, 3])
        self.assertEqual(chunk["done_parts"], [1, 2, 3])
        self.assertEqual(len(repo.list_upload_chunks(self.db, task["id"])), 1)

        acc = repo.upsert_account(self.db, "upload", mid="10001",
                                  uname="示例用户", secret_ref="secrets/x.json")
        self.assertEqual(acc["role"], "upload")
        acc = repo.update_account_verify(self.db, acc["id"], True, "ok")
        self.assertEqual(acc["last_check_ok"], 1)
        self.assertEqual(len(repo.list_accounts(self.db, "upload")), 1)
        self.assertTrue(repo.delete_account(self.db, acc["id"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
