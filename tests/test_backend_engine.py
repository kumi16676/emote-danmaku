"""TASK-C3: workflow planner, state machine, debounce and task runner."""
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.adapters import AdapterError, ProcessResult  # noqa: E402
from backend.db import Database, init_workspace  # noqa: E402
from backend.db import repositories as repo  # noqa: E402
from backend.engine import (  # noqa: E402
    EventBus,
    TaskRunner,
    WebhookDebouncer,
    can_transition,
    check_disk_space,
    create_workflow,
    plan_steps,
    validate_step,
)
from backend.engine.workflow_planner import plan_steps as _plan_steps  # noqa: E402


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"c3_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.ws = init_workspace(self.tmp / "ws")
        self.db = Database(self.ws["db"])
        self.paths = {
            "root": Path(self.ws["path"]),
            "recordings": Path(self.ws["recordings"]),
            "outputs": Path(self.ws["outputs"]),
            "emotes": Path(self.ws["emotes"]),
            "logs": Path(self.ws["logs"]),
            "temp": Path(self.ws["temp"]),
            "secrets": Path(self.ws["secrets"]),
            "db": Path(self.ws["db"]),
        }
        self.profile = repo.ensure_default_profile(self.db)
        self.session = repo.upsert_session(self.db, 12345, "12345_20261227")

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestPlannerAndStateMachine(TempDir):
    def test_default_plan(self):
        steps = plan_steps(self.profile)
        self.assertEqual(steps, ["align", "emote_fetch", "make_ass", "burn",
                                 "upload"])

    def test_optional_steps(self):
        profile = dict(self.profile)
        profile["split"] = {"enabled": True}
        profile["post"] = {"backup": {"enabled": True},
                           "cleanup": {"mode": "delete"}}
        steps = plan_steps(profile)
        self.assertEqual(steps, ["align", "emote_fetch", "make_ass", "burn",
                                 "split", "upload", "backup", "cleanup"])

    def test_state_machine(self):
        self.assertTrue(validate_step("upload"))
        self.assertFalse(validate_step("nope"))
        self.assertTrue(can_transition("PENDING", "RUNNING"))
        self.assertTrue(can_transition("RUNNING", "RETRY_WAIT"))
        self.assertFalse(can_transition("SUCCEEDED", "RUNNING"))

    def test_create_workflow(self):
        tasks = create_workflow(self.db, self.session["id"], self.profile,
                                payload={"video": "a.flv"})
        self.assertEqual([t["step"] for t in tasks], plan_steps(self.profile))
        self.assertEqual(tasks[0]["payload"]["video"], "a.flv")
        self.assertEqual(tasks[0]["status"], "PENDING")


class TestEventBusAndDebounce(unittest.TestCase):
    def test_event_bus(self):
        bus = EventBus()
        got = []
        unsub = bus.subscribe(got.append)
        bus.publish("task.updated", {"id": 1})
        self.assertEqual(got[0]["type"], "task.updated")
        self.assertEqual(got[0]["data"]["id"], 1)
        unsub()
        bus.publish("task.updated", {"id": 2})
        self.assertEqual(len(got), 1)
        self.assertEqual(len(bus.history()), 2)

    def test_debouncer_resets_timer(self):
        fired = []
        ev = threading.Event()

        def cb(key):
            fired.append(key)
            ev.set()

        deb = WebhookDebouncer(delay=0.08, callback=cb)
        deb.schedule("room1")
        deb.schedule("room1")
        self.assertTrue(ev.wait(2.0))
        time.sleep(0.1)
        self.assertEqual(fired, ["room1"])
        self.assertFalse(deb.pending("room1"))

    def test_debouncer_cancel(self):
        fired = []
        deb = WebhookDebouncer(delay=0.05, callback=fired.append)
        deb.schedule("x")
        deb.cancel("x")
        time.sleep(0.15)
        self.assertEqual(fired, [])


class TestTaskRunner(TempDir):
    def _runner(self, handlers, adapters=None):
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe(self.events.append)
        return TaskRunner(self.db, self.paths, bus=self.bus,
                          adapters=adapters or {}, handlers=handlers)

    def _run_chain(self, steps, handlers, adapters=None):
        runner = self._runner(handlers, adapters)
        profile = dict(self.profile)
        profile["id"] = self.profile["id"]
        profile["split"] = {"enabled": False}
        profile["post"] = {"backup": {"enabled": False},
                           "cleanup": {"mode": "keep"}}
        # create tasks with only requested steps by monkeypatching plan_steps
        with mock.patch("backend.engine.workflow_planner.plan_steps",
                        return_value=list(steps)):
            tasks = create_workflow(self.db, self.session["id"], profile,
                                    payload={"video": "in.flv"})
        results = []
        for t in tasks:
            results.append(runner.run_task_now(t["id"]))
        return runner, tasks, results

    def test_success_chain_progress_log_and_artifacts(self):
        def h(step, out):
            def _h(ctx, task):
                ctx.progress({"current": 1, "total": 2, "speed": 3.0,
                              "eta": 4.0})
                ctx.log(f"{step} log")
                return dict(out)
            return _h

        handlers = {
            "align": h("align", {"xml": "a.xml"}),
            "make_ass": h("make_ass", {"plain_ass": "p.ass",
                                       "emote_ass": "e.ass"}),
            "burn": h("burn", {"outputs": ["out.mp4"]}),
            "upload": h("upload", {"bvid": "BV1xx411c7mD",
                                   "external_id": "BV1xx411c7mD"}),
        }
        runner, tasks, results = self._run_chain(
            ["align", "make_ass", "burn", "upload"], handlers)
        self.assertTrue(all(r["status"] == "SUCCEEDED" for r in results))
        self.assertEqual(results[-1]["external_id"], "BV1xx411c7mD")
        # artifact propagation: upload task should know about burn outputs
        upload_task = repo.get_task(self.db, tasks[-1]["id"])
        self.assertEqual(upload_task["payload"]["outputs"], ["out.mp4"])
        self.assertEqual(upload_task["payload"]["xml"], "a.xml")
        # log file exists and progress/log events published
        log_path = Path(results[0]["log_path"])
        self.assertTrue(log_path.is_file())
        self.assertIn("align log", log_path.read_text(encoding="utf-8"))
        types = {e["type"] for e in self.events}
        self.assertIn("task.updated", types)
        self.assertIn("task.progress", types)
        self.assertIn("task.log", types)

    def test_cancel_running_task(self):
        started = threading.Event()

        def slow(ctx, task):
            started.set()
            ctx.cancel_event.wait(2.0)
            raise AdapterError("cancelled", "取消")

        runner = self._runner({"align": slow})
        task = repo.create_task(self.db, self.session["id"], "align")
        box = {}

        def run():
            box["task"] = runner.run_task_now(task["id"])

        th = threading.Thread(target=run)
        th.start()
        self.assertTrue(started.wait(2.0))
        runner.cancel_task(task["id"])
        th.join(3.0)
        self.assertFalse(th.is_alive())
        self.assertEqual(repo.get_task(self.db, task["id"])["status"],
                         "CANCELLED")

    def test_retry_failed_task(self):
        state = {"n": 0}

        def flaky(ctx, task):
            state["n"] += 1
            if state["n"] == 1:
                raise AdapterError("boom", "第一次失败", retryable=False)
            return {"ok": True}

        runner = self._runner({"align": flaky})
        task = repo.create_task(self.db, self.session["id"], "align")
        first = runner.run_task_now(task["id"])
        self.assertEqual(first["status"], "FAILED")
        self.assertEqual(first["error_code"], "boom")
        retried = runner.retry_task(task["id"])
        self.assertEqual(retried["status"], "PENDING")
        second = runner.run_task_now(task["id"])
        self.assertEqual(second["status"], "SUCCEEDED")

    def test_disk_low_goes_to_retry_wait_and_alerts(self):
        def low(ctx, task):
            raise AdapterError("disk_low", "空间不足", retryable=True)

        runner = self._runner({"burn": low})
        task = repo.create_task(self.db, self.session["id"], "burn")
        res = runner.run_task_now(task["id"])
        self.assertEqual(res["status"], "RETRY_WAIT")
        self.assertEqual(res["error_code"], "disk_low")
        self.assertTrue(any(e["type"] == "room.alert" for e in self.events))

    def test_check_disk_space(self):
        with mock.patch("backend.engine.task_runner.shutil.disk_usage") as m:
            m.return_value = mock.Mock(free=100)
            self.assertTrue(check_disk_space(self.paths["outputs"], 50))
            self.assertFalse(check_disk_space(self.paths["outputs"], 100))

    def test_crash_recovery(self):
        runner = self._runner({})
        task = repo.create_task(self.db, self.session["id"], "align",
                                status="RUNNING")
        self.assertEqual(runner.recover(), 1)
        self.assertEqual(repo.get_task(self.db, task["id"])["status"],
                         "PENDING")
        self.assertEqual(repo.get_task(self.db, task["id"])["error_code"],
                         "restarted")

    def test_upload_skips_when_already_uploaded_and_defaults_dry_run(self):
        calls = []

        class FakeUploader:
            def upload(self, folder, cfg, **kw):
                calls.append(kw)
                return {"bvid": "BV1new", "status": "dry_run"}

        profile = dict(self.profile)
        profile["id"] = self.profile["id"]
        profile["upload"] = {"method": "cookie", "enabled": False}
        tasks = []
        with mock.patch("backend.engine.workflow_planner.plan_steps",
                        return_value=["upload"]):
            tasks = create_workflow(self.db, self.session["id"], profile)
        runner = self._runner({}, adapters={"cookie": FakeUploader()})
        res = runner.run_task_now(tasks[0]["id"])
        self.assertEqual(res["status"], "SUCCEEDED")
        self.assertTrue(calls[0]["dry_run"])

        # second upload task in same session must be skipped
        task2 = repo.create_task(self.db, self.session["id"], "upload")
        res2 = runner.run_task_now(task2["id"])
        self.assertEqual(res2["status"], "SKIPPED")
        self.assertEqual(len(calls), 1)

    def test_real_handlers_with_fake_adapters(self):
        video = self.paths["recordings"] / "录制-1-20261227-100000-1-x.flv"
        video.write_bytes(b"fake-video")
        xml = self.paths["recordings"] / "录制-1-20261227-100000-1-x.xml"
        xml.write_text(
            '<?xml version="1.0" encoding="utf-8"?><i>'
            '<d p="1.0,1,25,16777215,0,0,1,0" user="a">普通弹幕</d></i>',
            "utf-8")

        class FakeDF:
            def convert(self, xml_path, out_ass, **kw):
                Path(out_ass).write_text(
                    "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\n"
                    "PlayResY: 1080\n\n[V4+ Styles]\n"
                    "Format: Name, Fontname, Fontsize, PrimaryColour, "
                    "SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
                    "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
                    "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
                    "MarginV, Encoding\n"
                    "Style: R2L,Microsoft YaHei,38,&H00FFFFFF,&H00FFFFFF,"
                    "&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,8,0,0,0,1\n\n"
                    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, "
                    "MarginR, MarginV, Effect, Text\n", encoding="utf-8-sig")
                return {"ok": True}

        class FakeFF:
            def probe(self, video):
                return {"width": 1920, "height": 1080, "duration": 10.0}

            def encode(self, video, ass, output, **kw):
                Path(output).write_bytes(b"mp4")
                return {"ok": True}

        class FakeUploader:
            def upload(self, folder, cfg, **kw):
                return {"status": "dry_run", "bvid": "", "dry_run": True}

        adapters = {"danmaku_factory": FakeDF(), "ffmpeg": FakeFF(),
                    "cookie": FakeUploader(), "biliup": FakeUploader()}
        runner = self._runner({}, adapters=adapters)
        profile = dict(self.profile)
        profile["id"] = self.profile["id"]
        with mock.patch("backend.engine.workflow_planner.plan_steps",
                        return_value=["align", "emote_fetch", "make_ass",
                                      "burn", "upload"]):
            tasks = create_workflow(self.db, self.session["id"], profile,
                                    payload={"video": str(video),
                                             "xml": str(xml)})
        for t in tasks:
            res = runner.run_task_now(t["id"])
            self.assertEqual(res["status"], "SUCCEEDED",
                             f"{t['step']}: {res.get('error_msg')}")
        out_files = list(self.paths["outputs"].glob("*.mp4"))
        self.assertTrue(out_files)


if __name__ == "__main__":
    unittest.main(verbosity=2)
