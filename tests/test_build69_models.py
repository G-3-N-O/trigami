"""Build 69 (package A2, item 84, item 83 parts): setting up or using a fallback never changes the main model.

No real model, no real program: the sign-in programs are faked, the key store is in memory, every home is a temp folder."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.fallback import (DayCounter, FallbackConfig, FallbackEscalator, FallbackProvider, failure_info)
from trigami.ladder import EscalationRequest
from trigami.providers import keystore
from trigami.providers.base import AssistantTurn, ProviderError
from trigami.providers.cli import ProgramError
from trigami.registry import load_registry
from trigami.ui import mainmodel
from trigami.ui.launch import start_instance

from . import MemoryKeyStore
from .ui_harness import OPENAI_PATH, Client, GuiCase
from ._pro import needs_pro

SECRET = "sk-test-0123456789abcdef"
CLAUDE_FIRST = (
    '[models.claude-code]\nprotocol = "claude-cli"\nmodel = "default"\ncontext_window = 200000\nterms_ok = true\n'
    '[models.stub]\nbase_url = "{url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\n'
    '[models.other]\nbase_url = "{url}/v1"\ntool_mode = "native"\nmodel = "other-model"\n')


class Fake:
    supports_stream = False

    def __init__(self, script=None, error=None):
        self.script, self.error, self.sampling = list(script or ["ok"] * 6), error, {}

    def chat(self, messages, tools, **kw):
        if self.error is not None:
            raise self.error
        return AssistantTurn(text=self.script.pop(0))

    def close(self):
        pass


class MainModelCase(GuiCase):
    """A GUI instance whose list starts with claude-code (a CLI entry), then two ordinary models."""

    def setUp(self):
        super().setUp()
        self.store = MemoryKeyStore()
        keystore.use_store(self.store)
        self.addCleanup(keystore.use_store, MemoryKeyStore())
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            os.environ.pop(k, None)

    def write_models(self, text):
        self.models.write_text(text.replace("{url}", self.stub.url), encoding="utf-8")

    def restart(self, **kw):
        self.inst.stop()
        self.inst = self.start(**kw)
        self.c = Client(self.inst)
        return self.inst

    def saved_model(self):
        p = self.home / "gui.json"
        return json.loads(p.read_text(encoding="utf-8")).get("model") if p.exists() else None


class StartUpTests(MainModelCase):
    def test_missing_saved_main_never_picks_claude_code_first_in_the_list(self):
        self.write_models(CLAUDE_FIRST)
        (self.home / "gui.json").write_text(json.dumps({"model": "gone-model"}), encoding="utf-8")
        self.restart(model=None)
        st = self.state()
        self.assertEqual(st["model"], "stub")  # the first entry that is not a sign-in or backup entry
        self.assertEqual(st["next_model"]["name"], "stub")
        self.assertNotIn("claude-code", [m["name"] for m in st["models"]])
        self.assertEqual([m["name"] for m in st["fallback_models"]], ["claude-code"])

    def test_no_saved_main_at_all_is_the_same(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model=None)
        self.assertEqual(self.state()["model"], "stub")

    def test_only_backups_in_the_list_means_no_main_and_a_plain_message(self):
        self.write_models('[models.claude-code]\nprotocol = "claude-cli"\nmodel = "default"\nterms_ok = true\n')
        self.restart(model=None)
        st = self.state()
        self.assertIsNone(st["model"])
        self.assertIn("backups", st["main_problem"])
        self.assertEqual(st["next_model"]["name"], "")
        self.assertEqual(st["models"], [])  # the picker offers no backup as a main model
        self.assertEqual([m["name"] for m in st["fallback_models"]], ["claude-code"])

    def test_a_saved_main_that_exists_is_kept_even_when_it_comes_after_claude_code(self):
        self.write_models(CLAUDE_FIRST)
        (self.home / "gui.json").write_text(json.dumps({"model": "other"}), encoding="utf-8")
        self.restart(model=None)
        self.assertEqual(self.state()["model"], "other")

    def test_a_request_on_the_command_line_wins(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="other")
        self.assertEqual(self.state()["model"], "other")


class SetupNeverChangesMainTests(MainModelCase):
    def main(self):
        return self.state()["model"]

    def test_api_key_setup_adds_a_backup_and_leaves_the_main_model_alone(self):
        self.c.put("/api/fallback/keys/ANTHROPIC_API_KEY", {"key": SECRET})
        s, _h, body = self.c.post("/api/fallback/setup/claude-api", {})
        self.assertEqual(s, 200, body)
        st = self.state()
        self.assertEqual(st["model"], "stub")
        self.assertEqual(self.saved_model(), None)  # nothing was saved as the main model either
        entry = next(m for m in st["fallback_models"] if m["name"] == "claude-api")
        self.assertTrue(entry["fallback_only"])
        self.assertNotIn("claude-api", [m["name"] for m in st["models"]])
        # models.toml carries no marker (1.12.3 would refuse an unknown key) and still loads
        self.assertNotIn("fallback_only", self.models.read_text(encoding="utf-8"))
        self.assertIn("claude-api", load_registry(self.models))
        self.assertEqual(json.loads((self.home / "gui.json").read_text(encoding="utf-8"))["fallback_only"], ["claude-api"])
        self.assertFalse((self.home / "fallback_only.json").exists())

    def test_setup_with_no_main_model_does_not_make_the_new_entry_main(self):
        self.inst.app.model = None  # the list had no main model (a different models file, a deleted entry)
        self.c.put("/api/fallback/keys/OPENAI_API_KEY", {"key": SECRET})
        s, _h, body = self.c.post("/api/fallback/setup/openai-api", {})
        self.assertEqual(s, 200, body)
        self.assertIsNone(self.inst.app.model)
        self.assertEqual(self.saved_model(), None)

    def test_adding_a_preset_with_no_main_model_does_not_make_it_main(self):
        self.inst.app.model = None
        self.c.put("/api/fallback/keys/ANTHROPIC_API_KEY", {"key": SECRET})
        s, _h, body = self.c.post("/api/fallback/presets/claude-api", {})
        self.assertEqual(s, 200, body)
        self.assertIsNone(self.inst.app.model)
        self.assertIn("claude-api", mainmodel.marked(self.inst.app.config))

    def test_program_setup_marks_it_and_keeps_the_main_model(self):
        s, _h, body = self.c.post("/api/fallback/setup/claude-cli", {"accept": True})
        self.assertEqual(s, 200, body)
        st = self.state()
        self.assertEqual(st["model"], "stub")
        self.assertEqual(st["next_model"]["name"], "stub")
        self.assertEqual([m["name"] for m in st["fallback_models"]], ["claude-code"])
        self.assertEqual(self.c.get("/api/fallback")[2]["config"]["model"], "claude-code")

    def test_an_existing_entry_the_user_made_is_not_marked(self):
        self.write_models(CLAUDE_FIRST + '[models.claude-api]\nbase_url = "https://api.anthropic.com"\nprotocol = "anthropic"\n'
                          'api_key_env = "ANTHROPIC_API_KEY"\nhosted = true\nprobe = false\nmodel = "x"\n')
        self.restart(model=None)
        self.c.put("/api/fallback/keys/ANTHROPIC_API_KEY", {"key": SECRET})
        self.assertEqual(self.c.post("/api/fallback/setup/claude-api", {})[0], 200)
        self.assertEqual(mainmodel.marked(self.inst.app.config), set())
        self.assertEqual(self.state()["model"], "stub")

    def test_a_run_that_hands_off_to_a_missing_claude_never_changes_the_main_model(self):
        # the owner's case: main is the local model, the fallback is claude-code, the program is not installed, the main model goes down
        from trigami.fallback import save_config
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        save_config(self.home, FallbackConfig(model="claude-code", mode="auto", on_down=True))
        self.stub.queue(OPENAI_PATH, (500, {"error": "the engine is down"}), (500, {"error": "the engine is down"}),
                        (500, {"error": "the engine is down"}))
        before = (self.state()["model"], self.saved_model())
        with mock.patch("trigami.providers.cli.find_program", return_value=None):
            self.run_task("do it")
            last = self.finish_run()
        self.assertIn("program was not found", json.dumps(last))  # the fallback really was tried, and failed
        st = self.state()
        self.assertEqual((st["model"], self.saved_model()), before)
        self.assertEqual((st["next_model"]["name"], st["next_model"]["source"]), ("stub", "main"))
        self.assertEqual([m["name"] for m in st["fallback_models"]], ["claude-code"])


class RepairTests(MainModelCase):
    def test_a_saved_sign_in_main_from_the_old_version_is_put_back_once_and_kept_beside(self):
        self.write_models(CLAUDE_FIRST)
        (self.home / "gui.json").write_text(json.dumps({"model": "claude-code", "ui": {}}), encoding="utf-8")
        self.restart(model=None)
        st = self.state()
        self.assertEqual(st["model"], "stub")
        self.assertIn("claude-code", st["main_notice"])
        self.assertIn(st["main_notice"], st["integrity"])
        saved = json.loads((self.home / "gui.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["model"], saved["model_before_69"], saved["main_checked_69"]), ("stub", "claude-code", True))
        self.assertEqual(saved["ui"], {})  # nothing else was touched
        # a later, explicit and confirmed choice is never undone
        self.assertTrue(self.c.post("/api/model", {"name": "claude-code", "confirm": True})[2]["ok"])
        self.restart(model=None)
        self.assertEqual(self.state()["model"], "claude-code")
        self.assertEqual(self.state()["main_notice"], "")

    def test_the_model_set_as_the_fallback_is_put_back_too(self):
        from trigami.fallback import save_config
        self.write_models(CLAUDE_FIRST + '[models.claude-api]\nbase_url = "https://api.anthropic.com"\nprotocol = "anthropic"\n'
                          'api_key_env = "ANTHROPIC_API_KEY"\nhosted = true\nprobe = false\nmodel = "x"\n')
        save_config(self.home, FallbackConfig(model="claude-api", mode="ask"))
        (self.home / "gui.json").write_text(json.dumps({"model": "claude-api"}), encoding="utf-8")
        self.restart(model=None)
        self.assertEqual(self.state()["model"], "stub")

    def test_an_ordinary_saved_main_and_a_command_line_request_are_left_alone(self):
        self.write_models(CLAUDE_FIRST)
        (self.home / "gui.json").write_text(json.dumps({"model": "other"}), encoding="utf-8")
        self.restart(model=None)
        saved = json.loads((self.home / "gui.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["model"], "other")
        self.assertNotIn("model_before_69", saved)
        (self.home / "gui.json").write_text(json.dumps({"model": "claude-code"}), encoding="utf-8")
        self.restart(model="claude-code")  # asked for on the command line: explicit
        self.assertEqual(self.state()["model"], "claude-code")


class DeleteTests(MainModelCase):
    def test_deleting_the_main_model_never_picks_the_first_entry_when_that_is_a_backup(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        self.assertEqual(self.c.delete("/api/models/stub")[0], 200)
        self.assertEqual(self.state()["model"], "other")  # not claude-code, which comes first in the list
        self.assertEqual(self.saved_model(), "other")
        self.assertEqual(self.c.delete("/api/models/other")[0], 200)
        st = self.state()
        self.assertIsNone(st["model"])  # only the backup is left
        self.assertTrue(st["main_problem"])
        self.assertIsNone(self.saved_model())

    def test_deleting_a_backup_removes_its_mark(self):
        self.c.put("/api/fallback/keys/ANTHROPIC_API_KEY", {"key": SECRET})
        self.c.post("/api/fallback/setup/claude-api", {})
        self.assertIn("claude-api", mainmodel.marked(self.inst.app.config))
        self.assertEqual(self.c.delete("/api/models/claude-api")[0], 200)
        self.assertEqual(mainmodel.marked(self.inst.app.config), set())


class ConfirmTests(MainModelCase):
    def test_a_sign_in_model_becomes_main_only_with_an_explicit_confirm(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        s, _h, body = self.c.post("/api/model", {"name": "claude-code"})
        self.assertEqual(s, 200)
        self.assertTrue(body["needs_confirm"])
        self.assertEqual(body["message"], "Make claude-code your main model? It is slow (started fresh for each step) and tasks "
                                          "will use your Claude subscription.")
        self.assertIn("cli", body["reasons"])
        self.assertEqual(self.state()["model"], "stub")
        self.assertEqual(self.saved_model(), None)
        for loose in ("true", 1, "yes", None):  # only a real boolean counts
            self.assertTrue(self.c.post("/api/model", {"name": "claude-code", "confirm": loose})[2].get("needs_confirm"))
        s, _h, body = self.c.post("/api/model", {"name": "claude-code", "confirm": True})
        self.assertEqual((s, body["ok"]), (200, True))
        st = self.state()
        self.assertEqual((st["model"], self.saved_model()), ("claude-code", "claude-code"))
        self.assertIn("claude-code", [m["name"] for m in st["models"]])  # the one in use stays in the picker

    def test_a_failed_test_adds_its_sentence_and_covers_ordinary_models_too(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        mainmodel.record_test(self.inst.app, "claude-code", False)
        body = self.c.post("/api/model", {"name": "claude-code"})[2]
        self.assertTrue(body["message"].endswith("It did not pass its test."))
        mainmodel.record_test(self.inst.app, "other", False)
        body = self.c.post("/api/model", {"name": "other"})[2]
        self.assertEqual(body["message"], "Make other your main model? It did not pass its test.")
        self.assertEqual(self.state()["model"], "stub")
        mainmodel.record_test(self.inst.app, "other", True)  # a passing test clears it
        self.assertEqual(self.c.post("/api/model", {"name": "other"})[2], {"ok": True, "model": "other"})

    def test_an_ordinary_model_needs_no_confirm(self):
        self.assertEqual(self.c.post("/api/model", {"name": "other"})[2], {"ok": True, "model": "other"})
        self.assertEqual(self.saved_model(), "other")

    def test_the_test_button_records_pass_and_fail(self):
        with mock.patch("trigami.ui.api.make_provider", return_value=Fake(error=ProviderError("down"))):
            body = self.c.post("/api/models/other/test", {"confirmed": True})[2]
        self.assertFalse(body["ok"])
        self.assertNotIn("action", body)  # an ordinary failure has no button
        self.assertIn("did not pass its test", self.c.post("/api/model", {"name": "other"})[2]["message"])
        with mock.patch("trigami.ui.api.make_provider", return_value=Fake()):
            self.assertTrue(self.c.post("/api/models/other/test", {"confirmed": True})[2]["ok"])
        self.assertEqual(self.c.post("/api/model", {"name": "other"})[2], {"ok": True, "model": "other"})

    @needs_pro
    def test_a_remote_device_cannot_move_tasks_onto_a_sign_in_model(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        self.inst.app.bind_host = "0.0.0.0"
        s, _h, err = self.c.post("/api/model", {"name": "claude-code", "confirm": True})
        self.assertEqual(s, 403, err)
        self.inst.app.bind_host = "127.0.0.1"
        self.assertEqual(self.state()["model"], "stub")
        # the plain question needs no local screen and changes nothing
        self.inst.app.bind_host = "0.0.0.0"
        self.assertTrue(self.c.post("/api/model", {"name": "claude-code"})[2]["needs_confirm"])


class PickerAndPageTests(MainModelCase):
    def test_picker_state_and_models_page(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        s, _h, st = self.c.get("/api/models/state")
        self.assertEqual(s, 200)
        names = [m["name"] for m in st["models"]]
        self.assertNotIn("claude-code", names)
        s, _h, page = self.c.get("/api/models")
        by = {e["name"]: e for e in page["entries"]}
        self.assertEqual(by["claude-code"]["group"], "fallback")
        self.assertTrue(by["claude-code"]["fallback_only"])
        self.assertTrue(by["claude-code"]["needs_confirm"])
        self.assertIn("Make claude-code your main model?", by["claude-code"]["confirm_message"])
        self.assertEqual(by["stub"]["group"], "main")
        self.assertTrue(by["stub"]["is_main"])
        self.assertEqual([g["id"] for g in page["groups"]], ["main", "fallback"])
        self.assertEqual(page["main"], "stub")

    def test_next_model_follows_a_project_pin(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        app = self.inst.app
        pid = app.projects.active()["id"]
        app.projects.update(pid, model="other")
        nxt = self.state()["next_model"]
        self.assertEqual((nxt["name"], nxt["source"]), ("other", "project"))
        self.assertEqual(self.state()["model"], "stub")  # the main model is still stub

    def test_another_copy_saving_a_main_model_is_followed(self):
        self.assertEqual(self.state()["model"], "stub")
        (self.home / "gui.json").write_text(json.dumps({"model": "other"}), encoding="utf-8")  # what a second copy's Use writes
        self.assertEqual(self.state()["model"], "other")
        # a start-up override stays until someone saves something new
        self.restart(model="stub")
        (self.home / "gui.json").write_text(json.dumps({"model": "other", "ui": {}}), encoding="utf-8")
        self.assertEqual(self.state()["model"], "stub")


class NotFoundActionTests(MainModelCase):
    def test_the_test_button_answers_with_a_set_up_action_and_the_current_path(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        with mock.patch("trigami.providers.cli.find_program", return_value=None):
            s, _h, body = self.c.post("/api/models/claude-code/test", {"confirmed": True})
        self.assertEqual(s, 200, body)
        self.assertFalse(body["ok"])
        self.assertEqual(body["action"], "setup_claude")
        self.assertEqual(body["action_label"], "Set up Claude")
        self.assertEqual(body["reason"], "not_installed")
        self.assertEqual(body["section"], "models.fallback")
        self.assertIn("program was not found", body["detail"])
        self.assertNotIn("Settings, Models", body["detail"])
        self.assertIn("open the Models page", body["detail"])
        # and the failed test is remembered: making it main now says so
        self.assertIn("It did not pass its test.", self.c.post("/api/model", {"name": "claude-code"})[2]["message"])

    def test_the_check_answer_carries_the_action_too(self):
        with mock.patch("trigami.providers.cli.find_program", return_value=None):
            body = self.c.post("/api/fallback/check/claude-cli", {})[2]
        self.assertEqual((body["installed"], body["action"]), (False, "setup_claude"))


class FailureReasonTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

    def test_each_kind_has_a_plain_reason(self):
        k = lambda e: failure_info(e)["kind"]  # noqa: E731
        self.assertEqual(k(ProgramError("x", kind="not_installed", action="setup_claude")), "not_installed")
        self.assertEqual(k(ProviderError("the claude program was not found. Steps: 1. a")), "not_installed")
        self.assertEqual(k(ProgramError("login needed", kind="not_signed_in")), "not_signed_in")
        self.assertEqual(k(ProviderError("HTTP 401 from the server")), "not_signed_in")
        self.assertEqual(k(ProviderError("claude took longer than 300 seconds")), "timed_out")
        self.assertEqual(k(ProgramError("off", kind="refused")), "refused")
        self.assertEqual(k(ProviderError("connection refused")), "other")  # a network refusal is just an error
        info = failure_info(ProviderError("server said:   boom\n\tnow. Steps: 1. open Models"))
        self.assertEqual(info["kind"], "other")
        self.assertEqual(info["reason"], "error: server said: boom now")  # short, one line, no setup steps
        self.assertEqual(failure_info(ProgramError("x", kind="not_installed", action="setup_claude"))["action"], "setup_claude")
        self.assertTrue(failure_info(ProviderError(""))["reason"].startswith("error:"))

    def test_the_provider_and_the_escalator_expose_the_reason_for_the_ladder(self):
        events = []
        fb = Fake(error=ProgramError("the claude program was not found. Steps: 1. a", kind="not_installed", action="setup_claude"))
        w = FallbackProvider(Fake(), "stub", lambda: fb, "claude-code", FallbackConfig(model="claude-code", mode="auto"),
                             DayCounter(self.home))
        w.on_event = lambda kind, data: events.append((kind, data))
        w.chat([{"role": "user", "content": "do the task"}], None)
        esc = FallbackEscalator(w)
        self.assertIsNone(esc.escalate(EscalationRequest("goal", "step", "stuck", 3)))
        from trigami.ladder import plain_fallback_reason
        self.assertEqual(esc.last_failure["kind"], "not_installed")
        self.assertEqual(plain_fallback_reason(esc.last_outcome), "it is not installed on this computer")
        self.assertTrue(esc.last_detail.startswith("not installed"))
        warn = [d for k, d in events if k == "warning" and d.get("kind")]
        self.assertTrue(warn)
        self.assertEqual((warn[-1]["kind"], warn[-1]["action"]), ("not_installed", "setup_claude"))
        self.assertIn("not installed", warn[-1]["reason"])

    def test_a_good_answer_clears_the_reason(self):
        calls = [ProgramError("took longer than 5 seconds", kind="timed_out"), None]

        class Flaky(Fake):
            def chat(self, messages, tools, **kw):
                err = calls.pop(0)
                if err:
                    raise err
                return AssistantTurn(text="Try approach B.")

        w = FallbackProvider(Fake(), "stub", lambda: Flaky(), "claude-code", FallbackConfig(model="claude-code", mode="auto"),
                             DayCounter(self.home))
        w.chat([{"role": "user", "content": "go"}], None)
        esc = FallbackEscalator(w)
        esc.escalate(EscalationRequest("goal", "step", "stuck", 3))
        self.assertEqual(esc.last_detail[:9], "timed out")
        from trigami.ladder import plain_fallback_reason
        self.assertEqual(plain_fallback_reason(esc.last_outcome), "it took too long and was stopped")
        esc.new_run()  # a failed attempt blocks the rest of that run
        self.assertIsNotNone(esc.escalate(EscalationRequest("goal", "step", "stuck", 3)))
        self.assertEqual(esc.last_detail, "")

    def test_the_forced_hand_off_error_keeps_the_action(self):
        main = Fake(error=ProviderError("server down"))
        fb = Fake(error=ProgramError("the claude program was not found. Steps: 1. a", kind="not_installed", action="setup_claude"))
        w = FallbackProvider(main, "stub", lambda: fb, "claude-code", FallbackConfig(model="claude-code", on_down=True, mode="auto"),
                             DayCounter(self.home))
        with self.assertRaises(ProviderError) as cm:
            w.chat([{"role": "user", "content": "go"}], None)
        self.assertEqual(getattr(cm.exception, "action", ""), "setup_claude")
        self.assertIn("also failed", str(cm.exception))


class SkillsRouteTests(GuiCase):
    def test_the_skills_run_route_is_loaded_and_token_gated(self):
        from trigami.ui import api
        self.assertIn("/api/skills/runs/([^/]+)", api.ROUTE_PATHS_FOR_TESTS)
        bare = Client(self.inst, cookie=False, header=False)
        s, _h, _b = bare.get("/api/skills/runs/abc123")
        self.assertIn(s, (401, 403))
        s, _h, body = self.c.get("/api/skills/runs/abc123")
        self.assertEqual(s, 200, body)
        self.assertEqual(body["skills"], [])
        self.assertEqual(self.c.get("/api/skills/runs/bad%20id")[0], 400)


if __name__ == "__main__":
    unittest.main()


class CostlyModelGateTests(MainModelCase):
    """Review fixes: a sign-in or backup model is used only when chosen and confirmed on this computer's own screen."""

    def remote(self):
        self.inst.app.bind_host = "0.0.0.0"
        self.addCleanup(setattr, self.inst.app, "bind_host", "127.0.0.1")

    @needs_pro
    def test_a_phone_cannot_pin_claude_code(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "project", "model": "claude-code"})[0], 400)  # no confirm
        self.remote()
        s, _h, err = self.c.put("/api/models/pin", {"scope": "project", "model": "claude-code", "confirm": True})
        self.assertEqual(s, 403, err)
        self.assertEqual(self.state()["next_model"]["name"], "stub")
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "chat", "model": ""})[0], 200)  # unpinning is always free
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "chat", "model": "other"})[0], 200)  # an ordinary model is fine

    def test_this_screen_can_pin_it_after_a_confirm_and_a_stored_pin_nobody_confirmed_is_ignored(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        app = self.inst.app
        pid = app.projects.active()["id"]
        app.projects.update(pid, model="claude-code")  # an older phone pin written straight into the file
        self.assertEqual(self.state()["next_model"]["name"], "stub")
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "project", "model": "claude-code", "confirm": True})[0], 200)
        self.assertEqual(self.state()["next_model"]["name"], "claude-code")

    def test_a_run_or_job_or_queue_with_claude_code_is_refused(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        for path, body in (("/api/run", {"task": "hello", "model": "claude-code"}),
                           ("/api/run", {"task": "hello", "model": "claude-code", "queue": True}),
                           ("/api/job/start", {"goal": "build it", "model": "claude-code"})):
            s, _h, err = self.c.post(path, body)
            self.assertEqual(s, 400, (path, err))
            self.assertIn("sign-in or backup", json.dumps(err))
        self.remote()
        s, _h, err = self.c.post("/api/run", {"task": "hello", "model": "claude-code", "confirm": True})
        self.assertEqual(s, 403, err)

    def test_main_confirmed_is_written_only_by_a_confirmed_choice_here_and_decides_the_next_start(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        gui = lambda: json.loads((self.home / "gui.json").read_text(encoding="utf-8"))  # noqa: E731
        self.remote()
        self.assertEqual(self.c.post("/api/model", {"name": "claude-code", "confirm": True})[0], 403)
        self.assertFalse((self.home / "gui.json").exists() and "main_confirmed" in gui())
        self.inst.app.bind_host = "127.0.0.1"
        self.assertEqual(self.c.post("/api/model", {"name": "claude-code", "confirm": True})[0], 200)
        self.assertEqual(gui()["main_confirmed"], ["claude-code"])
        self.restart(model=None)
        self.assertEqual(self.state()["model"], "claude-code")  # confirmed here: kept
        # a saved fallback-only main nobody confirmed (a hand-edited or old file)
        data = gui()
        data["main_confirmed"] = []
        (self.home / "gui.json").write_text(json.dumps(data), encoding="utf-8")
        self.restart(model=None)
        st = self.state()
        self.assertEqual(st["model"], "stub")
        self.assertIn("never confirmed", st["main_notice"])

    def test_the_model_set_as_the_fallback_counts_as_fallback_only_even_when_ordinary(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        from trigami.fallback import FallbackConfig, save_config
        save_config(self.home, FallbackConfig(model="other", mode="ask"))
        app = self.inst.app
        reg, _e, _p = app.registry()
        self.assertIn("other", mainmodel.fallback_names(app.config, reg))
        self.assertTrue(self.c.post("/api/model", {"name": "other"})[2]["needs_confirm"])


class McpExcludesBackupsTests(unittest.TestCase):
    def test_list_default_and_named_models_skip_sign_in_entries_unless_confirmed(self):
        from trigami.mcpserver.engine import WorkerEngine, WorkerError
        from trigami.ui.store import GuiConfig
        from trigami.mcpserver import settings as wsettings
        from .test_worker_mcp import Env
        env = Env(self, extra_models='\n[models.claude-code]\nprotocol = "claude-cli"\nmodel = "default"\nterms_ok = true\n')
        wsettings.update(env.home, {"allow_cloud_models": True})
        (env.home / "gui.json").write_text(json.dumps({"model": "claude-code"}), encoding="utf-8")
        eng = WorkerEngine(env.home, caller="claude-code", client="t", models_arg=str(env.models))
        listing = eng.list_models()
        self.assertEqual([m["name"] for m in listing["models"]], ["local"])
        self.assertEqual(listing["default"], "local")  # the saved main is a sign-in entry nobody confirmed
        with self.assertRaises(WorkerError) as cm:
            eng.start("x", model="claude-code")
        self.assertEqual(cm.exception.code, "unknown_model")
        mainmodel.mark_confirmed(GuiConfig(env.home), "claude-code")
        self.assertEqual(eng.list_models()["default"], "claude-code")


class FailureTextIsScrubbedTests(unittest.TestCase):
    def test_keys_and_paths_do_not_reach_the_reason_or_the_ladder_notes(self):
        key = "sk-ant-abcdefghijklmnop1234567890"
        info = failure_info(ProviderError(f"server error using {key} in {Path.home() / 'proj' / 'a.txt'}"))
        self.assertNotIn(key, info["reason"])
        self.assertNotIn(str(Path.home()), info["reason"])
        from trigami.ladder import plain_fallback_reason
        self.assertEqual(plain_fallback_reason(info["reason"]), "it gave an error")


class TerminalSwitchModelTests(unittest.TestCase):
    """The terminal app shows the server's confirm question instead of claiming the model changed."""

    class Tui:
        def __init__(self, answers):
            self.answers, self.calls, self.notes, self.screens = list(answers), [], [], []
            self.backend = self
            self.refreshed = 0
            self.yes = True
            self.running, self.workers = False, []

        def run_worker(self, work, **kw):  # build 121: the switched model starts to load on a worker thread
            self.workers.append((work, kw))

        def api(self, method, path, body):
            self.calls.append(body)
            return self.answers.pop(0)

        def note(self, text, kind="note"):
            self.notes.append(text)

        def push_screen(self, screen, callback):
            self.screens.append(screen)
            callback(self.yes)

        def refresh_status(self):
            self.refreshed += 1

    def test_needs_confirm_asks_then_sends_the_confirm_on_yes(self):
        from trigami.tui.app import switch_model
        tui = self.Tui([{"needs_confirm": True, "message": "Make claude-code your main model? It is slow."}, {"ok": True}])
        switch_model(tui, "claude-code")
        self.assertEqual(tui.calls, [{"name": "claude-code"}, {"name": "claude-code", "confirm": True}])
        self.assertIn("It is slow", tui.screens[0].body_text)
        self.assertEqual(tui.refreshed, 1)

    def test_a_declined_confirm_is_not_reported_as_a_switch(self):
        from trigami.tui.app import switch_model
        tui = self.Tui([{"needs_confirm": True, "message": "Make x your main model?"}])
        tui.yes = False
        switch_model(tui, "x")
        self.assertEqual(len(tui.calls), 1)
        self.assertFalse(any(n.startswith("Model for the next task") for n in tui.notes))
