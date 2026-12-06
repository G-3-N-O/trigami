"""Build 88: what a stuck hand-off to the fallback model carries (the brief) and how an answer that is no help is told apart.

Stub fallback models only: nothing here uses the network, a real model, the real config home or the real credential store."""

from __future__ import annotations

import json
import types
import unittest

from trigami import handfile
from trigami.fallback import (BRIEF_CLOSING, NO_TOOLS_LINE, STUCK_BRIEF_CHARS, DayCounter, FallbackConfig, FallbackEscalator, FallbackProvider,
                              PrivateMode, build_stuck_brief, no_help_answer, no_help_reason)
from trigami.ladder import EscalationRequest
from trigami.providers.base import AssistantTurn

from .test_build75_fallback_help import Base, Fake, KEY

CMD = "python -m minisql.cli --speed-test | Select-Object -Last 20"


def big_source() -> tuple[str, int]:
    """A 600-line module with `def run` around line 410; (text, the line of the failing statement)."""
    lines = [f"CONST_{i} = {i}" for i in range(1, 401)]
    lines += ["", "def run(a, b):"] + [f"    step_{k} = a + {k}" for k in range(1, 41)]
    fail = len(lines) + 1
    lines += ["    return a + b  # the failing statement"]
    lines += [f"LATER_{i} = {i}" for i in range(1, 150)]
    return "\n".join(lines) + "\n", fail


def failure(fail_line: int, **over) -> dict:
    raw = "\n".join(
        ["running speed test"] + [f"progress line {i:03d}" for i in range(1, 120)]
        + ["Traceback (most recent call last):", '  File "pkg/cli.py", line 2, in main', "    return run(1, '2')",
           f'  File "pkg/big.py", line {fail_line}, in run', "    return a + b",
           "TypeError: unsupported operand type(s) for +: 'int' and 'str'"])
    return {"cmd": CMD, "err": "TypeError: unsupported operand type(s) for +: 'int' and 'str'", "raw": raw,
            "tail": "SHORTTAIL flattened | one line", "n": 3, "scored": False, "classes": "", "label": "speed test", **over}


class Audit:
    def __init__(self):
        self.rows = []

    def record(self, kind, data, **kw):
        self.rows.append((kind, data))


class Usage:
    def __init__(self):
        self.fallbacks = 0
        self.rows = []

    def hand_off(self):
        self.fallbacks += 1

    def question_call(self, model, prompt_chars, answer_chars, secs, turn=None):
        self.fallbacks += 1
        self.rows.append((model, prompt_chars, answer_chars))


class Brief(Base):
    def setUp(self):
        super().setUp()
        src, self.fail_line = big_source()
        (self.root / "pkg" / "big.py").write_text(src, encoding="utf-8")
        self.recent = ["pkg/cli.py", "pkg/big.py"]
        self.failed = failure(self.fail_line)
        self.audit = Audit()

    def make(self, fb, mode="auto", private=None, usage=None):
        cfg = FallbackConfig(model="claude", mode=mode, on_down=True, on_stuck=True)
        w = FallbackProvider(Fake("a question"), "local", lambda: fb, "claude", cfg, DayCounter(self.home), self.confirm, audit=self.audit,
                             private=private)
        w.file_context = lambda: (self.root, list(self.recent), self.guard)
        w.failure_source = lambda: self.failed
        w.usage = usage
        return w

    def req(self):
        return EscalationRequest("make the speed test pass", "Write CLI shell + speed test", "stuck", 6, "ran it twice", "short last output")

    def escalate(self, fb, **kw):
        w = self.make(fb, **kw)
        FallbackEscalator(w).escalate(self.req())
        return w, self.sent_text(fb)

    def step(self, fb, **kw):
        w = self.make(fb, **kw)
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"},
                {"role": "assistant", "content": "ok"}, {"role": "user", "content": "[tool result trimmed]"}]
        turn = w._fallback(msgs, [{"name": "shell"}], {}, "the run stalled and a hint did not unstick it", None, "stalled")
        return w, turn, "\n".join(str(m.get("content")) for m in fb.sent[0])

    # ---- what goes ----------------------------------------------------------------------------------------------
    def test_hand_off_has_command_end_of_output_and_the_function_of_the_deepest_frame(self):
        fb = Fake("Change `run` to convert b.")
        w, sent = self.escalate(fb)
        self.assertIn(CMD, sent)
        self.assertIn("progress line 119", sent)  # the end of the output
        self.assertIn("TypeError: unsupported operand", sent)
        self.assertNotIn("progress line 001", sent)  # more than 70 lines back: cut from the start
        self.assertIn("def run(a, b):", sent)  # the function of the deepest frame, not the head of the file
        self.assertIn(f">>{self.fail_line:>5}|", sent)
        self.assertNotIn("CONST_1 = 1", sent)
        self.assertNotIn("LATER_1 =", sent)
        self.assertTrue(sent.startswith(NO_TOOLS_LINE) or NO_TOOLS_LINE in sent.split("\n\n")[0] + sent[:200])
        self.assertTrue(sent.rstrip().endswith(BRIEF_CLOSING))
        self.assertLessEqual(len(sent), STUCK_BRIEF_CHARS + 200)

    def test_the_output_keeps_its_lines_and_never_falls_back_to_the_flattened_tail(self):
        fb = Fake("ok")
        _w, sent = self.escalate(fb)
        self.assertNotIn("SHORTTAIL", sent)
        self.assertIn("progress line 118\nprogress line 119\nTraceback", sent)
        self.assertEqual(sum(1 for ln in sent.split("\n") if ln.startswith("progress line")), 70 - 6)  # the last 70 lines, 6 of them the traceback

    def test_the_short_tail_is_used_only_when_there_are_no_raw_lines(self):
        self.failed = failure(self.fail_line, raw="")
        _w, sent = self.escalate(Fake("ok"))
        self.assertIn("SHORTTAIL", sent)

    def test_no_failure_open_still_sends_the_question_and_the_last_output(self):
        self.failed = {}
        fb = Fake("ok")
        _w, sent = self.escalate(fb)
        self.assertIn("Last outputs: short last output", sent)
        self.assertNotIn("Failing command", sent)
        self.assertIn(NO_TOOLS_LINE, sent)

    def test_no_traceback_uses_the_most_recently_changed_source_file(self):
        self.failed = failure(self.fail_line, raw="boom: something failed", err="boom")
        self.recent = ["pkg/big.py", "pkg/cli.py"]
        _w, sent = self.escalate(Fake("ok"))
        self.assertIn("def main():", sent)  # pkg/cli.py came last
        self.assertIn("function main", sent)  # no word of the error is in any file: the function nearest the end of the newest file, not the file head

    def test_no_traceback_uses_the_function_that_holds_the_words_of_the_error(self):
        self.failed = failure(self.fail_line, raw="ERROR: could not run step_17 on the input", err="ERROR: could not run step_17 on the input")
        self.recent = ["pkg/big.py", "pkg/cli.py"]  # cli.py is newer, but only big.py has the error's word
        _w, sent = self.escalate(Fake("ok"))
        self.assertIn("function run", sent)
        self.assertIn("step_17 = a + 17", sent)
        self.assertNotIn("CONST_1 = 1", sent)

    def test_no_check_failing_sends_the_last_shell_command_and_its_output(self):
        from trigami.helpsteps import HelpSteps
        tr = types.SimpleNamespace(help_failure=lambda: {"files": []})
        hs = HelpSteps(types.SimpleNamespace(_tracker=tr, provider=None, ladder=None))
        self.assertEqual(hs.failure_facts(), {"files": []})
        hs.tool_done("shell", {"command": "python -m minisql.cli --speed-test"}, "ok", "exit code 1\nspeed ok\nERROR: could not run step_17")
        facts = hs.failure_facts()
        self.assertEqual(facts["cmd"], "python -m minisql.cli --speed-test")
        self.assertIn("ERROR: could not run step_17", facts["raw"])
        self.failed = facts
        _w, sent = self.escalate(Fake("ok"))
        self.assertIn("python -m minisql.cli --speed-test", sent)
        self.assertIn("speed ok", sent)
        self.assertIn("function run", sent)

    def test_an_env_dump_or_a_passing_command_is_never_the_last_shell_the_help_is_about(self):
        from trigami.helpsteps import HelpSteps
        tr = types.SimpleNamespace(help_failure=lambda: {"files": []})
        hs = HelpSteps(types.SimpleNamespace(_tracker=tr, provider=None, ladder=None))
        hs.tool_done("shell", {"command": "printenv"}, "ok", "exit code 1\nSECRET_TOKEN=hunter2")
        self.assertEqual(hs.failure_facts(), {"files": []})
        hs.tool_done("shell", {"command": "type .env"}, "ok", "exit code 1\nTOKEN=hunter2")
        self.assertEqual(hs.failure_facts(), {"files": []})
        hs.tool_done("shell", {"command": "python ok.py"}, "ok", "exit code 0\nfine")
        self.assertEqual(hs.failure_facts(), {"files": []}, "a command that worked is not what the help is about")

    def test_the_command_is_whole_but_bounded(self):
        self.failed = failure(self.fail_line, cmd="python -c " + "x" * 1500)
        _w, sent = self.escalate(Fake("ok"))
        line = next(ln for ln in sent.split("\n") if ln.startswith("python -c"))
        self.assertEqual(len(line), 1000)

    # ---- safety -------------------------------------------------------------------------------------------------
    def test_secrets_never_go_in_any_part(self):
        (self.root / "pkg" / "cli.py").write_text(f'KEY = "{KEY}"\ndef main():\n    return 1\n', encoding="utf-8")
        self.failed = failure(self.fail_line, cmd=f"python run.py --key {KEY}", raw=self.failed["raw"] + f"\nusing {KEY}\n  File \"pkg/cli.py\", line 3, in main")
        fb = Fake("ok")
        w, sent = self.escalate(fb)
        self.assertNotIn(KEY, sent)
        self.assertNotIn(KEY, json.dumps(self.audit.rows))
        self.assertNotIn(KEY, w.last_question)

    def test_files_the_guard_refuses_are_never_inlined(self):
        (self.root / ".env").write_text("TOKEN=hunter2\nline2\n", encoding="utf-8")
        (self.root / "server.pem").write_text("-----BEGIN PRIVATE KEY-----\nxyz\n", encoding="utf-8")
        (self.outside / "out.py").write_text("OUTSIDE_TEXT = 1\n", encoding="utf-8")
        self.recent = [".env", "server.pem", str(self.outside / "out.py"), "pkg/cli.py"]
        self.failed = failure(self.fail_line, raw=self.failed["raw"].replace("pkg/big.py", ".env") + f'\n  File "server.pem", line 1\n  File "{self.outside / "out.py"}", line 1\n')
        _w, sent = self.escalate(Fake("ok"))
        for bad in ("hunter2", "BEGIN PRIVATE", "OUTSIDE_TEXT"):
            self.assertNotIn(bad, sent)

    def test_a_file_the_run_never_read_or_wrote_is_not_inlined(self):
        self.recent = ["pkg/cli.py"]  # big.py is in the traceback but nothing read or wrote it
        _w, sent = self.escalate(Fake("ok"))
        self.assertNotIn("def run(a, b):", sent)

    def test_with_no_guard_no_code_goes(self):
        text, labels, sizes = build_stuck_brief("q", self.failed, self.root, self.recent, None)
        self.assertEqual(labels, [])
        self.assertNotIn("code", sizes)
        self.assertIn(CMD, text)

    def test_total_size_cap_holds_for_huge_inputs(self):
        raw = "\n".join("E" * 380 for _ in range(400))
        self.failed = failure(self.fail_line, raw=raw + "\n" + self.failed["raw"], cmd="c" * 9000)
        w, sent = self.escalate(Fake("ok"))
        self.assertLessEqual(len(sent), STUCK_BRIEF_CHARS + 200)
        self.assertLessEqual(len(w.last_question), STUCK_BRIEF_CHARS)

    def test_private_mode_and_second_look_carry_no_brief(self):
        fb = Fake("ok")
        w = self.make(fb, private=PrivateMode.__new__(PrivateMode))
        self.assertIsNone(w._stuck_brief("q", "stalled"))
        w2 = self.make(fb)
        self.assertIsNone(w2._stuck_brief("q", "second_look"))

    # ---- the step path ------------------------------------------------------------------------------------------
    def test_the_step_path_gets_the_brief_as_its_last_message(self):
        fb = Fake("Replace `return a + b` with `return a + int(b)` in run.")
        w, turn, sent = self.step(fb)
        self.assertIsNotNone(turn)
        last = fb.sent[0][-1]["content"]
        self.assertIn(CMD, last)
        self.assertIn("progress line 119", last)
        self.assertIn("def run(a, b):", last)
        self.assertTrue(last.rstrip().endswith(BRIEF_CLOSING))
        self.assertEqual(len([m for m in fb.sent[0] if m["role"] == "user"]), 2)  # merged into the last user message, not a third one

    def test_audit_rows_name_parts_and_sizes_for_both_paths(self):
        fb = Fake("Change run to cast b.")
        self.escalate(fb)
        fb2 = Fake("Change run to cast b.")
        self.audit.rows.clear()
        self.step(fb2)
        row = self.audit.rows[-1][1]
        self.assertEqual(row["outcome"], "answered")
        self.assertEqual(row["parts"], ["intro", "question", "cmd", "output", "code"])
        self.assertTrue(all(isinstance(v, int) and v > 0 for v in row["sizes"].values()))
        self.assertGreaterEqual(row["files"], 1)
        self.assertGreater(row["chars"], 1000)
        self.assertNotIn("TypeError", json.dumps(row))  # sizes only, never contents

    def test_the_card_lists_the_parts_and_shows_the_text(self):
        fb = Fake("Change run to cast b.")
        self.escalate(fb, mode="ask")
        tool, card, ask = self.asked[0]
        self.assertEqual(card["parts"], ["intro", "question", "cmd", "output", "code"])
        self.assertIn(CMD, card["sent"])
        self.assertIn("failing command", ask)

    # ---- no_help ------------------------------------------------------------------------------------------------
    def test_cant_see_with_an_edit_named_is_an_answer(self):
        text = "I can't see the file, but change the join in executor.py to use str(x) for each item."
        self.assertEqual(no_help_reason(text), "")
        self.assertFalse(no_help_answer(text))
        self.assertEqual(no_help_reason("I can't read the rest of the traceback, but:\n```python\nreturn a + int(b)\n```"), "")
        fb = Fake(text)
        w, _sent = self.escalate(fb)
        self.assertEqual(w.last_outcome, "answered")

    def test_reasons_are_fixed_words(self):
        self.assertEqual(no_help_reason(""), "empty")
        self.assertEqual(no_help_reason('{"tool": "read_file", "args": {"path": "a.py"}}'), "tool_json")
        self.assertEqual(no_help_reason("I can't see the file you mean. Could you paste it?"), "cant_see")
        self.assertEqual(no_help_reason("I don't have access to your files."), "cant_see")
        self.assertEqual(no_help_reason("", question=False), "")
        self.assertEqual(no_help_reason("The cause is the join on line 3; use str(x) instead."), "")

    def test_a_pure_refusal_is_no_help_with_a_reason_in_the_audit(self):
        w, _sent = self.escalate(Fake("I can't see the file. Please paste it."))
        self.assertEqual(w.last_outcome, "no_help")
        row = self.audit.rows[-1][1]
        self.assertEqual(row["reason"], "cant_see")
        self.assertNotIn("paste", json.dumps(row))
        self.assertEqual(row["parts"], ["intro", "question", "cmd", "output", "code"])

    def test_empty_and_tool_json_answers_carry_their_reason(self):
        w, _ = self.escalate(Fake("   "))
        self.assertEqual(self.audit.rows[-1][1]["reason"], "empty")
        self.assertEqual(w.last_outcome, "failed")
        self.audit.rows.clear()
        self.escalate(Fake('{"name": "read_file", "arguments": {"path": "x.py"}}'))
        self.assertEqual(self.audit.rows[-1][1]["reason"], "tool_json")

    def test_a_step_no_help_writes_a_ledger_row_and_a_reason(self):
        usage = Usage()
        fb = Fake("I can't see the file. Please paste it.")
        w, turn, _ = self.step(fb, usage=usage)
        self.assertIsNone(turn)
        self.assertEqual(len(usage.rows), 1)
        self.assertEqual(usage.rows[0][0], "claude")
        self.assertGreater(usage.rows[0][1], 1000)
        self.assertEqual(usage.fallbacks, 1)  # counted once, not twice
        row = self.audit.rows[-1][1]
        self.assertEqual((row["outcome"], row["reason"]), ("no_help", "cant_see"))
        self.assertIn("parts", row)

    def test_a_step_that_names_an_edit_is_not_no_help(self):
        fb = Fake("I can't see the whole file, but replace `return a + b` with `return a + int(b)` in run.")
        w, turn, _ = self.step(fb)
        self.assertIsNotNone(turn)
        self.assertEqual(self.audit.rows[-1][1]["outcome"], "answered")

    def test_without_a_failure_source_nothing_changes(self):
        fb = Fake("ok")
        w = self.make(fb)
        w.failure_source = None
        FallbackEscalator(w).escalate(self.req())
        sent = self.sent_text(fb)
        self.assertNotIn(NO_TOOLS_LINE, sent)
        self.assertIn("Last outputs: short last output", sent)


class RegionTests(Base):
    def test_a_region_is_the_function_with_numbers_and_the_failing_line_marked(self):
        src, fail = big_source()
        (self.root / "pkg" / "big.py").write_text(src, encoding="utf-8")
        text, labels = handfile.code_regions(self.root, f'File "pkg/big.py", line {fail}, in run', ["pkg/big.py"], self.guard)
        self.assertEqual(len(labels), 1)
        self.assertIn("function run", text)
        self.assertIn(f">>{fail:>5}| ", text)
        self.assertIn("def run(a, b):", text)

    def test_a_function_longer_than_the_cap_keeps_a_window_and_its_def_line(self):
        body = ["def huge(a):"] + [f"    v{i} = a * {i}  # padding padding padding" for i in range(1, 300)] + ["    return a / 0"]
        (self.root / "pkg" / "huge.py").write_text("\n".join(body) + "\n", encoding="utf-8")
        text, _labels = handfile.code_regions(self.root, f'File "pkg/huge.py", line {len(body)}, in huge', ["pkg/huge.py"], self.guard,
                                              per_region=1500)
        self.assertIn("def huge(a):", text)
        self.assertIn("return a / 0", text)
        self.assertLess(len(text), 2300)


class ThroughTheAgent(unittest.TestCase):
    pass


try:
    from .test_b85_stuck import FakeFallback, Model, Stuck, loop_rule
except Exception:  # pragma: no cover
    Stuck = None

if Stuck is not None:
    class ThroughTheAgent(Stuck):  # noqa: F811
        def test_a_stuck_run_reaches_the_fallback_and_the_stub_receives_the_brief(self):
            (self.root / "btree.py").write_text("# b+ tree\ndef helper():\n    return 1\n\n\ndef split(node):\n    key = node\n    VALUE = 0\n    return key + VALUE\n")
            fb = FakeFallback(["Change split in btree.py: old `return key + VALUE` -> new `return key`."] * 6)
            agent = self.build(Model(loop_rule()), fallback=fb)
            tracker_of = lambda: getattr(agent, "_tracker", None)  # noqa: E731

            def source():
                tr = tracker_of()
                fn = getattr(tr, "help_failure", None) or getattr(tr, "recent_failure", None)
                return fn() if fn else {}
            agent.provider.failure_source = source
            self.run_agent(agent)
            self.assertGreaterEqual(len(fb.calls), 1)
            first = fb.calls[0]
            sent = "\n".join(str(m.get("content")) for m in first)
            self.assertIn(NO_TOOLS_LINE, sent)
            self.assertIn("t_btree.py", sent)  # the failing command
            self.assertIn("AssertionError: node 1034 missing", sent)  # the end of its output
            self.assertIn("def split(node):", sent)  # the code around the failing frame (btree.py line 9)
            self.assertTrue(sent.rstrip().endswith(BRIEF_CLOSING))


if __name__ == "__main__":
    unittest.main()
