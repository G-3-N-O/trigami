"""2.1.4 (S2): the checking matches the job. A run whose tests passed after the last change gets no model check, one short question or one
full review, by four signs Trigami counts itself. Scripted fake models and a fake shell only: no engine, no network."""

import dataclasses
import tempfile
import time
import unittest
from pathlib import Path

from trigami import callrules, greenrun, growth, run_tuning
from trigami.executor import ToolResult
from trigami.audit import AuditLog
from trigami.agent import Agent
from trigami.executor import Executor
from trigami.gate import Gate
from trigami.job import headless
from trigami.policy import Policy
from trigami.tools import Toolbox

from .gate_helpers import GateCase, call, plan_done, plan_set, say, standard_check

TASK = ("Write total.py with a function total(xs).\n- It must return 0 for an empty list.\n- It must skip None values.\n"
        "- It must round the result to 2 decimals.")
APP = "def total(xs):\n    return round(sum(x for x in xs if x is not None), 2)\n"
TEST = "from total import total\n\n\ndef test_total():\n    assert total([1, None, 2.555]) == 3.56\n"
PASS, FAIL = "exit code 0\n3 passed in 0.10s", "exit code 1\nFAILED tests/test_total.py::test_total\n1 failed, 2 passed in 0.10s"
GAP = 'GAP: "It must return 0 for an empty list" | WRONG: total in total.py returns None | CHECK: total([]) gives 0'
RUN = "python -m pytest -q"


def write(path="total.py", content=APP):
    return call("write_file", path=path, content=content)


def test():
    return call("shell", command=RUN)


test.__test__ = False


class Model:
    """The run's model. A check is told apart by its text; anything else takes the next scripted turn."""

    def __init__(self, script, checks=(), steps=()):
        self.script, self.checks, self.steps = list(script), list(checks), list(steps)
        self.kinds, self.asked, self.main, self.about_steps = [], [], [], []

    def set_thinking_cap(self, cap):
        self.cap = cap

    def reasoning_plan(self):
        from trigami import reasoning
        return reasoning.plan("budget_tokens", "medium", 4096, None, getattr(self, "cap", None))

    def chat(self, messages, tools, **kw):
        head, last = str(messages[0].get("content")), str(messages[-1].get("content"))
        kind = ("full" if head == greenrun.FULL_SYSTEM else "short" if last.startswith("Harness check before your answer")
                else "old" if head.startswith(("You check finished work", "You review finished work")) else "main")
        if last.startswith("Harness note: the run ends here"):
            kind = "close"
        if last.startswith("Harness question before your answer"):  # which open steps are done: "ALL DONE" unless the test says otherwise
            self.about_steps.append((list(messages), tools))
            reply = self.steps.pop(0) if self.steps else "ALL DONE"
            return say(reply) if isinstance(reply, str) else reply
        self.kinds.append(kind)
        if kind != "main":
            self.asked.append((list(messages), tools, getattr(self, "cap", None)))
            return self.checks.pop(0) if self.checks and not isinstance(self.checks[0], str) else say(self.checks.pop(0) if self.checks else "ALL MET")
        self.main.append((list(messages), tools))
        assert self.script, f"the script ran out: {self.kinds}; {last[:300]}"
        return self.script.pop(0)

    def close(self):
        pass


class GreenCase(GateCase):
    def setUp(self):
        super().setUp()
        (self.root / "tests").mkdir()
        (self.root / "tests/test_total.py").write_text(TEST)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        standard_check(self.home)

    def play(self, script, checks=(), results=None, task=TASK, refuse=None, steps=(), context="", **attrs):
        self.audit_path.unlink(missing_ok=True)
        (self.root / "total.py").unlink(missing_ok=True)
        self.model, outputs = Model(script, checks, steps), iter(results or [])
        tb = Toolbox(self.root, trust_env=False)
        self.shells = []

        def shell(args):
            self.shells.append(args["command"])
            out = next(outputs, PASS)
            return out(self.root) if callable(out) else out
        tb.specs["shell"] = dataclasses.replace(tb.specs["shell"], func=shell)
        ex = Executor(Policy(self.root), tb, lambda *a: True, audit=AuditLog(self.audit_path))
        a = self.a = Agent(self.model, ex, tool_mode="native", on_event=lambda k, d: self.events.append((k, d)), gate=Gate(self.root),
                           review=True, max_steps=attrs.pop("max_steps", 40), stall_steps=50)
        a.help_home = self.home
        if refuse:
            execute = ex.run
            ex.run = lambda n, args, *x, **k: ToolResult(refuse[1], "no") if refuse[0](n, args) else execute(n, args, *x, **k)
        for k, v in attrs.items():
            setattr(a, k, v)
        res = a.run(task, context)
        rows = [r for r in self.audit_rows() if r["tool"] == "finish_level"]
        self.assertEqual(len(rows), 1, "one audit line per run")
        self.row = rows[0]["args"]
        self.why = rows[0]["reason"]
        return res

    def checks_made(self):
        return [k for k in self.model.kinds if k != "main"]

    def value(self, key):
        return str(self.row[key])


class LevelTests(GreenCase):
    def test_no_sign_means_no_model_check(self):
        res = self.play([write(), test(), say("Done.")])
        self.assertEqual((res.status, self.checks_made()), ("done", []))
        self.assertEqual((self.value("level"), self.value("signs")), ("none", ""))
        self.assertEqual(res.final, "Done.")

    def test_a_function_the_tests_never_mention_gets_one_short_question_in_the_same_conversation(self):
        res = self.play([write(), test(), say("Done.")], task=TASK + "\n- Add a function grand_total(rows) too.")
        self.assertEqual((res.status, self.checks_made()), ("done", ["short"]))
        messages, tools, cap = self.model.asked[0]
        last, last_tools = self.model.main[-1]
        self.assertEqual(messages[:len(last)], last)  # the engine's cached prompt is extended, not replaced
        self.assertEqual(tools, last_tools)
        self.assertEqual(cap, greenrun.SHORT_THINK)
        self.assertIn("grand_total", messages[-1]["content"])
        self.assertEqual((self.value("signs"), self.value("outcome")), ("weak tests", "nothing missing"))

    def test_two_signs_get_one_full_review_with_the_plan_and_the_files(self):
        res = self.play([plan_set("write total.py", "run the tests"), write(content="def total(xs): pass\n"), test(), write(content="def total(xs): 1\n"), test(),
                         write(), test(), say("Done.")], results=[FAIL, FAIL, PASS], task=TASK + "\n- Add grand_total(rows).")
        self.assertEqual((res.status, self.checks_made()), ("done", ["full"]))
        body = self.model.asked[0][0][1]["content"]
        for part in ("grand_total(rows)", '<file path="total.py">', "[x] 1. write total.py"):
            self.assertIn(part, body)
        self.assertEqual(self.value("signs"), "struggled, weak tests")

    def test_a_large_change_is_a_sign(self):
        self.play([write(), *(write(f"part{i}.py", f"x = {i}\n") for i in range(3)), test(), say("Done.")])
        self.assertEqual((self.value("signs"), self.checks_made()), ("large", ["short"]))

    def test_failing_again_without_an_edit_is_one_failure(self):
        self.play([test(), write(content="def total(xs): pass\n"), test(), test(), write(), test(), say("Done.")], results=[FAIL, FAIL, FAIL, PASS])
        self.assertEqual((self.value("signs"), self.checks_made()), ("", []))

    def test_a_job_milestone_gets_the_short_question_and_the_last_one_the_full_review(self):
        script = [write(), test(), say("Done.")]
        self.play(script, is_job=True)
        self.assertEqual((self.value("signs"), self.checks_made()), ("multi-stage", ["short"]))
        self.play(script, is_job=True, last_milestone=True)
        self.assertEqual(self.checks_made(), ["full"])

    def test_which_milestone_is_the_last(self):
        view = lambda *states: [{"title": "x", "state": s} for s in states]  # noqa: E731
        self.assertTrue(greenrun.last_milestone(view("passed", "running")))
        self.assertTrue(greenrun.last_milestone(view("running")))
        self.assertFalse(greenrun.last_milestone(view("running", "todo")))
        self.assertFalse(greenrun.last_milestone(None))

    def test_the_setting_that_turns_the_finish_check_off_still_does(self):
        run_tuning.save(self.home, run_tuning.RunTuning(finish_check=False))
        self.play([write(), test(), say("Done.")], is_job=True, last_milestone=True)
        self.assertEqual((self.checks_made(), self.value("outcome")), ([], "switched off in Settings"))


class SendBackTests(GreenCase):
    WEAK = TASK + "\n- Add grand_total(rows)."

    def test_a_named_gap_goes_back_once_and_the_tests_run_again_but_the_check_does_not(self):
        res = self.play([write(), test(), say("Done."), write(content=APP + "# empty\n"), test(), say("Fixed.")], [GAP, GAP], task=self.WEAK)
        self.assertEqual((res.status, res.final, self.checks_made()), ("done", "Fixed.", ["short"]))
        self.assertIn("return 0 for an empty list", self.model.main[-1][0][-5]["content"] + str(self.model.main[3][0][-1]["content"]))
        self.assertEqual(self.shells, [RUN, RUN])
        self.assertEqual((self.value("outcome"), self.value("gaps"), self.value("changed_after")), ("sent back", "1", "1"))
        roles = [m["role"] for m in self.model.main[3][0][-4:]]
        self.assertEqual(roles, ["assistant", "user", "assistant", "user"])

    def test_an_edit_after_the_check_is_tested_by_the_harness_and_not_checked_again(self):
        res = self.play([write(), test(), say("Done."), write(content=APP + "# empty\n"), say("Fixed.")], [GAP], task=self.WEAK)
        self.assertEqual((res.status, self.checks_made(), self.shells), ("done", ["short"], [RUN, RUN]))

    def test_vague_or_unreadable_answers_do_not_send_the_model_back(self):
        for reply in ("Maybe look at the edge cases?", "", "GAP: the final report should mention speed | CHECK: read it", call("shell", command="echo no")):
            with self.subTest(reply=str(reply)[:20]):
                res = self.play([write(), test(), say("Done.")], [reply], task=self.WEAK)
                self.assertEqual((res.final, self.shells, self.value("outcome") == "sent back"), ("Done.", [RUN], False))

    def test_a_gap_must_quote_the_task_or_the_plan(self):
        source = "- It must **return `0`** for an\n  empty list.\n- Round to 2 decimals, always.\nwrite the 'export' command"
        tail = " | WRONG: total() returns None | CHECK: total([]) gives 0"
        for said in ('"It must return 0 for an empty list."', '"it must  return `0` for an EMPTY list"', "\u201creturn 0 for an empty list\u201d", 'Rule 1, "**round** to 2 decimals", is not met',
                     '"It must give 0 for an empty list"', '"return 0 for the empty list"', "Round to 2 decimals", '"write the export command"'):
            self.assertTrue(greenrun.quotes(said + tail, source), said)
        for said in ('"empty list"', "`**Empty** list`", '"return0foranempty list"'):  # exact, so it may be short
            self.assertTrue(greenrun.quotes(said + tail, source), said)
        self.assertTrue(greenrun.quotes('"Case-insensitive"' + tail, "Sort names, case-insensitive."))
        self.assertTrue(greenrun.quotes('"\u7a7a\u306e\u30ea\u30b9\u30c8\u306f0\u3092\u8fd4\u3059"' + tail, "\u95a2\u6570\u306f\u7a7a\u306e\u30ea\u30b9\u30c8\u306f0\u3092\u8fd4\u3059\u3053\u3068\u3002"))
        for said in ('"It must raise ValueError for text"', '"list"', '"empty rows"', "", '"round to 2 decimals and sort"', '"It must return an error for text"', "the total must be rounded"):
            self.assertFalse(greenrun.quotes(said + tail, source), said)
        self.assertFalse(greenrun.quotes('"is wrong" | WRONG: it does not "return 0 for an empty list" | CHECK: x', source))

    def test_an_invented_requirement_is_dropped_and_counted(self):
        invented = 'GAP: "It must raise ValueError for text" | WRONG: total() adds it | CHECK: total(["a"]) raises'
        res = self.play([write(), test(), say("Done.")], [invented], task=self.WEAK)
        self.assertEqual((res.final, self.shells, self.checks_made()), ("Done.", [RUN], ["short"]))
        self.assertEqual((self.value("outcome"), self.value("gaps"), self.value("unquoted")), ("every gap was dropped", "0", "1"))
        unseen = 'GAP: "It must skip None values" | WRONG: this cannot be verified from what is shown | CHECK: total([None])'
        self.play([write(), test(), say("Done.")], [unseen], task=self.WEAK)
        self.assertEqual((self.value("outcome"), self.value("unquoted")), ("every gap was dropped", "0"))
        self.play([write(), test(), say("Done."), say("Still done.")], [invented + "\n" + GAP], task=self.WEAK, is_job=True)  # two signs: the full check
        self.assertEqual((self.checks_made(), self.value("outcome"), self.value("gaps"), self.value("unquoted")), (["full"], "sent back", "1", "1"))
        self.assertNotIn("ValueError", self.model.main[-1][0][-1]["content"])

    def test_a_gap_line_that_says_there_is_no_gap_is_dropped_and_counted(self):
        head = '"It must skip None values" | '
        for said in ("WRONG: nothing is wrong, total() skips None | CHECK: total([None]) gives 0", "WRONG: total() skips None, so there is no gap. | CHECK: x",
                     "WRONG: total() skips them. Nothing is missing | CHECK: x", "WRONG: this is not a gap because total() skips None | CHECK: x",
                     "WRONG: no gap | CHECK: x", "WRONG: total() skips None (not a gap) | CHECK: x", "WRONG: it's handled, ALL MET | CHECK: x",
                     "WRONG: total() adds only numbers | CHECK: total([None]) gives 0 - no gap", "WRONG: total() skips None \u2014 No gap here."):
            self.assertTrue(greenrun.says_no_gap(head + said), said)
        for said in ("WRONG: None is handled as 0 | CHECK: x", "WRONG: only the first row is correct | CHECK: x", "WRONG: prints that nothing is missing when a row is | CHECK: x",
                     "WRONG: there is no gap between the cards | CHECK: x", "WRONG: rows are drawn with no gap | CHECK: x", "WRONG: not ALL MET for None | CHECK: x",
                     "WRONG: exits with 1 if nothing is wrong | CHECK: x", 'WRONG: prints "nothing is wrong" | CHECK: x', "WRONG: total() fails | CHECK: nothing is missing, prints OK",
                     "WRONG: it is wrong that there is no gap | CHECK: x", "WRONG: total() returns None | CHECK: total([]) gives 0",
                     "WRONG: ALL MET for numbers, None is absent | CHECK: x", "WRONG: ALL MET, but None still raises | CHECK: x",
                     "WRONG: no gap for numbers, but None still raises | CHECK: x", "WRONG: no gap, but None still raises | CHECK: x",
                     "WRONG: nothing is wrong, except that None still raises | CHECK: x"):
            self.assertFalse(greenrun.says_no_gap(head + said), said)
        self.assertFalse(greenrun.says_no_gap('"leave a gap of 8px" | WRONG: the cards touch, there is no gap | CHECK: x'))
        self.assertFalse(greenrun.says_no_gap('"say what is missing" | WRONG: it always prints OK, nothing is missing | CHECK: x'))
        none = GAP.split(" | ")[0] + " | WRONG: total() already does this, so there is no gap | CHECK: total([])"
        res = self.play([write(), test(), say("Done.")], [none], task=self.WEAK)
        self.assertEqual((res.final, self.shells), ("Done.", [RUN]))
        self.assertEqual((self.value("outcome"), self.value("gaps"), self.value("unquoted")), ("every gap was dropped", "0", "1"))
        self.play([write(), test(), say("Done."), say("Still done.")], [none + "\n" + GAP], task=self.WEAK, is_job=True)
        self.assertEqual((self.checks_made(), self.value("outcome"), self.value("gaps"), self.value("unquoted")), (["full"], "sent back", "1", "1"))

    def test_what_else_a_gap_may_quote(self):
        (self.root / "SPEC.md").write_text("Rows are sorted by date, newest first.")
        gap = 'GAP: "sorted by date, newest first" | WRONG: total.py keeps the order | CHECK: total(rows)'
        script = [write(), test(), say("Done."), say("Still done.")]
        for more, context, sent in ((" Follow SPEC.md.", "", True), ("", "User: rows must be sorted by date, newest first", True), ("", "", False)):
            with self.subTest(more=more, context=context):
                self.play(script, [gap], task=self.WEAK + more, context=context)
                self.assertEqual(self.value("outcome") == "sent back", sent)
        (self.root / "TODO.md").write_text("[ ] sorted by date, newest first")
        ticked = [*script[:2], call("read_file", path="TODO.md"), write("TODO.md", "[x] sorted by date, newest first"), *script[2:]]
        self.play(ticked, [gap], task=self.WEAK + " Do what TODO.md says.")
        self.assertEqual(self.value("outcome"), "sent back")
        script[0] = write(content=APP + "# sorted by date, newest first\n")  # a file the run created is no requirement
        self.play(script, [gap], task=self.WEAK)
        self.assertEqual(self.value("outcome"), "every gap was dropped")
        report = 'GAP: "The report must list every skipped row" | WRONG: the report must list the rows and does not | CHECK: read it'
        self.play(script, [report], task=self.WEAK + "\n- The report must list every skipped row.")
        self.assertEqual(self.value("outcome"), "sent back")

    def test_an_answer_without_an_edit_ends_the_run(self):
        res = self.play([write(), test(), say("Done."), say("The notes are wrong; total.py already does this.")], [GAP], task=self.WEAK)
        self.assertEqual((res.status, res.final), ("done", "The notes are wrong; total.py already does this."))
        self.assertEqual((self.checks_made(), self.shells, len(self.model.main)), (["short"], [RUN], 4))
        back = self.model.main[-1][0][-1]["content"]
        self.assertIn("First compare each note with the code you already have", back)
        self.assertNotIn("running the code", back)

    def test_a_resumed_run_is_not_checked_a_second_time(self):
        self.play([write(), test(), say("Done.")], task=self.WEAK)
        base = self.a.base
        self.play([write(), test(), say("Done.")], task=self.WEAK, base=base)
        self.assertEqual(self.checks_made(), [])


def rules(task):
    return callrules.required_calls(task, greenrun.named_functions(task))


def missing(task, **files):
    code = {name.replace("_", ".", 1): text for name, text in files.items()}
    return [(a, b) for a, b, _f in callrules.missing_calls(task, greenrun.named_functions(task), lambda: code)]


class CallRuleTests(unittest.TestCase):
    """S7: "A calls B" in the task, checked in the code. Silence is the right answer whenever the wording or the code is not plain."""

    def test_plain_wordings(self):
        for text, want in {
            "save(row) calls check(row).": [("save", "check")],
            "Add check(row). api.py save(row) calls load(path) then check and returns the row.": [("save", "load"), ("save", "check")],
            "Add check(row). Make save(row) call check.": [("save", "check")],
            "Keep save(rows,seen) calling check(rows), returning a list.": [("save", "check")],
            "save(row) in api.py must call check(row) and return the row.": [("save", "check")],
            "`save_row` must also call the function `check_row`.": [("save_row", "check_row")],
            "Add check(row) and load(p). save(row) must use load and check.": [("save", "load"), ("save", "check")],
            "save(row) uses `parseRow` for each line; see parseRow(text).": [("save", "parseRow")],
        }.items():
            with self.subTest(text=text):
                self.assertEqual(rules(text), want)

    def test_anything_less_plain_says_nothing(self):
        both = "There are save(row), check(row) and total(rows). "
        for text in ("save must not call check.", "save never calls check.", "Do not make save call check.", "save returns the row without calling check.",
                     "save calls check or total.", "save can call check.", "save currently calls check.", "The bug: save calls check twice.",
                     "When save calls check, it fails.", "save calls check. Remove check from the code path.", "save calls check\nInline check into save.",
                     "The save uses total prices.", "save uses total for the sum.", "save must use the total.", "save must use total, not floats.",
                     "Users call check.", "save calls the check endpoint.", "save calls checks.", "save calls support."):
            with self.subTest(text=text):
                self.assertEqual(rules(both + text), [])
        for text in ("save(row) calls check(row). Change it to call total(rows).", "save(row) calls check(row); call total(rows) instead.",
                     "save(row) calls check(row).\nReplace that with total(rows).", "save(row) calls check(row). Refactor it."):
            self.assertEqual(rules(text), [], text)  # may describe today's code
        self.assertEqual(rules("save calls check."), [])  # nothing says these are functions
        self.assertEqual(rules("```\nsave(row) calls check(row)\n```"), [])

    TASK = "save(row) calls check(row)."
    CHECK = "def check(row):\n    return row\n"

    def test_python_code(self):
        says = [("save", "check")]
        self.assertEqual(missing(self.TASK, a_py=self.CHECK + "\ndef save(row):\n    return row\n"), says)
        for body in ("    return check(row)\n", "    # check is done by the caller\n    return row\n"):  # a mention is enough
            self.assertEqual(missing(self.TASK, a_py=self.CHECK + "\ndef save(row):\n" + body), [])

    def test_code_that_reaches_it_another_way_says_nothing(self):
        plain = "def save(row):\n    return other(row)\n"
        for extra in ("def other(row):\n    return check(row)\n", "other = check\n", "from b import check as other\n", "other = partial(check, 1)\n",
                      "TABLE = {\n    'x': check,\n}\n"):
            with self.subTest(extra=extra):
                self.assertEqual(missing(self.TASK, a_py=plain + extra, b_py=self.CHECK), [])

    def test_code_that_cannot_be_read_with_confidence_says_nothing(self):
        save = "def save(row):\n    return row\n"
        self.assertEqual(missing(self.TASK, a_py=save), [])  # no check() at all: not this rule's business
        self.assertEqual(missing(self.TASK, a_py=save + self.CHECK, b_py=save), [])  # two of them
        self.assertEqual(missing(self.TASK, a_py=save + self.CHECK, b_py="def broken(:\n"), [])
        self.assertEqual(missing(self.TASK, a_go="func save() {}\nfunc check() {}\n"), [])
        self.assertEqual(missing(self.TASK, a_js="function save(r){return '}'}\nfunction check(r){return r}\n"), [])

    def test_javascript_code(self):
        check = "function check(r){return r}\r\n"
        says = [("save", "check")]
        for save in ("function save(r){\r\n  if(r){return 1}\r\n  return r;\r\n}\r\n", "const save = (r) => r;\r\n", "export async function save(r) {\r\n  return r\r\n}\r\n"):
            with self.subTest(save=save):
                self.assertEqual(missing(self.TASK, a_js=save + check), says)
                self.assertEqual(missing(self.TASK, a_js=check + save), says)
                self.assertEqual(missing(self.TASK, a_js=save, b_js=check), says)
        for save in ("function save(r){\n  if(r){return 1}\n  return check(r);\n}\n", "const save = (r) => check(r);\n", "const save = (r) =>\n  check(r);\n",
                     "function save(r){\nconst x = 1;\nreturn check(r);\n}\n"):
            with self.subTest(save=save):
                self.assertEqual(missing(self.TASK, a_js=save + check), [])

    def test_a_large_project_takes_no_time(self):
        py = "".join(f"def f{i}(x):\n    return f{i + 1}(x)\n\n" for i in range(3000)) + "def f3000(x):\n    return x\n\ndef save(row):\n    return f0(row)\n\n"
        js = "".join(f"function f{i}(x) {{\n  return f{i + 1}(x);\n}}\n" for i in range(3000)) + "function f3000(x) { return x; }\nfunction save(r) { return f0(r); }\n"
        for code in ({"a_py": py + self.CHECK}, {"a_js": js + "function check(r) { return r; }\n"}):
            t0 = time.monotonic()
            self.assertEqual(missing(self.TASK, **code), [("save", "check")])
            self.assertLess(time.monotonic() - t0, 5)

    def test_the_code_is_not_read_when_the_task_states_no_call(self):
        self.assertEqual(callrules.missing_calls("Add save(row).", ["save"], lambda: self.fail("read")), [])


class CallGapTests(GreenCase):
    RULE = TASK + "\n- total(xs) must call clean(xs)."
    TESTS = TEST + "\n\ndef test_clean():\n    from total import clean\n    assert clean([None]) == []\n"
    CLEAN = "\n\ndef clean(xs):\n    return [x for x in xs if x is not None]\n"
    GOOD = "def total(xs):\n    return round(sum(clean(xs)), 2)\n" + CLEAN

    def setUp(self):
        super().setUp()
        (self.root / "tests/test_total.py").write_text(self.TESTS)

    def backs(self):
        return [m["content"] for m in self.model.main[-1][0] if m["role"] == "user" and "requirements may be missing" in str(m["content"])]

    def test_it_goes_back_once_without_a_model_check(self):
        res = self.play([write(content=APP + self.CLEAN), test(), say("Done."), write(content=self.GOOD), test(), say("Fixed.")], task=self.RULE)
        self.assertEqual((res.status, res.final, self.checks_made()), ("done", "Fixed.", []))
        self.assertEqual(len(self.backs()), 1)
        self.assertIn("1. the task says total calls clean, but the code of total in total.py never mentions clean", self.backs()[0])
        self.assertEqual((self.value("outcome"), self.value("gaps"), self.value("changed_after")), ("sent back", "1", "1"))

    def test_a_model_that_leaves_the_code_is_not_asked_again(self):
        res = self.play([write(content=APP + self.CLEAN), test(), say("Done."), say("It stays.")], task=self.RULE)
        self.assertEqual((res.status, res.final, self.checks_made(), len(self.backs())), ("done", "It stays.", [], 1))
        self.assertEqual(self.value("uncalled"), "total -> clean")

    def test_code_that_makes_the_call_is_left_alone(self):
        res = self.play([write(content=self.GOOD), test(), say("Done.")], task=self.RULE)
        self.assertEqual((res.final, self.checks_made(), self.value("uncalled"), self.value("outcome")), ("Done.", [], "", ""))

    def test_it_joins_the_gaps_of_a_check_that_is_due(self):
        for checks, count in (([GAP], 2), (["ALL MET"], 1)):
            with self.subTest(checks=checks):
                self.play([write(content=APP + self.CLEAN), test(), say("Done."), write(content=self.GOOD), test(), say("Fixed.")], checks,
                          task=self.RULE + "\n- Add grand_total(rows).")
                self.assertEqual((self.checks_made(), len(self.backs()), self.value("gaps")), (["short"], 1, str(count)))

    def test_not_on_a_run_that_is_not_green_or_with_the_check_switched_off(self):
        self.play([write(content=APP + self.CLEAN), test(), *[say("Done.")] * 6], results=[FAIL] * 9, task=self.RULE)
        self.assertEqual((self.value("uncalled"), self.backs()), ("", []))
        run_tuning.save(self.home, run_tuning.RunTuning(finish_check=False))
        self.play([write(content=APP + self.CLEAN), test(), say("Done.")], task=self.RULE)
        self.assertEqual((self.backs(), self.value("outcome")), ([], "switched off in Settings"))


class NotGreenTests(GreenCase):
    """Anything short of a clean pass keeps the checks 2.1.3 made."""

    def assert_today(self, why):
        self.assertEqual(self.value("level"), "today", self.why)
        self.assertIn(why, self.why)

    def test_zero_tests_a_missing_count_and_a_background_start_are_not_a_pass(self):
        for out in ("exit code 0\nno tests ran in 0.01s", "exit code 0\nok", "started\n3 passed in 0.1s"):
            with self.subTest(out=out):
                self.play([write(), test(), *[say("Done.")] * 4], results=[out] * 9)
                self.assert_today("")
                self.assertIn("old", self.checks_made())

    def test_a_file_a_command_changed_after_the_pass(self):
        def patch(root):
            (root / "rates.json").write_text("{}")
            return "exit code 0\npatched"
        self.play([write(), test(), call("shell", command="python patch.py"), *[say("Done.")] * 4], results=[PASS, patch])
        self.assert_today("files changed after the tests")

    def test_edited_tests(self):
        self.play([write(), call("read_file", path="tests/test_total.py"), call("edit_file", path="tests/test_total.py", old_text="3.56", new_text="3.55"), test(), *[say("Done.")] * 4])
        self.assert_today("existing tests were edited")

    ADDED = [call("read_file", path="tests/test_total.py"),
             write("tests/test_total.py", TEST + "\n\ndef test_empty():\n    assert total([]) == 0\n")]

    def test_a_test_added_to_an_existing_file(self):
        self.play([write(), *self.ADDED, test(), say("Done.")])
        self.assertEqual((self.value("green"), self.value("level")), ("True", "none"), self.why)
        base = self.a.base
        self.assertTrue(base["ran"])
        (self.root / "tests/test_total.py").write_text(TEST)
        self.play([write(), *self.ADDED, test(), *[say("Done.")] * 6], base=base)
        self.assert_today("existing tests were edited")  # what the run before it did to the tests is not known line by line

    def test_a_run_without_an_answer_still_counts_as_the_first_one(self):
        with self.assertRaises(AssertionError):  # no audit row: it never answered on changed files
            self.play([say("Which file do you mean?")])
        self.assertTrue(self.a.base["ran"])
        self.assertTrue(headless.pack_base(self.a)["ran"])
        headless.apply_base(self.a, headless.pack_base(self.a))
        self.assertTrue(self.a.base["ran"])

    def test_tests_edited_before_an_automatic_resume(self):
        self.play([write(), test(), say("Done.")], is_job=True)
        base = self.a.base
        self.assertTrue(base["finish_checked"])
        (self.root / "tests/test_total.py").write_text(TEST.replace("3.56", "3.5600"))
        self.play([write(), test(), *[say("Done.")] * 6], base=base, is_job=True)
        self.assert_today("existing tests were edited")
        self.assertIn("old", self.checks_made())  # it was checked before, but that was another state of the work

    def test_a_changed_file_of_expected_results(self):
        (self.root / "tests/expected.json").write_text("1")
        (self.root / "ui").mkdir()
        (self.root / "ui/page.snap").write_text("1")

        def accept(root):
            (root / "ui/page.snap").write_text("22")
            return PASS
        for calls, results in (([write("tests/expected.json", "22"), test()], None), ([call("shell", command="npx jest -u")], [accept])):
            with self.subTest(results=results):
                read = [call("read_file", path="tests/expected.json")]
                self.play([write(), *read, *calls, *[say("Done.")] * 6], results=results)
                self.assert_today("existing tests were edited")

    def test_a_project_too_large_for_a_snapshot(self):
        (self.root / "tests/expected.json").write_text("1")
        large, end = {"sha": "", "snap": None}, [test(), *[say("Done.")] * 6]
        self.play([write(), *self.ADDED, write("tests/test_more.py", "def test_more():\n    assert True\n"), *end], base=dict(large))
        self.assertEqual(self.value("green"), "True", self.why)
        self.play([write(), call("read_file", path="tests/expected.json"), write("tests/expected.json", "22"), *end], base=dict(large))
        self.assert_today("existing tests were edited")

    def test_expected_results_changed_in_the_command_that_runs_the_tests(self):
        (self.root / "tests/expected.json").write_text("1")

        def fix(root):
            (root / "tests/expected.json").write_text("22")
            return PASS
        self.play([write(), call("shell", command="python fix_expected.py && python -m pytest -q"), *[say("Done.")] * 6], results=[fix])
        self.assert_today("existing tests were edited")
        for command, tests in (("cd app && python -m pytest -q 2>&1 | tail -5", True), ("npx jest", True), ("python fix_expected.py && pytest", False),
                               ("python fix_expected.py & pytest", False), ("pytest -q > tests/expected.txt", False), ("pytest -q 2>/dev/null", True),
                               ("python fix_expected.py tests/test_total.py", False), ("python tests/test_total.py", True), ("python test_total.py", True),
                               ("CI=1 npm run test", True), ("python -m unittest tests.test_total", True), ("cargo test", True), ("npx fix tests/test_a.js", False)):
            self.assertEqual(growth.only_tests(command), tests, command)

    def test_what_a_test_run_writes_for_itself_does_not_count(self):
        (self.root / "tests/report.xml").write_text("old")

        def run(root):
            (root / "tests/report.xml").write_text("new report")
            return PASS
        self.play([write(), test(), say("Done.")], results=[run])
        self.assertEqual(self.value("level"), "none", self.why)

    def test_another_suite_ran_only_before_the_last_change(self):
        def patch(root):
            (root / "rates.json").write_text("{}")
            return "exit code 0\npatched"
        script = [write(), test(), call("shell", command="python patch.py"), call("shell", command="npm test")]
        self.play([*script, test(), say("Done.")], results=[PASS, patch, PASS, PASS])
        self.assertEqual(self.value("level"), "none", self.why)
        judge = self.a._judge
        judge._chg_at, judge._suite_at, judge._rerun_at = {"rates.json": 2}, {"python": 1, "node": 2}, {}
        self.assertEqual(judge.changed_after_last_test(), ["rates.json"])
        judge.harness_ran(RUN)  # the older suite, run again by the harness
        self.assertEqual(judge.changed_after_last_test(), [])
        judge._suite_at = {"python": 1}  # the model never tested the change itself
        self.assertEqual((judge.changed_after_last_test(), judge.changed_after_last_test(reruns=True)), (["rates.json"], []))

    def test_the_kind_of_a_suite(self):
        for command, kinds in (("CI=1 npm test", {"node"}), ("env CI=1 X='a b' npx jest", {"node"}), ("python -m pytest -q", {"python"}),
                               ("PYTHONPATH=. pytest && npm test", {"python", "node"})):
            self.assertEqual(growth.suites(command), kinds, command)

    def test_another_suite_is_still_failing(self):
        self.play([call("shell", command="python -c \"open('total.py','w')\""), call("shell", command="npm test"), test(),
                   *[say("Done.")] * 4], results=[lambda r: (r / "total.py").write_text(APP) and "exit code 0\nok", FAIL, PASS])
        self.assert_today("another test command is not passing")

    def test_a_run_that_changed_nothing_is_not_judged(self):
        with self.assertRaises(AssertionError):
            self.play([test(), say("All pass.")])
        self.assertEqual(self.checks_made(), [])


class PlanTests(GreenCase):
    def test_open_steps_are_ticked_instead_of_sent_back(self):
        res = self.play([plan_set("write total.py", "run python -m pytest", "report"), write(), test(), say("Done.")])
        self.assertEqual((res.final, self.a._tracker.plan.done), ("Done.", [True, True, True]))
        self.assertTrue(any(r["args"].get("decision") == "done_by_harness" for r in self.gate_rows()))
        (messages, tools), = self.model.about_steps
        last, last_tools = self.model.main[-1]
        self.assertEqual((messages[:len(last)], tools), (last, last_tools))  # the engine's cached prompt is extended
        self.assertIn("still open:\n1. write total.py\nIs each", messages[-1]["content"])  # only the step with work of its own
        self.assertEqual((self.checks_made(), self.value("step_asks")), ([], "1"))

    WORK = plan_set("write total.py", "add the export command", "run the tests", "report")

    def test_an_answer_in_the_middle_of_the_work_does_not_end_the_run(self):
        for text in ("Step 1 is finished, next I will add the export command", "Step 1 is finished.", "Finished step 1. All 3 tests pass.",
                     "I\u2019ve added total(xs). The tests pass. I\u2019ll add the export command now.", "I added total(xs) and the tests pass.",
                     "Done with total.py. Let me add the export command.", "Step 1: done. All 3 tests pass. Moving to step 2.",
                     "Done with total.py, all 3 tests pass. Now adding the export command."):
            with self.subTest(text=text):
                self.play([self.WORK, write(), test(), *[say(text)] * 6], steps=["NOT DONE: 2"] * 2)
                self.assertTrue(self.a._tracker.plan.done[0])
                self.assertEqual(self.a._tracker.plan.done[1:], [False] * 3)
                self.assertGreater(len(self.model.main), 4)  # it was sent back
                self.assertIn("2. add the export command", self.model.main[4][0][-1]["content"])
                self.assertEqual(len(self.model.about_steps), 1)  # nothing changed since step 2 came next, so there is nothing to ask

    def test_an_answer_other_than_the_two_offered_closes_nothing(self):
        for reply in ("Yes, all of them.", "ALL DONE, except step 2", "NOT DONE", "NOT DONE: 7", "NOT DONE: the export", "", call("shell", command="echo no")):
            with self.subTest(reply=str(reply)[:20]):
                self.play([self.WORK, write(), test(), *[say("Done.")] * 6], steps=[reply] * 2)
                self.assertEqual((self.a._tracker.plan.done, self.shells), ([False] * 4, [RUN]))
                self.assertEqual((len(self.model.about_steps), self.value("step_asks")), (2, "2"))  # at most twice in a run
                self.assertGreater(len(self.model.main), 5)  # it answered a third time
        for reply in ("ALL DONE.", "**ALL DONE**", "All done.", "ALL DONE!", '{"final": "ALL DONE"}'):
            with self.subTest(reply=reply):
                self.play([self.WORK, write(), test(), say("Done.")], steps=[reply])
                self.assertEqual(self.a._tracker.plan.done, [True] * 4)

    def test_an_ordinary_closing_summary_costs_no_extra_call(self):
        told = "I added total(xs) to total.py. It skips None values and rounds to 2 decimals. All 3 tests pass."
        steps = plan_set("write total.py", "run the tests and fix any failures", "summarize the result")
        for script in ([steps, write(), test(), say(told)],
                       [steps, write(), plan_done(1), test(), say("total(xs) skips None values and rounds to 2 decimals. All 3 tests pass.")],
                       [self.WORK, write(), write("export.py", "x = 1\n"), test(), say("Implementation complete.")]):
            with self.subTest(text=script[-1].text):
                res = self.play(script)
                self.assertLessEqual(len(self.model.about_steps), 1)
                self.assertEqual((res.status, res.final, all(self.a._tracker.plan.done)), ("done", script[-1].text, True))

    def test_a_step_the_gate_would_refuse_stays_open(self):
        self.play([plan_set("write total.py", "add an export command"), write(), test(), plan_done(1), *[say("Done.")] * 6])
        self.assertEqual(self.a._tracker.plan.done, [True, False])  # no file changed since it opened
        self.assertEqual(self.model.about_steps, [])

    def test_steps_that_only_report_or_run_the_tests_need_no_question(self):
        self.play([plan_set("write total.py", "run the tests", "verify the tests pass", "report"), write(), plan_done(1), test(), say("The total works.")])
        self.assertEqual((self.a._tracker.plan.done, self.model.about_steps), ([True] * 4, []))
        self.play([plan_set("write total.py", "verify the output", "report"), write(), plan_done(1), test(), *[say("Next I verify the output.")] * 6],
                  steps=["NOT DONE: 2"] * 2)
        self.assertEqual(self.a._tracker.plan.done, [True, False, False])
        self.assertIn("still open:\n2. verify the output\nIs each", self.model.about_steps[0][0][-1]["content"])

    def test_which_steps_only_wrap_up(self):
        for step in ("report", "Run the tests", "run python -m pytest", "Run the tests and fix any failures", "Verify the tests pass", "3. Final check", "Report the test results"):
            self.assertTrue(greenrun.wraps_up(step), step)
        for step in ("add a report command", "write total.py", "Run the migration", "Test and update the docs", "handle empty rows", "Validate the input rows", "Finish the parser",
                     "Finalize the export format", "Check for None values", "Wrap total() in a cache", "Test the edge cases", "Run the migration and report",
                     "Describe the API in README.md", "Verify the output", "Confirm it works", "check for duplicate results and skip them"):
            self.assertFalse(greenrun.wraps_up(step), step)

    def test_a_step_that_names_a_missing_or_untouched_file_stays_open(self):
        (self.root / "config.json").write_text("{}")
        res = self.play([plan_set("write total.py", "write notes.txt", "update config.json"), write(), test(), *[say("Done.")] * 6])
        self.assertEqual(self.a._tracker.plan.done, [True, False, False])
        self.assertIn("still open:\n1. write total.py\nIs each", self.model.about_steps[0][0][-1]["content"])
        held = [m["content"] for m in self.model.main[-1][0] if m["role"] == "user" and "these plan steps are not done" in m["content"]]
        self.assertIn("2. write notes.txt\n3. update config.json", held[0])
        self.assertNotIn("1. write total.py", held[0].split("\n\n")[0])
        self.assertTrue(res.final)

    def test_nothing_is_ticked_when_the_tests_did_not_pass(self):
        self.play([plan_set("write total.py", "run the tests"), write(), test(), *[say("Done.")] * 6], results=[FAIL] * 9)
        self.assertEqual(self.a._tracker.plan.done, [False, False])


class NameTests(GreenCase):
    def test_functions_and_files_the_task_names(self):
        text = "Fix `parse_row` and split(line) in lib/rows.py; print(x) the file(s). Keep `ok` and the parseAll method; see `rows.dump_all`."
        self.assertEqual(sorted(greenrun.named_functions(text)), ["dump_all", "parse_row", "split"])
        self.assertEqual(greenrun.named_files("Fix lib/rows.py, then run `node test.js`. e.g. see v1.2"), ["lib/rows.py", "test.js"])

    def test_the_tests_a_command_ran(self):
        (self.root / "check_cases.py").write_text("import rows\n")
        text, named = greenrun.test_sources(self.root, ["python check_cases.py"])
        self.assertEqual((text.strip(), named), ("import rows", {"check_cases.py"}))
        self.assertIn("test_total", greenrun.test_sources(self.root, [RUN])[0])
        (self.root / "package.json").write_text('{"scripts": {"test": "node test.js"}}')
        (self.root / "test.js").write_text("require('./index')\n")
        self.assertEqual(greenrun.test_sources(self.root, ["npm test"])[1], {"test.js"})

    def test_a_file_name_in_the_tests_is_not_a_test_of_the_function(self):
        (self.root / "tests/test_total.py").write_text(TEST + "FILES = ['total.py', 'merge.js']\n")
        self.play([write(), test(), say("Done.")], task=TASK + " Add merge(rows).")
        self.assertEqual((self.value("signs"), self.value("untested")), ("weak tests", "merge"))

    def test_a_file_the_run_only_read_is_not_a_weak_test(self):
        (self.root / "SPEC.md").write_text("rules")
        self.play([call("read_file", path="SPEC.md"), write(), test(), say("Done.")], task="Follow SPEC.md and write total.py. Run the tests.")
        self.assertEqual(self.value("signs"), "")


class StepLimitTests(GreenCase):
    def test_an_answer_at_the_step_limit_is_accepted_without_a_check(self):
        res = self.play([write(), test(), say("Done.")], max_steps=3, extend_budget=False, is_job=True)
        self.assertEqual((res.final, self.checks_made()), ("Done.", []))


def reads(path):
    return lambda n, args: n == "read_file" and args.get("path") == path


def runs(word):
    return lambda n, args: n == "shell" and word in args["command"]


class CleanCloseTests(GreenCase):
    """S3: finished, tested work is not thrown away because the model then kept asking for a call it cannot have."""

    HIDDEN = call("read_file", path="tests/hidden.py")

    def test_a_refused_repeat_after_the_tests_passed_ends_with_the_closing_message(self):
        for status in ("denied", "declined"):
            with self.subTest(status=status):
                self.events.clear()
                res = self.play([plan_set("write total.py", "run the tests", "report the result"), write(), plan_done(1), test(), plan_done(2),
                                 self.HIDDEN, self.HIDDEN],
                                ["total.py is written and its 3 tests pass."], refuse=(reads("tests/hidden.py"), status))
                self.assertEqual((res.status, self.checks_made()), ("done", ["close"]))
                self.assertTrue(res.final.startswith("total.py is written and its 3 tests pass."))
                self.assertIn("Refused in this run, so not done: `read_file tests/hidden.py`.", res.final)
                messages, tools, cap = self.model.asked[0]
                self.assertEqual((tools, cap), (None, greenrun.SHORT_THINK))
                self.assertIn("- read_file tests/hidden.py", messages[-1]["content"])
                self.assertEqual([d["detail"] for k, d in self.events if k == "loop"], ["refused"])  # the stop still shows
                self.assertEqual((self.value("closed"), self.a._tracker.plan.done), ("yes", [True] * 3))

    def test_a_repeated_call_that_was_not_refused(self):
        look = call("read_file", path="total.py")
        res = self.play([write(), test(), *[look] * 4], ["Done and tested."])
        self.assertEqual((res.status, res.final), ("done", "Done and tested."))
        self.assertNotIn("refused", self.model.asked[0][0][-1]["content"])

    def test_the_file_the_tests_ran_may_be_refused_as_a_read(self):
        look = call("read_file", path="test_cases.py")
        probe = call("shell", command="node -e \"console.log(total([1, null]), 'skip None values')\"")
        res = self.play([write(), call("shell", command="python test_cases.py"), probe, look, look], ["Done."],
                        task=TASK + " Run python test_cases.py after editing.",
                        refuse=(lambda n, a: reads("test_cases.py")(n, a) or runs("node -e")(n, a), "denied"))
        self.assertEqual(res.status, "done")
        self.assertIn("node -e", res.final)

    def test_a_look_at_files_the_run_already_knows_is_not_something_asked_for(self):
        known, task = {"data.js", "logic.js"}, "Fix data.js and logic.js, delete old.txt and commit."
        def asked(command, seen=known):
            return greenrun.asked_for(task, [("shell", {"command": command})], (), seen)
        self.assertFalse(asked("python -c \"from pathlib import Path; [print(Path(f).read_bytes()) for f in ['data.js','logic.js']]\""))
        self.assertFalse(asked("node -e \"const f=x=>x; console.log(require('fs').readFileSync('data.js'))\""))
        self.assertFalse(asked("cat data.js"))
        self.assertTrue(asked("cat data.js", ()))
        self.assertTrue(asked("cat a.txt > data.js"))
        self.assertTrue(asked("python -c \"import os; os.remove('old.txt')\"", {"old.txt"}))
        self.assertTrue(asked("rm old.txt", {"old.txt"}))
        for text, code in (("remove the old_data folder", "import shutil; shutil.rmtree('old_data')"), ("purge the rates", "import shop; shop.purge_rates()")):
            self.assertTrue(greenrun.asked_for(text, [("shell", {"command": f'python -c "{code}"'})]), code)
        self.assertTrue(asked("git commit -am x"))

    def assert_still_a_loop(self, res, asked=()):
        self.assertEqual((res.status, self.checks_made()), ("loop", list(asked)))
        self.assertTrue(res.final.startswith("stopped: "), res.final)

    def test_something_the_task_asked_for_was_refused(self):
        for asks, command in (("Then commit it.", "git commit -am total"), ("Delete old.txt.", "Remove-Item old.txt"),
                              ("Publish the package.", "npm publish"), ("Delete old.txt.", "python -c \"import os; os.remove('old.txt')\"")):
            with self.subTest(command=command):
                bad = call("shell", command=command)
                self.assert_still_a_loop(self.play([write(), test(), bad, bad], task=TASK + " " + asks, refuse=(runs(command), "declined")))
                self.assertIn("asked for", self.value("closed"))

    def test_an_earlier_refusal_of_something_asked_for_counts_too(self):
        push = call("shell", command="git push")
        self.assert_still_a_loop(self.play([write(), test(), push, self.HIDDEN, self.HIDDEN], task=TASK + " Then push.",
                                           refuse=(lambda n, a: runs("git push")(n, a) or reads("tests/hidden.py")(n, a), "denied")))

    def test_an_open_step_keeps_the_stop(self):
        self.assert_still_a_loop(self.play([plan_set("write total.py", "add an export command"), write(), plan_done(1), test(), self.HIDDEN, self.HIDDEN],
                                           refuse=(reads("tests/hidden.py"), "denied")))
        self.assertEqual((self.value("closed"), self.a._tracker.plan.done), ("no: work is still open", [True, False]))

    def test_a_check_that_is_owed_comes_first(self):
        script, refuse = [write(), test(), self.HIDDEN, self.HIDDEN], (reads("tests/hidden.py"), "denied")
        weak = TASK + "\n- Add grand_total(rows)."
        res = self.play(script, ["ALL MET", "It is written and tested."], task=weak, refuse=refuse)
        self.assertEqual((res.status, self.checks_made()), ("done", ["short", "close"]))
        self.assertIn("ALL MET", str(self.model.asked[1][0][-2]["content"]))
        res = self.play(script, [GAP], task=weak, refuse=refuse)
        self.assert_still_a_loop(res, ["short"])
        self.assertIn("return 0 for an empty list", res.final)
        self.assert_still_a_loop(self.play(script, ["I would look at it again."], task=weak, refuse=refuse), ["short"])
        self.assert_still_a_loop(self.play(script, [GAP], is_job=True, last_milestone=True, refuse=refuse), ["full"])

    def test_a_loop_after_a_send_back(self):
        refuse, weak = (reads("tests/hidden.py"), "denied"), TASK + "\n- Add grand_total(rows)."
        res = self.play([write(), test(), say("Done."), self.HIDDEN, self.HIDDEN], [GAP], task=weak, refuse=refuse)
        self.assert_still_a_loop(res, ["short"])
        self.assertIn("return 0 for an empty list", res.final)
        self.assertEqual(self.value("closed"), "no: the model was sent back with these gaps")
        edit = write(content=APP + "# empty\n")
        for more in ([edit, test()], [edit]):  # changed and tested, changed and not green
            res = self.play([write(), test(), say("Done."), *more, self.HIDDEN, self.HIDDEN], [GAP], task=weak, refuse=refuse)
            self.assert_still_a_loop(res, ["short"])
            self.assertIn("return 0 for an empty list", res.final)

    def test_a_check_whose_gaps_were_all_dropped_is_not_clean(self):
        res = self.play([write(), test(), self.HIDDEN, self.HIDDEN], ['GAP: "It must raise ValueError for text" | CHECK: total("a") raises'],
                        task=TASK + "\n- Add grand_total(rows).", refuse=(reads("tests/hidden.py"), "denied"))
        self.assert_still_a_loop(res, ["short"])
        self.assertNotIn("ValueError", res.final)

    def test_a_plan_step_for_the_refused_action_stays_open(self):
        push = call("shell", command="git push")
        self.assert_still_a_loop(self.play([plan_set("write total.py", "push the branch"), write(), test(), push, push], refuse=(runs("git push"), "denied")))
        self.assertEqual(self.a._tracker.plan.done, [False, False])

    def test_a_normal_answer_does_not_tick_the_refused_step_either(self):
        push = call("shell", command="git push")
        self.play([plan_set("write total.py", "push the branch"), write(), test(), push, *[say("Done.")] * 6], refuse=(runs("git push"), "denied"))
        self.assertEqual(self.a._tracker.plan.done, [True, False])

    def test_a_refusal_before_an_automatic_resume_still_counts(self):
        push = call("shell", command="git push")
        self.play([write(), test(), push, say("Done.")], refuse=(runs("git push"), "denied"))
        base = self.a.base
        self.play([plan_set("write total.py", "push the branch"), write(), test(), *[say("Done.")] * 6], base=base)
        self.assertEqual(self.a._tracker.plan.done, [False, False])

    def test_not_green(self):
        res = self.play([write(), test(), self.HIDDEN, self.HIDDEN], results=[FAIL], refuse=(reads("tests/hidden.py"), "denied"))
        self.assert_still_a_loop(res)
        res = self.play([write(), test(), write(content=APP + "# more\n"), self.HIDDEN, self.HIDDEN], refuse=(reads("tests/hidden.py"), "denied"))
        self.assert_still_a_loop(res)

    def test_no_usable_closing_message(self):
        for reply in ("", "NOT DONE", call("shell", command="echo no"), '```json\n{"tool": "shell", "args": {"command": "echo no"}}\n```'):
            with self.subTest(reply=str(reply)[:20]):
                res = self.play([write(), test(), self.HIDDEN, self.HIDDEN], [reply], refuse=(reads("tests/hidden.py"), "denied"))
                self.assert_still_a_loop(res, ["close"])
                self.assertEqual(self.shells, [RUN])

    def test_a_secret_in_a_refused_command_is_not_repeated(self):
        said = greenrun.call_words("shell", {"command": "curl https://bob:hunter2pass@example.com/x"})
        self.assertNotIn("hunter2pass", said)
