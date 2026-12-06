"""Build 89: one line when the model keeps looking at one file (trigami/readnudge.py).

Pure tests of the parser and the rule, then the real Agent and Tracker with a scripted model and a stub shell (the pattern of
test_build88_help.py). No network, no real model, no real home folder.
"""

from __future__ import annotations

import unittest

from trigami.readnudge import NOTE_AGAIN, NOTE_MANY, ReadNudge, shell_look

from .gate_helpers import call, say
from .test_b85_stuck import Model, Stuck, seen

PS = r"Get-Content minisql\executor.py | Select-Object -Skip 99 -First 50"


class Parse(unittest.TestCase):
    def test_shell_slice_forms(self):
        cases = [
            (PS, ("minisql\\executor.py", (100, 149))),
            (r"Get-Content -Path minisql\executor.py -TotalCount 40", ("minisql\\executor.py", (1, 40))),
            (r"gc .\executor.py -Tail 30", (".\\executor.py", None)),
            ("type executor.py", ("executor.py", None)),
            ("cat minisql/executor.py | head -n 60", ("minisql/executor.py", (1, 60))),
            ("sed -n '120,180p' minisql/executor.py", ("minisql/executor.py", (120, 180))),
            ("head -20 executor.py", ("executor.py", (1, 20))),
            ("tail -n 20 executor.py", ("executor.py", None)),
            (r"Select-String -Pattern 'def ' -Path executor.py", ("executor.py", None)),
            ("grep -n 'def ' minisql/executor.py", ("minisql/executor.py", None)),
            ("python -c \"print(''.join(open('minisql/executor.py').readlines()[100:150]))\"", ("minisql/executor.py", (101, 150))),
            ("python -c \"l=open('executor.py').read().splitlines(); print('\\n'.join(l[10:30]))\"", ("executor.py", (11, 30))),
            ("python .scratch/show.py minisql/executor.py 200 260", ("minisql/executor.py", (200, 260))),
            ("powershell -Command \"Get-Content executor.py | Select-Object -First 10\"", ("executor.py", (1, 10))),
        ]
        for cmd, want in cases:
            self.assertEqual(shell_look(cmd), want, cmd)

    def test_interpreter_options_before_dash_c(self):
        body = "print(''.join(open('minisql/executor.py').readlines()[100:150]))"
        for pre in ["python -X utf8 -c", "python -I -c", "py -3 -c", "python3 -u -c", "python -X utf8 -u -c", "python -W ignore -c"]:
            self.assertEqual(shell_look(f'{pre} "{body}"'), ("minisql/executor.py", (101, 150)), pre)
        self.assertIsNone(shell_look('python -X utf8 -c "print(1+1)"'))
        self.assertIsNone(shell_look("python -X utf8 grade.py 500"))

    def test_statements_split_at_lf_and_crlf_but_not_inside_quotes(self):
        from trigami.readnudge import _statements
        self.assertEqual(_statements("a\r\nb\nc"), ["a", "b", "c"])
        self.assertEqual(_statements('python -c "x\ny" && b'), ['python -c "x\ny"', 'b'])

    def test_commands_that_are_not_a_look(self):
        for cmd in ["python -m pytest tests -q", "python grade.py 500", "Get-Content executor.py | Set-Content copy.py", "cat a.py > b.py",
                    "python -c \"open('executor.py','w').write('x')\"", "sed -i 's/a/b/' executor.py", "Select-String -Pattern x -Path src\\*.py",
                    "python -c \"print(1+1)\"", "ls", "git diff executor.py"]:
            self.assertIsNone(shell_look(cmd), cmd)


def read(n, step, path="executor.py", a=None, b=None, text="x"):
    args = {"path": path}
    if a is not None:
        args["start_line"], args["end_line"] = a, b
        text = f"{path}: lines {a}-{b} of 900\n" + text
    return n.observe(step, "read_file", args, text)


def sl(n, step, cmd=PS, text="code"):
    return n.observe(step, "shell", {"command": cmd}, text)


class Rule(unittest.TestCase):
    def test_fires_on_the_sixth_look_in_ten_steps_not_the_fifth(self):
        n = ReadNudge()
        out = [sl(n, s, f"Get-Content executor.py -Tail {s * 9}") for s in range(1, 6)]
        self.assertEqual(out, [""] * 5)
        self.assertEqual(read(n, 6, "minisql/executor.py", 1, 5), NOTE_MANY.format(f="minisql/executor.py"))

    def test_mixed_read_file_and_shell_count_together(self):
        n = ReadNudge()
        got = [read(n, 1, a=1, b=40), sl(n, 2, "sed -n '300,320p' executor.py"), read(n, 3, a=500, b=520), sl(n, 4, "type executor.py"),
               read(n, 5, a=700, b=720), sl(n, 6, "head -3 executor.py")]
        self.assertEqual([bool(x) for x in got], [False] * 5 + [True])

    def test_not_when_spread_out(self):
        n = ReadNudge()
        for s in (1, 5, 10, 15, 20, 25, 30, 35):
            self.assertEqual(read(n, s, a=s * 10, b=s * 10 + 5), "")

    def test_the_window_is_the_last_ten_steps(self):
        for step, fires in ((10, True), (11, False)):
            n = ReadNudge()
            for s in (1, 2, 3, 4, 5):
                sl(n, s, f"Get-Content executor.py -Tail {s}")
            self.assertEqual(bool(sl(n, step, "type executor.py")), fires, step)

    def test_other_files_do_not_add_up_and_failed_calls_do_not_count(self):
        n = ReadNudge()
        for s in range(1, 8):
            self.assertEqual(sl(n, s, f"type f{s}.py"), "")
        n = ReadNudge()
        for s in range(1, 9):
            self.assertEqual(n.observe(s, "read_file", {"path": "executor.py"}, "error: not a file"), "")

    def test_again_fires_on_an_overlapping_reread_still_above(self):
        n = ReadNudge()
        self.assertEqual(read(n, 1, a=100, b=200), "")
        self.assertEqual(read(n, 20, a=120, b=150), NOTE_AGAIN.format(f="executor.py", a=120, b=150))

    def test_again_across_shell_and_read_and_merged_regions(self):
        n = ReadNudge()
        sl(n, 1, "sed -n '1,100p' executor.py")
        read(n, 30, "tmp.py", 1, 2)
        self.assertEqual(read(n, 60, a=50, b=90), NOTE_AGAIN.format(f="executor.py", a=50, b=90))

    def test_not_again_when_the_region_is_not_fully_above(self):
        n = ReadNudge()
        read(n, 1, a=100, b=200)
        self.assertEqual(read(n, 20, a=150, b=250), "")

    def test_not_again_after_a_compaction(self):
        n = ReadNudge()
        read(n, 1, a=100, b=200)
        n.forget_context()
        self.assertEqual(read(n, 20, a=120, b=150), "")

    def test_not_again_after_the_file_changed(self):
        for tool, args in [("write_file", {"path": "minisql/executor.py", "content": "x"}), ("edit_file", {"path": "executor.py", "old_text": "a", "new_text": "b"})]:
            n = ReadNudge()
            read(n, 1, a=100, b=200)
            n.observe(2, tool, args, "ok")
            self.assertEqual(read(n, 3, a=120, b=150), "", tool)
        n = ReadNudge()  # a scratch script may patch any file
        read(n, 1, a=100, b=200)
        n.observe(2, "shell", {"command": "python .scratch/p12.py"}, "exit code 0")
        self.assertEqual(read(n, 3, a=120, b=150), "")
        n = ReadNudge()  # a test run changes nothing
        read(n, 1, a=100, b=200)
        n.observe(2, "shell", {"command": "python -m pytest tests -q"}, "exit code 0")
        self.assertNotEqual(read(n, 3, a=120, b=150), "")

    def test_a_whole_file_read_covers_a_later_range_unless_it_was_cut(self):
        n = ReadNudge()
        n.observe(1, "read_file", {"path": "a.py"}, "\n".join("x" * 5 for _ in range(50)))
        self.assertNotEqual(read(n, 2, "a.py", 10, 20), "")
        n = ReadNudge()
        n.observe(1, "read_file", {"path": "a.py"}, "x\n" * 50 + "\n[file truncated at 100 bytes]")
        self.assertEqual(read(n, 2, "a.py", 10, 20), "")

    def test_caps_once_per_file_and_three_per_run(self):
        n = ReadNudge()
        first = [read(n, s, "a.py", s, s + 1) for s in range(1, 9)]
        self.assertEqual(sum(bool(x) for x in first), 1)  # once for a.py
        more = 0
        for f in "bcde":
            for s in range(100, 107):
                more += bool(read(n, s, f + ".py", s, s + 1))
        self.assertEqual(more, 2)  # the run total is three, one already spent on a.py
        self.assertEqual(n.notes, 3)

    def test_only_one_already_above_note_per_run_so_the_burst_note_keeps_room(self):
        n = ReadNudge()
        got = []
        for i, f in enumerate("abc"):  # three files each read twice: only the first "already above" note is said
            got.append(read(n, 1 + 2 * i, f + ".py", 1, 50))
            got.append(read(n, 2 + 2 * i, f + ".py", 10, 20))
        self.assertEqual([bool(x) for x in got], [False, True, False, False, False, False])
        self.assertIn("already above", got[1])
        burst = [read(n, s, "z.py", s, s + 1) for s in range(20, 26)]
        self.assertIn("several times", burst[-1])
        self.assertEqual(n.notes, 2)

    def test_say_false_keeps_the_budget(self):
        n = ReadNudge()
        for s in range(1, 6):
            read(n, s, a=s * 10, b=s * 10 + 1)
        self.assertEqual(n.observe(6, "read_file", {"path": "executor.py", "start_line": 90, "end_line": 91}, "x", say=False), "")
        self.assertNotEqual(read(n, 7, a=200, b=201), "")

    def test_the_file_name_in_the_note_is_clean(self):
        n = ReadNudge()
        out = [n.observe(s, "read_file", {"path": "ev\x1bil.py"}, "x") for s in range(1, 3)][-1]
        self.assertIn("ev il.py", out)
        self.assertNotIn("\x1b", out)


class ThroughTracker(Stuck):
    def _run(self, rule):
        model = Model(rule)
        agent = self.build(model)
        self.shell_result = lambda k: "exit code 0\nsome code"
        self.run_agent(agent)
        return model

    def test_the_note_reaches_the_model_once_on_the_sixth_look(self):
        def rule(messages, n):
            if n <= 8:
                return call("shell", command=f"Get-Content btree.py | Select-Object -Skip {n * 40} -First 30")
            return say("done")
        model = self._run(rule)
        first = next(i for i, c in enumerate(model.calls, 1) if seen(c, "you have looked at btree.py several times"))
        self.assertEqual(first, 7, "the 6th look is model call 6; the model sees the note on call 7")
        self.assertEqual(sum(1 for m in model.calls[-1] if "several times" in str(m.get("content"))), 1)

    def test_an_overlapping_reread_gets_the_already_above_note(self):
        (self.root / "btree.py").write_text("".join(f"V{i} = {i}\n" for i in range(40)))
        ranges = {1: (1, 30), 2: (5, 12)}

        def rule(messages, n):
            if n in ranges:
                return call("read_file", path="btree.py", start_line=ranges[n][0], end_line=ranges[n][1])
            return say("done")
        model = self._run(rule)
        self.assertTrue(any(seen(c, "btree.py lines 5-12 are already above") for c in model.calls))

    def test_normal_steps_have_no_note(self):
        def rule(messages, n):
            if n <= 5:
                return call("shell", command=f"Get-Content btree.py | Select-Object -Skip {n * 40} -First 30")
            return say("done")
        model = self._run(rule)
        self.assertFalse(any(seen(c, "Harness note: you have looked at") for c in model.calls))
