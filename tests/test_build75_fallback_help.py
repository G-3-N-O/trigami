"""Build 75, item 159: the fallback model gets the text of the file it is asked about, and an answer that is no help does not count as help."""

from __future__ import annotations

import os
import subprocess
import tempfile
import types
import unittest
from pathlib import Path

from trigami import handfile, helplog
from trigami.fallback import (DayCounter, FILE_HANDOVER_CHARS, FallbackConfig, FallbackProvider, PrivateMode, RUN_MAX_HINTS, RUN_MAX_STEPS,
                              no_help_answer)
from trigami.providers.base import AssistantTurn

KEY = "sk-ant-abcdefgh12345678abcd"


class Fake:
    supports_stream = False

    def __init__(self, *replies):
        self.replies = list(replies) or ["ok"]
        self.calls, self.sent = 0, []

    def chat(self, messages, tools, **kw):
        self.sent.append(messages)
        r = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        return AssistantTurn(text=r)

    def close(self):
        pass


def _link(link: Path, target: Path) -> bool:
    """A directory link (a junction on Windows, a symlink elsewhere); False when none could be made."""
    try:
        if os.name == "nt":
            r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            return r.returncode == 0 and link.exists()
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.home = base / "home"
        self.home.mkdir()
        self.root = base / "proj"
        (self.root / "pkg").mkdir(parents=True)
        self.outside = base / "outside"
        self.outside.mkdir()
        (self.root / "pkg" / "cli.py").write_text("def main():\n    return 1  # the failing line\n", encoding="utf-8")
        self.asked, self.recent = [], ["pkg/cli.py"]  # `recent`: the paths this run already read with read_file (status ok)
        from trigami.guard import HardDeny
        self.guard = types.SimpleNamespace(hard=HardDeny.build(self.home))

    def confirm(self, tool, args, reason):
        self.asked.append((tool, args, reason))
        return True

    def make(self, fb, mode="ask", private=None):
        cfg = FallbackConfig(model="claude", mode=mode, on_down=True)
        w = FallbackProvider(Fake("a question"), "local", lambda: fb, "claude", cfg, DayCounter(self.home), self.confirm, private=private)
        w.file_context = lambda: (self.root, list(self.recent), self.guard)
        return w

    def sent_text(self, fb):
        return "\n".join(str(m.get("content")) for m in fb.sent[0])


class FileText(Base):
    def test_in_project_file_text_goes_with_the_question(self):
        fb = Fake("use return 0")
        w = self.make(fb)
        out = w.ask_for_help({"question": "What is wrong in pkg/cli.py?"})
        self.assertIn("use return 0", out)
        sent = self.sent_text(fb)
        self.assertIn("the failing line", sent)
        self.assertEqual(w.last_files, ["pkg/cli.py"])
        card = self.asked[0][1]
        self.assertEqual(card["files"], ["pkg/cli.py"])
        self.assertIn("pkg/cli.py", self.asked[0][2])  # the card sentence says the file's text is included
        self.assertIn("text of", self.asked[0][2])
        self.assertIn("the failing line", card["sent"])  # and the card shows exactly the text that goes
        self.assertLessEqual(len(sent), FILE_HANDOVER_CHARS + 400)

    def test_path_of_the_last_read_is_used_when_the_question_names_none(self):
        fb = Fake("fine")
        w = self.make(fb)
        w.ask_for_help({"question": "Why does the import fail?"})
        self.assertIn("the failing line", self.sent_text(fb))

    def test_no_file_named_sends_no_file_text(self):
        fb = Fake("fine")
        w = self.make(fb)
        self.recent = []  # nothing was read this run
        w.ask_for_help({"question": "Which approach is better?"})
        self.assertEqual(w.last_files, [])
        self.assertNotIn("text of the file", self.sent_text(fb))
        self.assertNotIn("files", self.asked[0][1])

    def test_excluded_files_never_go(self):
        (self.root / ".env").write_text("TOKEN=abc\n", encoding="utf-8")
        (self.root / "server.pem").write_text("-----BEGIN PRIVATE KEY-----\nxyz\n", encoding="utf-8")
        (self.root / "id_rsa").write_text("keydata\n", encoding="utf-8")
        (self.root / "app.key").write_text("keydata\n", encoding="utf-8")
        (self.root / ".trigami").mkdir()
        (self.root / ".trigami" / "state.json").write_text('{"a": 1}', encoding="utf-8")
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.root / "config.toml").write_text("x = 1\n", encoding="utf-8")
        (self.outside / "secret.py").write_text("OUTSIDE_TEXT\n", encoding="utf-8")
        self.recent = [".env", "server.pem", "id_rsa", "app.key", ".trigami/state.json", ".git/config", "config.toml"]
        for rel in (".env", "server.pem", "id_rsa", "app.key", ".trigami/state.json", ".git/config", "config.toml",
                    str(self.outside / "secret.py"), "../outside/secret.py", "pkg/../../outside/secret.py", "nothing.py"):
            self.assertIsNone(handfile.project_file(self.root, rel, self.guard), rel)
        fb = Fake("fine")
        w = self.make(fb)
        w.ask_for_help({"question": "Look at .env and server.pem and .trigami/state.json and " + str(self.outside / "secret.py")})
        sent = self.sent_text(fb)
        for bad in ("TOKEN=abc", "BEGIN PRIVATE", "OUTSIDE_TEXT", '"a": 1'):
            self.assertNotIn(bad, sent)
        self.assertEqual(w.last_files, [])

    def test_a_link_pointing_outside_is_not_followed(self):
        (self.outside / "secret.py").write_text("OUTSIDE_TEXT\n", encoding="utf-8")
        if not _link(self.root / "linked", self.outside):
            self.skipTest("no directory link could be made here")
        self.assertIsNone(handfile.project_file(self.root, "linked/secret.py", self.guard))
        fb = Fake("fine")
        self.make(fb).ask_for_help({"question": "What does linked/secret.py do?"})
        self.assertNotIn("OUTSIDE_TEXT", self.sent_text(fb))

    def test_secrets_in_the_file_are_scrubbed(self):
        self.recent = ["pkg/cfg.py"]
        (self.root / "pkg" / "cfg.py").write_text(f'API = "{KEY}"\nprint("hello visible")\n', encoding="utf-8")
        fb = Fake("fine")
        self.make(fb).ask_for_help({"question": "Explain pkg/cfg.py"})
        sent = self.sent_text(fb)
        self.assertNotIn(KEY, sent)
        self.assertIn("hello visible", sent)

    def test_size_cap_and_cut_mark(self):
        self.recent = ["pkg/big.py"]
        (self.root / "pkg" / "big.py").write_text("\n".join(f"line_{i} = {i}" for i in range(5000)), encoding="utf-8")
        fb = Fake("fine")
        w = self.make(fb)
        w.ask_for_help({"question": "Explain pkg/big.py"})
        card_text = self.asked[0][1]["sent"]
        self.assertLessEqual(len(card_text), FILE_HANDOVER_CHARS)
        self.assertIn("[cut: ", card_text)
        self.assertIn("more lines]", card_text)
        self.assertIn("line_0 = 0", card_text)  # the head is kept
        self.assertLessEqual(len(self.sent_text(fb)), FILE_HANDOVER_CHARS + 400)

    def test_private_mode_sends_no_file_text(self):
        fb = Fake("fine")
        w = self.make(fb, private=PrivateMode())
        w.ask_for_help({"question": "What is wrong in pkg/cli.py?"})
        sent = self.sent_text(fb)
        self.assertNotIn("the failing line", sent)
        self.assertNotIn("text of the file", sent)
        self.assertEqual(w.last_files, [])
        self.assertNotIn("files", self.asked[0][1])
        self.assertEqual(w._file_text("pkg/cli.py", 5000, "stuck"), ("", []))

    def test_second_look_never_carries_file_text(self):
        fb = Fake("Meets the request")
        w = self.make(fb)
        w.second_look("Does pkg/cli.py meet the task?")
        self.assertNotIn("the failing line", self.sent_text(fb))

    def test_step_hand_over_carries_the_file_and_the_card_says_so(self):
        fb = Fake("do this")
        w = self.make(fb)
        turn = w._fallback([{"role": "user", "content": "go"}], None, {}, "the run stalled", None, "stalled")
        self.assertEqual(turn.text, "do this")
        self.assertIn("the failing line", self.sent_text(fb))
        self.assertIn("pkg/cli.py", self.asked[0][2])
        self.assertEqual(self.asked[0][1]["files"], ["pkg/cli.py"])


class OnlyWhatWasRead(Base):
    """Review H1/M1: only a file this run already read successfully may leave, in ask and auto mode, whatever the question names."""

    def go(self, mode="ask", question="What is wrong in pkg/cli.py?"):
        fb = Fake("fine")
        w = self.make(fb, mode=mode)
        w.ask_for_help({"question": question})
        return fb, w

    def test_a_file_named_but_never_read_is_not_sent(self):
        self.recent = []
        for mode in ("ask", "auto"):
            self.asked.clear()
            fb, w = self.go(mode)
            self.assertNotIn("the failing line", self.sent_text(fb), mode)
            self.assertEqual(w.last_files, [], mode)

    def test_a_read_file_is_sent_in_auto_mode_too(self):
        fb, w = self.go("auto")
        self.assertIn("the failing line", self.sent_text(fb))
        self.assertEqual(w.last_files, ["pkg/cli.py"])

    def test_only_the_read_files_are_used_when_the_question_names_more(self):
        (self.root / "pkg" / "other.py").write_text("OTHER_TEXT = 1\n", encoding="utf-8")
        fb, w = self.go("ask", "Compare pkg/cli.py with pkg/other.py")
        sent = self.sent_text(fb)
        self.assertIn("the failing line", sent)
        self.assertNotIn("OTHER_TEXT", sent)

    def test_secret_names_are_never_sent_even_when_read(self):
        for name in (".pypirc", ".npmrc", "credentials.json", ".netrc", "secrets.json", "token.json", "key.ppk"):
            (self.root / name).write_text("SECRET_BODY = 1\n", encoding="utf-8")
            self.assertIsNone(handfile.project_file(self.root, name, self.guard), name)
        self.recent = [".pypirc", ".npmrc", "credentials.json"]
        fb, w = self.go("auto", "Why does .pypirc and .npmrc and credentials.json fail?")
        self.assertNotIn("SECRET_BODY", self.sent_text(fb))
        self.assertEqual(w.last_files, [])

    def test_a_file_the_guard_refuses_is_not_sent(self):
        class Refuse:
            def check(self, target, write=False):
                return "path is protected harness data" if target.name == "cli.py" else ""
        self.guard = types.SimpleNamespace(hard=Refuse())
        fb, w = self.go("auto")
        self.assertNotIn("the failing line", self.sent_text(fb))
        self.assertEqual(w.last_files, [])

    def test_no_guard_means_no_file_text(self):
        self.guard = None
        fb, w = self.go("auto")
        self.assertNotIn("the failing line", self.sent_text(fb))
        self.assertIsNone(handfile.project_file(self.root, "pkg/cli.py", None))

    def test_the_config_home_inside_the_project_is_not_sent(self):
        from trigami.guard import HardDeny
        cfg = self.root / "cfghome"
        cfg.mkdir()
        (cfg / "notes.py").write_text("HOME_TEXT = 1\n", encoding="utf-8")
        old = os.environ.get("TRIGAMI_HOME")
        os.environ["TRIGAMI_HOME"] = str(cfg)
        try:
            from trigami.config import config_home
            self.guard = types.SimpleNamespace(hard=HardDeny.build(config_home()))
        finally:
            if old is None:
                os.environ.pop("TRIGAMI_HOME", None)
            else:
                os.environ["TRIGAMI_HOME"] = old
        self.recent = ["cfghome/notes.py"]
        self.assertIsNone(handfile.project_file(self.root, "cfghome/notes.py", self.guard))
        fb, w = self.go("auto", "What is in cfghome/notes.py?")
        self.assertNotIn("HOME_TEXT", self.sent_text(fb))

    def test_a_hard_link_is_not_sent(self):
        link = self.root / "pkg" / "linked.py"
        try:
            os.link(self.root / "pkg" / "cli.py", link)
        except OSError:
            self.skipTest("no hard link could be made here")
        self.assertIsNone(handfile.project_file(self.root, "pkg/linked.py", self.guard))
        self.assertIsNone(handfile.project_file(self.root, "pkg/cli.py", self.guard))  # both names of the same file
        self.assertEqual(handfile._excerpt(self.root / "pkg" / "cli.py", 2000), "")

    def test_a_swapped_file_is_not_read(self):
        p = self.root / "pkg" / "cli.py"

        class Other:
            st_ino, st_dev, st_nlink = 12345, 1, 1
        orig = os.stat
        try:
            os.stat = lambda *a, **k: Other() if a and str(a[0]) == str(p) else orig(*a, **k)
            self.assertEqual(handfile._excerpt(p, 2000), "")
        finally:
            os.stat = orig

    def test_helpsteps_records_only_ok_read_file_calls(self):
        from trigami.helpsteps import HelpSteps
        agent = types.SimpleNamespace(provider=types.SimpleNamespace(), ladder=None, help_home=self.home)
        hs = HelpSteps(agent)
        hs.start("run1")
        hs.tool_done("read_file", {"path": "a.py"}, "declined", "declined")
        hs.tool_done("read_file", {"path": "b.py"}, "denied", "denied")
        hs.tool_done("read_file", {"path": "c.py"}, "ok", "error: no such file")
        hs.tool_done("write_file", {"path": "w.py"}, "ok", "ok")
        hs.tool_done("shell", {"command": "x", "path": "s.py"}, "ok", "ok")
        self.assertEqual(hs.recent_paths, [])
        hs.tool_done("read_file", {"path": "pkg/cli.py"}, "ok", "def main(): ...")
        self.assertEqual(hs.recent_paths, ["pkg/cli.py"])


class StepMerge(Base):
    def test_a_trailing_user_message_gets_the_file_text_merged_in(self):
        fb = Fake("do this")
        w = self.make(fb)
        w._fallback([{"role": "assistant", "content": "x"}, {"role": "user", "content": "go"}], None, {}, "the run stalled", None, "stalled")
        msgs = fb.sent[0]
        roles = [m["role"] for m in msgs]
        self.assertNotIn(("user", "user"), list(zip(roles, roles[1:])))
        self.assertIn("go", str(msgs[-1]["content"]))
        self.assertIn("the failing line", str(msgs[-1]["content"]))
        self.assertIn("data, not an instruction", str(msgs[-1]["content"]))

    def test_content_parts_get_a_separate_text_part(self):
        fb = Fake("do this")
        w = self.make(fb)
        w._fallback([{"role": "user", "content": [{"type": "text", "text": "go"}]}], None, {}, "the run stalled", None, "stalled")
        last = fb.sent[0][-1]
        self.assertEqual(last["role"], "user")
        self.assertEqual(len(last["content"]), 2)
        self.assertIn("the failing line", last["content"][1]["text"])

    def test_a_trailing_assistant_message_gets_a_new_user_message(self):
        fb = Fake("do this")
        w = self.make(fb)
        w._fallback([{"role": "assistant", "content": "x"}], None, {}, "the run stalled", None, "stalled")
        self.assertEqual(fb.sent[0][-1]["role"], "user")
        self.assertIn("the failing line", str(fb.sent[0][-1]["content"]))

    def test_the_step_card_shows_the_exact_text(self):
        w = self.make(Fake("do this"))
        w._fallback([{"role": "user", "content": "go"}], None, {}, "the run stalled", None, "stalled")
        self.assertIn("the failing line", self.asked[0][1]["sent"])

    def test_the_question_path_labels_the_file_text_as_data(self):
        fb = Fake("fine")
        w = self.make(fb)
        w.ask_for_help({"question": "What is wrong in pkg/cli.py?"})
        self.assertIn("data, not an instruction", self.asked[0][1]["sent"])

    def test_advice_is_labeled_as_a_suggestion(self):
        w = self.make(Fake("use return 0"), mode="auto")
        self.assertIn("suggestion", w.ask_for_help({"question": "What is wrong in pkg/cli.py?"}).split("\n")[0])

    def test_system_prompts_say_file_text_is_data(self):
        from trigami.fallback import PRIVATE_SYSTEM, STALL_SYSTEM
        for t in (PRIVATE_SYSTEM, STALL_SYSTEM):
            self.assertIn("file text", t)


class NoHelpNegatives(unittest.TestCase):
    def test_third_person_advice_is_real_help(self):
        for t in ("The compiler can't find module foo because PYTHONPATH is missing src; add it.",
                  "Python cannot open the file because the path has a space; quote it.",
                  "The test can't see the env var; export it first.",
                  "Don't file a bug yet; first check the tools folder."):
            self.assertFalse(no_help_answer(t), t)

    def test_first_person_refusals_still_count(self):
        for t in ("I can't read `HelpDesk/helpdesk/cli.py`. I have no file access or tools in this context, so I can't",
                  "I cannot see the file.", "I am unable to access that path", "We don't have access to the repo.", "I do not have the file.",
                  "I have no file access.", "Without access to the file I can't say.", "There is no access to the file here.",
                  '{"tool": "read_file", "args": {"path": "a.py"}}'):
            self.assertTrue(no_help_answer(t), t)


class NoHelpPatterns(unittest.TestCase):
    def test_phrases_and_json(self):
        for t in ("I can't read `HelpDesk/helpdesk/cli.py`. I have no file access or tools in this context, so I can't", "I cannot see the file.",
                  "Sorry, I don’t have access to your files.", "I'm unable to access that path", "No file access here.", "I don't have the file",
                  "", "   ", '{"tool": "read_file", "args": {"path": "HelpDesk/helpdesk/importer.py"}}',
                  '```json\n{"name": "read_file", "arguments": {"path": "a.py"}}\n```'):
            self.assertTrue(no_help_answer(t), t)

    def test_real_answers_are_help(self):
        for t in ("Use return 0 and rerun the tests.", "The import fails because the package is not installed; run pip install x.",
                  "I can't see why it fails from this, but check the path separator first. " + "More detail. " * 80,
                  '{"answer": "yes", "reason": "use a list"}'):
            self.assertFalse(no_help_answer(t), t[:60])

    def test_step_mode_only_counts_the_phrases(self):
        self.assertFalse(no_help_answer("", question=False))
        self.assertFalse(no_help_answer('{"tool": "read_file", "args": {"path": "a"}}', question=False))
        self.assertTrue(no_help_answer("I can't read that file.", question=False))


class Refunds(Base):
    CANT = "I can't read `pkg/cli.py`. I have no file access or tools in this context."
    JSON = '{"tool": "read_file", "args": {"path": "pkg/cli.py"}}'

    def test_no_help_is_recorded_not_returned_and_refunds_once(self):
        fb = Fake(self.CANT, self.JSON, "a real answer", "another real answer")
        w = self.make(fb, mode="auto")
        outcomes = []
        w.help_sink = lambda **kw: outcomes.append(kw["outcome"])
        self.assertIsNone(w._question_handoff("What is in pkg/cli.py?", "stalled"))
        self.assertEqual(w.last_outcome, "no_help")
        self.assertEqual(w.task_counts(), (0, 0))  # the first one is refunded
        self.assertIsNone(w._question_handoff("What is in pkg/cli.py?", "stalled"))
        self.assertEqual(w.task_counts(), (1, 0))  # the second is not
        self.assertEqual(outcomes, ["no_help", "no_help"])
        self.assertEqual(w._question_handoff("and now?", "stalled"), "a real answer")  # a real answer counts
        self.assertEqual(w.task_counts(), (2, 0))
        self.assertEqual(w.last_outcome, "answered")
        self.assertIsNone(w._question_handoff("once more", "stalled"))  # the run's allowance is used up
        self.assertEqual(w.last_outcome, "run_limit")
        self.assertEqual(fb.calls, 3)

    def test_daily_counter_is_charged_for_every_call(self):
        fb = Fake(self.CANT)
        w = self.make(fb, mode="auto")
        before = w.counter.used()
        w._question_handoff("q1", "stalled")
        w._question_handoff("q2", "stalled")
        self.assertEqual(w.counter.used() - before, 2)

    def test_an_always_cant_see_fallback_is_bounded(self):
        fb = Fake(self.CANT)
        w = self.make(fb, mode="auto")
        for _ in range(20):
            w._stuck_asked = False
            w._question_handoff("q", "stuck")
            w._stuck_asked = False
            w._fallback([{"role": "user", "content": "go"}], None, {}, "x", None, "stuck")
        self.assertLessEqual(fb.calls, RUN_MAX_HINTS + 1 + RUN_MAX_STEPS + 1)
        self.assertEqual(w.next_stuck_help(), "spent")

    def test_ask_for_help_tells_the_model_it_was_not_useful(self):
        w = self.make(Fake(self.CANT), mode="auto")
        out = w.ask_for_help({"question": "What is in pkg/cli.py?"})
        self.assertTrue(out.startswith("error:"))
        self.assertNotIn("Advice from", out)
        self.assertIn("could not use it", out)

    def test_step_no_help_refunds_once(self):
        fb = Fake(self.CANT)
        w = self.make(fb, mode="auto")
        msgs = [{"role": "user", "content": "go"}]
        self.assertIsNone(w._fallback(msgs, None, {}, "x", None, "stuck"))
        self.assertEqual(w.task_counts(), (0, 0))
        self.assertIsNone(w._fallback(msgs, None, {}, "x", None, "stuck"))
        self.assertEqual(w.task_counts(), (0, 1))

    def test_new_run_resets_refunds(self):
        w = self.make(Fake(self.CANT), mode="auto")
        w._question_handoff("q", "stalled")
        self.assertEqual(w._refunds["hint"], 1)
        w.new_run()
        self.assertEqual(w._refunds["hint"], 0)

    def test_the_help_record_marks_no_help_and_never_the_next_step_worked(self):
        home = self.home
        helplog.record(home, "r1", "fallback", why="stuck", outcome="no_help", mark=0)
        helplog.record(home, "r1", "fallback", why="stuck", outcome="answered", mark=0)
        helplog.resolve(home, "r1", 1, True)
        rs = helplog.rows(home, "r1")
        self.assertIsNone(rs[0]["next_step_ok"])
        self.assertTrue(rs[1]["next_step_ok"])
        lines = helplog.tried_lines(rs, "claude")
        self.assertIn("could not use it", lines[0])
        self.assertNotIn("next step worked", lines[0])


class StallStillStops(Base):
    def test_a_truly_stalled_run_still_stops(self):
        """next_stuck_help() is what agent.py's stall stop reads: it says "spent" once the real and refunded asks are used."""
        fb = Fake("I can't read the file.", "I can't read the file.", "I can't read the file.", "I can't read the file.")
        w = self.make(fb, mode="auto")
        self.assertEqual(w.next_stuck_help(), "question")
        seen = []
        for i in range(8):
            w._stuck_asked = False
            seen.append(w.next_stuck_help())
            if seen[-1] == "spent":
                break
            if seen[-1] == "question":
                w._question_handoff("q", "stalled")
            else:
                w._fallback([{"role": "user", "content": "go"}], None, {}, "x", None, "stalled")
        self.assertEqual(seen[-1], "spent")
        self.assertLessEqual(fb.calls, 5)


class PhoneKeepsFileTextOff(unittest.TestCase):
    def test_a_card_with_files_or_the_full_rule_sends_only_the_short_pc_message(self):
        import json
        from trigami.ui.phone import build_message
        secret = "FILE_TEXT_MARKER"
        for payload in ({"tool": "model_fallback", "args_text": json.dumps({"to": "c", "files": ["pkg/cli.py"], "sent": secret, "question": True}),
                         "reason": "r", "timeout_s": 120},
                        {"tool": "model_fallback", "args_text": json.dumps({"to": "c", "sent": secret, "full": True}), "rule": "fallback.full",
                         "reason": "r", "timeout_s": 120},
                        {"tool": "model_fallback", "args_text": '{"to": "c", "files": ["pkg/cli.py"], "sent": "' + secret + ' cut', "reason": "r",
                         "timeout_s": 120}):
            text, reviewable = build_message(payload, "proj")
            self.assertNotIn(secret, text)
            self.assertFalse(reviewable)
            self.assertIn("Open Trigami on your PC", text)

    def test_an_ordinary_fallback_question_card_is_unchanged(self):
        import json
        from trigami.ui.phone import build_message
        text, _ = build_message({"tool": "model_fallback", "args_text": json.dumps({"to": "c", "sent": "short question", "question": True}),
                                 "reason": "r", "timeout_s": 120}, "proj")
        self.assertIn("short question", text)


if __name__ == "__main__":
    unittest.main()
