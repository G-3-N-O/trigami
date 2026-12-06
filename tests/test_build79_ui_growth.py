"""Build 79 (NEXT_BUILD 198): the web UI side of "Let big jobs grow". The setting (default, validation, saving through the real
API, rollback safety against the 1.16.1 loader), the runner handing the mode to the agent, and the one "A job got more room" notice.
Fakes only: the stub model server, the in-memory secret store and the fake push transport of test_build44_notify."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import growth
from trigami.ui import runner as runner_mod
from trigami.ui.store import ADVANCED_DEFAULTS, ApiError, GuiConfig, check_advanced

from . import test_build44_notify as t44
from .stub_server import OPENAI_PATH, oa_text
from .test_job_ui import PLAN2, Approver, JobCase, one_milestone_run
from .ui_harness import GuiCase

ROOT = Path(__file__).resolve().parent.parent
OLD_COMMIT = "fe98577"  # 1.16.1: its store.py is the loader a rollback runs


def old_store():
    """The 1.16.1 store.py as a module, loaded from git, or None when git or the commit is not there."""
    git = shutil.which("git")
    if not git:
        return None
    try:
        src = subprocess.run([git, "show", f"{OLD_COMMIT}:trigami/ui/store.py"], cwd=str(ROOT), capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    name = "trigami.ui.store_1161"
    spec = importlib.util.spec_from_loader(name, loader=None)
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "trigami.ui"
    sys.modules[name] = mod
    try:
        exec(compile(src.decode("utf-8"), f"{OLD_COMMIT}:store.py", "exec"), mod.__dict__)
    except Exception:
        sys.modules.pop(name, None)
        return None
    return mod


class SettingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, data) -> None:
        (self.home / "gui.json").write_text(json.dumps(data), encoding="utf-8")

    def disk(self) -> dict:
        return json.loads((self.home / "gui.json").read_text(encoding="utf-8"))

    def test_the_default_is_on_with_no_file_and_with_an_old_file(self):
        self.assertEqual(GuiConfig(self.home).advanced()["grow_jobs"], "on")
        self.write({"advanced": {"max_steps": 80, "probe_recall": True}, "ui": {"theme": "light"}})  # a gui.json from before build 79
        out = GuiConfig(self.home).advanced()
        self.assertEqual(out["grow_jobs"], "on")
        self.assertEqual(out["max_steps"], 80)
        self.assertEqual(GuiConfig(self.home).grow_mode(), growth.DEFAULT_MODE)

    def test_only_on_and_off_are_accepted(self):
        for ok in growth.MODES:
            self.assertEqual(check_advanced({"grow_jobs": ok}), {"grow_jobs": ok})
        for stale in ("ceiling", "none"):  # build 85: a stale cached page may still send these; stored as on
            self.assertEqual(check_advanced({"grow_jobs": stale}), {"grow_jobs": "on"})
        for bad in ("", "Off", "always", None, True, 1, ["off"]):
            with self.assertRaises(ApiError) as cm:
                check_advanced({"grow_jobs": bad})
            self.assertEqual(cm.exception.status, 400)
            self.assertIn("on or off", cm.exception.message)

    def test_a_stored_value_that_is_not_on_or_off_reads_as_the_default(self):
        for junk in ("yes", 5, None, ["none"], {"a": 1}):
            self.write({"grow_jobs": junk})
            self.assertEqual(GuiConfig(self.home).advanced()["grow_jobs"], "on")

    def test_an_upgrade_reads_the_old_values_as_on_and_keeps_an_explicit_off(self):
        for old, want in (("ceiling", "on"), ("none", "on"), ("on", "on"), ("off", "off")):
            self.write({"grow_jobs": old})
            self.assertEqual(GuiConfig(self.home).advanced()["grow_jobs"], want, old)
            self.assertEqual(GuiConfig(self.home).grow_mode(), want, old)
        self.write({"advanced": {"max_steps": 80}})  # no key at all (an older file)
        self.assertEqual(GuiConfig(self.home).grow_mode(), "on")

    def test_it_is_stored_beside_the_advanced_section_not_inside_it(self):
        cfg = GuiConfig(self.home)
        cfg.update("advanced", check_advanced({"max_steps": 120, "grow_jobs": "off"}))
        saved = self.disk()
        self.assertEqual(saved["grow_jobs"], "off")
        self.assertEqual(saved["advanced"], {"max_steps": 120})
        self.assertTrue(set(saved["advanced"]) <= set(ADVANCED_DEFAULTS))  # 1.16.1 drops a section with a key it does not know
        self.assertEqual(GuiConfig(self.home).advanced()["grow_jobs"], "off")
        cfg.update("advanced", check_advanced({"max_steps": 90}))  # a later save of something else keeps it
        self.assertEqual(self.disk()["grow_jobs"], "off")

    def test_saving_only_this_setting_works_on_a_new_file(self):
        out = GuiConfig(self.home).update("advanced", {"grow_jobs": "off"})
        self.assertEqual(out["grow_jobs"], "off")
        self.assertEqual(self.disk(), {"grow_jobs": "off"})

    def test_the_1_16_1_loader_still_reads_every_other_setting_from_a_file_written_by_this_code(self):
        old = old_store()
        if old is None:
            self.skipTest(f"git or commit {OLD_COMMIT} is not available")
        cfg = GuiConfig(self.home)
        cfg.update("ui", {"theme": "light", "text_size": 1.1})
        cfg.update("advanced", check_advanced({"max_steps": 77, "compact_at": 60, "confirm_timeout_s": 120.0, "probe_recall": True,
                                               "install_scope": "machine", "job_planner": "api", "grow_jobs": "off"}))
        cfg.remember_project("C:/work/one")
        new_adv = cfg.advanced()
        old_adv = old.GuiConfig(self.home).advanced()
        self.assertNotIn("grow_jobs", old_adv)
        for key in ("max_steps", "compact_at", "confirm_timeout_s", "probe_recall", "install_scope", "job_planner"):
            self.assertEqual(old_adv[key], new_adv[key], key)
        self.assertEqual(old_adv["max_steps"], 77)  # the section was not dropped
        self.assertEqual(old.GuiConfig(self.home).ui()["theme"], "light")
        self.assertEqual(old.GuiConfig(self.home).projects(), ["C:/work/one"])
        # the old code saving something else keeps the new top-level key, so a roll forward again finds it
        old.GuiConfig(self.home).update("advanced", {"max_steps": 50})
        self.assertEqual(GuiConfig(self.home).advanced()["grow_jobs"], "off")
        self.assertEqual(GuiConfig(self.home).advanced()["max_steps"], 50)

    def test_a_key_inside_advanced_would_have_been_dropped_by_1_16_1(self):
        """The reason the setting is not stored inside the advanced section (pins the finding)."""
        old = old_store()
        if old is None:
            self.skipTest(f"git or commit {OLD_COMMIT} is not available")
        self.write({"advanced": {"max_steps": 77, "grow_jobs": "off"}})
        self.assertEqual(old.GuiConfig(self.home).advanced()["max_steps"], old.ADVANCED_DEFAULTS["max_steps"])


class SettingApiTests(GuiCase):
    def test_get_put_roundtrip_through_the_real_handler(self):
        self.assertEqual(self.c.get("/api/advanced")[2]["grow_jobs"], "on")
        s, _h, body = self.c.request("PUT", "/api/advanced", {"grow_jobs": "on"})
        self.assertEqual((s, body["grow_jobs"]), (200, "on"))
        self.assertEqual(self.c.get("/api/advanced")[2]["grow_jobs"], "on")
        s, _h, body = self.c.request("PUT", "/api/advanced", {"max_steps": 99, "grow_jobs": "off"})
        self.assertEqual((s, body["grow_jobs"], body["max_steps"]), (200, "off", 99))
        self.assertEqual(self.inst.app.config.grow_mode(), "off")
        s, _h, body = self.c.request("PUT", "/api/advanced", {"grow_jobs": "sometimes"})
        self.assertEqual(s, 400)
        self.assertIn("grow_jobs", body["error"])
        self.assertEqual(self.c.get("/api/advanced")[2]["grow_jobs"], "off")  # a refused save changes nothing
        disk = json.loads((Path(self.inst.app.home) / "gui.json").read_text(encoding="utf-8"))
        self.assertNotIn("grow_jobs", disk["advanced"])

    def test_gui_json_is_not_a_watched_settings_file(self):
        """The tripwire watches config.toml, the policy files, skills and the like; gui.json is not among them, so the new key can
        create no held item."""
        from trigami import tripwire
        self.assertNotIn("gui.json", Path(tripwire.__file__).read_text(encoding="utf-8"))

    def test_the_page_has_the_select_and_the_help_line(self):
        js = (ROOT / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        for want in ("Let big jobs grow", "grow_jobs"):
            self.assertIn(want, js)
        for gone in ("Up to the ceiling", "No ceiling"):
            self.assertNotIn(gone, js)
        help_text = (ROOT / "trigami" / "ui" / "help" / "settings.md").read_text(encoding="utf-8")
        self.assertIn("Let big jobs grow", help_text)


class ChatRunTests(GuiCase):
    def run_and_capture(self):
        seen = []
        real = runner_mod.make_agent

        def spy(*a, **kw):
            agent = real(*a, **kw)
            seen.append(agent)
            return agent
        with mock.patch.object(runner_mod, "make_agent", spy):
            self.stub.queue(OPENAI_PATH, oa_text("Hello."))
            self.run_task("say hello")
            self.finish_run()
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_a_chat_run_gets_the_saved_mode(self):
        self.assertEqual(self.run_and_capture().grow_mode, "on")
        self.c.request("PUT", "/api/advanced", {"grow_jobs": "off"})
        self.assertEqual(self.run_and_capture().grow_mode, "off")
        self.c.request("PUT", "/api/advanced", {"grow_jobs": "on"})
        self.assertEqual(self.run_and_capture().grow_mode, "on")


class RunnerUnitTests(unittest.TestCase):
    def runner(self, mode="on"):
        r = runner_mod.Runner.__new__(runner_mod.Runner)
        r._job_grow = None
        r.app = SimpleNamespace(config=SimpleNamespace(grow_mode=lambda: mode))
        return r

    def test_a_chat_run_takes_the_setting_and_a_job_run_takes_the_loop_values(self):
        r = self.runner("on")
        chat = SimpleNamespace(grow_mode="off", raise_ceiling=None)
        r._apply_growth(chat, False)
        self.assertEqual((chat.grow_mode, chat.raise_ceiling, chat.unmetered), ("on", None, False))  # no model entry: metered
        lan = SimpleNamespace(base_url="http://basalt-box:8080/v1", pair="", hosted=False, protocol="openai", api_key_env="")
        r._apply_growth(chat, False, lan)
        self.assertTrue(chat.unmetered)
        job = SimpleNamespace(grow_mode="on", raise_ceiling=None)
        r._job_grow = {"mode": "off", "ceiling": 120, "unmetered": True}
        r._apply_growth(job, True)
        self.assertEqual((job.grow_mode, job.raise_ceiling, job.unmetered), ("off", 120, True))
        bare = SimpleNamespace(grow_mode="on", raise_ceiling=None)
        r._job_grow = None  # a job run with nothing set keeps the agent's defaults (no growth: raise_ceiling is None)
        r._apply_growth(bare, True)
        self.assertEqual((bare.grow_mode, bare.raise_ceiling), ("on", None))

    def test_an_unreadable_setting_is_the_default(self):
        r = runner_mod.Runner.__new__(runner_mod.Runner)
        r.app = SimpleNamespace(config=None)
        self.assertEqual(r._grow_setting(), growth.DEFAULT_MODE)


class JobRunTests(JobCase):
    def setUp(self):
        super().setUp()
        from trigami.config import Settings, project_policy_path, save_settings
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))

    def run_job(self):
        Approver(self, self.reader)
        self.stub.queue(OPENAI_PATH, oa_text(PLAN2), *one_milestone_run("a.py"), oa_text('{"unchanged": true}'),
                        *one_milestone_run("b.py"))
        self.c.post("/api/run", {"task": "/job build two small files"})
        return self.wait_job_end()

    def test_job_runs_get_the_mode_and_a_ceiling_and_the_value_is_cleared_after(self):
        self.c.request("PUT", "/api/advanced", {"grow_jobs": "on"})
        seen = []
        real = runner_mod.make_agent

        def spy(*a, **kw):
            agent = real(*a, **kw)
            seen.append(agent)
            return agent
        with mock.patch.object(runner_mod, "make_agent", spy):
            final = self.run_job()
        self.assertEqual(final["state"], "done", final)
        job_agents = [a for a in seen if getattr(a, "is_job", False)]
        self.assertTrue(job_agents)
        for a in job_agents:
            self.assertEqual(a.grow_mode, "on")
            self.assertIsInstance(a.raise_ceiling, int)
            self.assertGreater(a.raise_ceiling, 0)
        self.assertIsNone(self.inst.app.runner._job_grow)

    def test_the_loop_gets_the_mode_and_a_first_growth_notice_hook(self):
        loop_seen = []
        real = runner_mod.Runner._job_run_once

        def spy(self_, loop, *a, **kw):
            loop_seen.append((loop.grow_mode, loop.on_grow))
            return real(self_, loop, *a, **kw)
        self.c.request("PUT", "/api/advanced", {"grow_jobs": "off"})
        with mock.patch.object(runner_mod.Runner, "_job_run_once", spy):
            self.run_job()
        self.assertTrue(loop_seen)
        self.assertEqual({m for m, _ in loop_seen}, {"off"})
        self.assertTrue(all(callable(h) for _, h in loop_seen))


class NoticeTests(t44.NotifierCase):
    SENTENCE = "The job's limit was raised from 800 to 1000 steps and from 8 hours to 9 hours because 1 milestone is done."

    def test_one_notice_with_only_the_project_name_and_the_sentence(self):
        self.assertTrue(self.n.job_grew("My Project", self.SENTENCE))
        self.assertEqual(len(self.transport.calls), 1)
        plain = json.loads(t44.decrypt(self.transport.calls[0][2], self.priv, self.auth))
        self.assertEqual(plain["t"], f"My Project: {self.SENTENCE}")
        self.assertEqual(set(plain), {"t", "u"})

    def test_control_characters_and_long_text_are_cleaned_and_empty_text_sends_nothing(self):
        self.n.job_grew("P\nQ", "line one\r\nline two\x00 " + "x" * 400)
        plain = json.loads(t44.decrypt(self.transport.calls[0][2], self.priv, self.auth))
        self.assertNotIn("\n", plain["t"])
        self.assertNotIn("\x00", plain["t"])
        self.assertLessEqual(len(plain["t"]), 250)
        self.assertFalse(self.n.job_grew("P", "  "))
        self.assertEqual(len(self.transport.calls), 1)

    def test_the_in_app_event_is_published_and_the_switch_turns_it_off(self):
        events = []
        real = self.app.bus.publish
        self.app.bus.publish = lambda kind, data: (events.append((kind, data)), real(kind, data))[1]
        self.addCleanup(setattr, self.app.bus, "publish", real)
        self.n.job_grew("P", self.SENTENCE)
        self.assertEqual([d["kind"] for k, d in events if k == "notice"], ["job_grew"])
        self.n.update_settings({"kinds": {"job_grew": False}})
        self.assertFalse(self.n.job_grew("P", self.SENTENCE))
        self.assertEqual(len(self.transport.calls), 1)  # nothing more went out
        self.assertEqual(self.n.view()["kinds"]["job_grew"], False)
        self.n.update_settings({"kinds": {"job_grew": True}})
        self.assertTrue(self.n.job_grew("P", self.SENTENCE))

    def test_the_switch_is_on_by_default_and_the_other_kinds_are_untouched(self):
        self.assertEqual(self.n.settings()["kinds"], {"approval_waiting": True, "job_grew": True})
        self.assertEqual(self.n.view()["kinds"]["job_grew"], True)

    def test_the_runner_hook_sends_one_notice(self):
        r = runner_mod.Runner.__new__(runner_mod.Runner)
        r.app = self.app
        r._job_grew(self.SENTENCE)
        self.assertEqual(len(self.transport.calls), 1)


if __name__ == "__main__":
    unittest.main()
