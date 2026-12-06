"""Build 95 (fix 2): an automatic resume's checks judge the work against what the person asked, not against the app's own resume text.

The case behind it: LogSift 1 resumed with "All 5 plan steps are done. Report the result in plain words, then stop." plus the files note;
the finish check took those sentences for the request and printed them under "Not verified:". Scripted fake models only; nothing here
touches the real settings, Credential Manager or home folder.
"""
import time
import unittest
from pathlib import Path

from trigami.ui.runner import Runner

from .gate_helpers import call, say
from .test_build58 import BUDGET, make_runner
from .test_build74_finish_check import PYTEST_OK, FcCase, FcModel

ROOT = Path(__file__).resolve().parent.parent
ORIGINAL = "Add a total function and test it"
HARNESS = ("All 3 plan steps are done. Report the result in plain words, then stop.", "Check the workspace first",
           "Do not rewrite files that already work", "For a long file, write the first part", "append=true")


def passing(cmd):
    return PYTEST_OK.format(names="tests/test_app.py::test_total_adds_up PASSED", n=1)


def resume_text():
    r = Runner.__new__(Runner)
    r._task_files = ["app.py", "tests/test_app.py"]
    return "All 3 plan steps are done. Report the result in plain words, then stop." + r._files_note()


def sent_to_check(model):
    return "\n".join(str(m.get("content")) for m in model.fc_calls[0])


def pytest_id(msgs):
    text = "\n".join(str(m.get("content")) for m in msgs if m.get("role") == "user")
    for ln in text.splitlines():
        if "python -m pytest -q" in ln and ln.startswith("E"):
            return ln.split(" ", 1)[0]
    return "E99"


class ResumeRequestTests(FcCase):
    def test_the_check_reads_the_original_request_and_the_final_has_no_resume_sentence(self):
        model = FcModel(self.code_run() + [say("Done: total() adds the list, and its test passes.")], ["R1 | add a total function | T1,E1"])
        agent = self.build(model, shell=passing)
        res = agent.run(resume_text(), "", request=ORIGINAL)
        self.assertEqual(res.status, "done")
        sent = sent_to_check(model)
        self.assertIn(f"<request>\n{ORIGINAL}\n</request>", sent)
        for line in HARNESS:
            self.assertNotIn(line, sent)
            self.assertNotIn(line, res.final)
        self.assertNotIn("Not verified", res.final)
        self.assertIn("Finish check: the 1 requirement has evidence.", res.final)

    def test_the_working_model_still_gets_the_resume_text(self):
        model = FcModel(self.code_run() + [say("Done.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=passing)
        agent.run(resume_text(), "", request=ORIGINAL)
        first_user = [m for m in model.calls[0] if m.get("role") == "user"][0]["content"]
        self.assertIn("All 3 plan steps are done", first_user)
        self.assertNotIn(ORIGINAL, first_user)

    def test_the_other_checks_judge_the_request_too(self):
        model = FcModel(self.code_run() + [say("Done.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=passing)
        agent.run(resume_text(), "", request="Make it under 40 lines and add a total function")
        self.assertEqual(agent._run_task, "Make it under 40 lines and add a total function")
        self.assertEqual(agent.gate.task, "Make it under 40 lines and add a total function")

    def test_without_a_request_the_task_is_the_request(self):
        model = FcModel(self.code_run() + [say("Done.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=passing)
        agent.run(ORIGINAL)
        self.assertIn(f"<request>\n{ORIGINAL}\n</request>", sent_to_check(model))
        self.assertEqual(agent._run_task, ORIGINAL)

    def test_a_blank_request_is_ignored(self):
        model = FcModel(self.code_run() + [say("Done.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=passing)
        agent.run(ORIGINAL, "", request="   ")
        self.assertIn(f"<request>\n{ORIGINAL}\n</request>", sent_to_check(model))


class ResumeEvidenceTests(FcCase):
    def test_the_menu_after_a_resume_shows_the_passing_test_run_from_the_segment_before(self):
        first = FcModel(self.code_run() + [say("Done: total() adds the list.")], ["R1 | add a total function | T1,E1"])
        a1 = self.build(first, shell=passing)
        a1.run(ORIGINAL)
        carried = a1.shell_records_for_carry()
        self.assertTrue(carried and all(r["prior"] for r in carried))

        app2 = "def total(xs):\n    return sum(xs)\n\n\ndef count(xs):\n    return len(xs)\n"
        second = FcModel([call("write_file", path="util.py", content=app2), call("shell", command="python util.py"),
                          say("Done: the tests passed.")],
                         [lambda msgs: "R1 | add a total function | " + pytest_id(msgs)])
        a2 = self.build(second, shell=passing)
        a2.shell_carry = carried
        res = a2.run(resume_text(), "", request=ORIGINAL)
        sent = sent_to_check(second)
        self.assertRegex(sent, r"E1 \| earlier step 3 \| exit 0 \| python -m pytest -q \| 1 passed")
        self.assertIn("Finish check: the 1 requirement has evidence.", res.final)
        self.assertFalse(any(r.get("prior") for r in a2.gate.shells))  # the other checks never see the carried records

    def test_a_test_file_written_after_the_carry_makes_the_old_run_no_proof_for_it(self):
        first = FcModel(self.code_run() + [say("Done.")], ["R1 | add a total function | T1"])
        a1 = self.build(first, shell=passing)
        a1.run(ORIGINAL)
        carried = a1.shell_records_for_carry()
        new_test = "from app import total\n\n\ndef test_total_of_two():\n    assert total([2]) == 2\n"
        second = FcModel([call("write_file", path="tests/test_more.py", content=new_test), call("shell", command="python app.py"), say("Done."),
                          say("Done anyway.")],
                         ["R1 | the test | none", "R1 | the test | none"])
        a2 = self.build(second)
        a2.shell_carry = carried
        a2.run(resume_text(), "", request=ORIGINAL)
        self.assertIn("test_total_of_two (tests/test_more.py) | not shown passing", sent_to_check(second))


class RunnerPassesTheRequestTests(unittest.TestCase):
    def test_an_automatic_resume_hands_the_original_request_to_start(self):
        r, app, _ = make_runner()
        got = {}
        r.start = lambda task, **kw: got.update(task=task, **kw)
        r._user_request = ORIGINAL
        r._resuming = False
        resume = r._decide_resume(app, {"status": "done", "final": "", "run": "r", "model": "m"}, {"total": 3, "done": 3, "steps": ["s"] * 3})
        self.assertTrue(resume["task"].startswith("All 3 plan steps are done."))
        r._launch_resume(app, dict(BUDGET), {"steps": []}, resume)
        for _ in range(40):
            if got:
                break
            time.sleep(0.1)
        self.assertEqual(got.get("request"), ORIGINAL)
        self.assertTrue(got["task"].startswith("All 3 plan steps are done."))

    def test_the_resume_launch_is_the_only_place_the_runner_starts_text_it_wrote(self):
        src = (ROOT / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")
        self.assertEqual(src.count("self.start(task,"), 1)

    def test_start_remembers_the_users_message_and_hands_it_to_the_run_thread(self):
        src = (ROOT / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")
        a = src.index("if not resuming:\n                self.note_user_start()")
        self.assertIn('self._user_request = task if isinstance(task, str) else ""', src[a:a + 300].replace("\r", ""))
        self.assertIn('"request": request if isinstance(request, str) and request.strip() else None', src)
        self.assertIn("agent.run(task, context, request=request) if request else agent.run(task, context)", src)


if __name__ == "__main__":
    unittest.main()
