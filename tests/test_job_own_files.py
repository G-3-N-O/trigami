"""Build 127: a job carries the files it created from run to run, each with the hash of its last write. A failed try moves the
hash on and the rollback puts the older content back, so the job's own file read as a stranger's and the next try stopped at a
question nobody was there to answer. After a rollback the list is again what the checkpoint holds, and nothing more."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.config import Settings, project_policy_path, save_settings
from trigami.job import loop as loop_mod
from trigami.job import packet as pk
from trigami.job.loop import JobLoop
from trigami.tools import Toolbox

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_job_front import CliCase
from .test_job_ui import Approver, JobCase
from .test_team import GIT, GOAL, FakePlanner, FakeTeam, done, needs_git, problem, registry_in

FIRST, SECOND = "x = 1\ny = 2\n", "x = 1\ny = 3\n"


@needs_git
class LoopOwnTests(unittest.TestCase):
    """The loop with real git and real toolboxes: `run_once` carries the list as both front ends do."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.ws, self.home = self.dir / "ws", self.dir / "home"
        self.ws.mkdir()
        self.home.mkdir()
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        (self.ws / "theirs.txt").write_text("the person's\n", encoding="utf-8")
        self.steps: list = []  # one per building run, given that run's toolbox
        self.accept: list = []  # one per acceptance command: True, False or a function that returns one of them
        self.seen: dict = {}

    def git(self, *args):
        subprocess.run([GIT, *args], cwd=str(self.ws), capture_output=True, check=True)

    def run_once(self, task, context, plan, base, model=None, kind=""):
        if kind == "check":
            reply = self.checks.pop(0)
            return done(reply() if callable(reply) else reply)
        if kind:
            return done("Proposal: write a.py.")
        own = self.loop.__dict__.setdefault("own_files", {})
        tb = Toolbox(self.ws)
        tb.adopt_created(own)
        if self.steps:
            self.steps.pop(0)(tb)
        own.update(tb.created_files())
        return done("Done.", base=base)

    def acceptance(self, _command):
        result = self.accept.pop(0) if self.accept else True
        return (result() if callable(result) else result), "exit code 1\nboom"

    def job(self, **kw):
        self.loop = JobLoop(self.ws, self.run_once, FakePlanner(), lambda k, d: None, None, run_test=self.acceptance)
        self.loop.grow_mode = "off"
        p = self.loop.start(GOAL, "builder", **kw)
        self.assertEqual(p.state, "done", p.reason)
        return p

    def write(self, tb, name, content):
        if (self.ws / name).is_file():
            tb.read_file({"path": name})  # as a model does before it rewrites a file it may not know
        self.assertNotIn("error", tb.write_file({"path": name, "content": content})[:5])

    def mine(self, tb, name, label):
        self.seen[label] = tb.created_by_this_run({"path": name})

    def listed(self, name):
        return any(k.endswith(name) for k in self.loop.own_files)

    def two_tries(self, *, hand=None, after=None):
        """Milestone 1 makes a.py; milestone 2 changes it, fails, and looks again."""
        def first_try(tb):
            self.mine(tb, "a.py", "first try")
            self.write(tb, "a.py", SECOND)
            self.write(tb, "new.py", "n = 1\n")
            if after:
                after(tb)

        def second_try(tb):
            if hand:
                hand()
            self.seen["bytes"] = (self.ws / "a.py").read_bytes()
            self.seen["new listed"] = self.listed("new.py")
            for name in ("a.py", "new.py", "theirs.txt"):
                self.mine(tb, name, name)

        self.steps = [lambda tb: self.write(tb, "a.py", FIRST), first_try, second_try]
        self.accept = self.accept or [True, False, True]

    def test_the_second_try_has_the_jobs_own_file_again(self):
        self.two_tries()
        self.job()
        self.assertEqual((self.seen["first try"], self.seen["a.py"]), (True, True))
        self.assertEqual((self.seen["new.py"], self.seen["new listed"]), (False, False), "only the failed try made it")
        self.assertFalse(self.seen["theirs.txt"])

    def test_line_endings_git_converts_on_the_way_back_do_not_count(self):
        for name, setup in (("autocrlf", lambda: self.git("config", "core.autocrlf", "true")),
                            ("gitattributes", lambda: (self.ws / ".gitattributes").write_text("*.py text eol=crlf\n"))):
            with self.subTest(name):
                self.setUp()
                setup()
                self.two_tries()
                self.job()
                self.assertIn(b"\r\n", self.seen["bytes"], "git did convert")
                self.assertTrue(self.seen["a.py"])
                self.assertFalse(self.seen["theirs.txt"])

    def test_a_file_changed_by_hand_between_the_tries_still_asks(self):
        self.git("config", "core.autocrlf", "true")
        self.two_tries(hand=lambda: (self.ws / "a.py").write_text("x = 9\n", encoding="utf-8"))
        self.job()
        self.assertFalse(self.seen["a.py"])

    def test_an_edit_a_filter_hides_from_git_still_asks(self):
        """A filter in the person's own git settings can drop part of a file on the way into git: an edit there is no change to
        git, so git leaves it in place, and it must not pass as the job's."""
        home = self.dir / "git-home"
        home.mkdir()
        (home / ".gitconfig").write_text('[filter "strip"]\n\tclean = "sed /^#/d"\n', encoding="utf-8")
        (self.ws / ".gitattributes").write_text("*.nb filter=strip\n", encoding="utf-8")

        def person():  # during the failed try, in the part the filter drops and at the same length: nothing changed, says git
            (self.ws / "n.nb").write_text("x = 1\n# two\n", encoding="utf-8", newline="\n")
            self.git("status")  # as an editor does all the time: git notes the file as unchanged, and then leaves it alone
            return False

        def look(tb):
            self.seen["bytes"] = (self.ws / "n.nb").read_bytes()
            self.mine(tb, "n.nb", "n.nb")

        self.steps = [lambda tb: self.write(tb, "n.nb", "x = 1\n# one\n"), lambda tb: None, look]
        self.accept = [True, person, True]
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.job()
        self.assertIn(b"# two", self.seen["bytes"], "git saw no change and left it")
        self.assertFalse(self.seen["n.nb"])

    def test_a_file_changed_by_hand_before_the_checkpoint_is_not_the_jobs(self):
        def person():
            (self.ws / "a.py").write_text("x = 7\n", encoding="utf-8")  # after the run, before the commit
            return True

        self.accept = [person, False, True]
        self.two_tries()
        self.job()
        self.assertEqual(self.seen["bytes"].strip(), b"x = 7")
        self.assertFalse(self.seen["a.py"])

    def ignored(self, hand=None):
        """The failed try also writes files a rollback leaves where they are."""
        (self.ws / ".gitignore").write_text("local.cfg\n", encoding="utf-8")
        names = ("local.cfg", ".scratch/try.py")
        self.two_tries(hand=hand, after=lambda tb: [self.write(tb, n, "failed = 1\n") for n in names])
        real = self.steps[2]
        self.steps[2] = lambda tb: (real(tb), [self.mine(tb, n, n) for n in names])
        self.job()
        return [self.seen[n] for n in names]

    def test_a_file_the_rollback_leaves_alone_is_still_the_jobs(self):
        self.assertEqual(self.ignored(), [True, True])

    def test_an_ignored_file_the_person_changed_still_asks(self):
        def hand():
            for name in ("local.cfg", ".scratch/try.py"):
                (self.ws / name).write_text("mine = 1\n", encoding="utf-8")

        self.assertEqual(self.ignored(hand), [False, False])

    def test_a_fix_milestone_has_them_again_too(self):
        self.git("config", "core.autocrlf", "true")
        team = FakeTeam(registry_in(self.dir), self.home, self.ws)
        team.results["assert total == 2"] = ["asserted", "asserted", "passed"]

        def check_changes_it():  # a command of the check's: put back before the fixes
            (self.ws / "a.py").write_text("meddled\n", encoding="utf-8")
            return problem("it counts")

        self.checks = [check_changes_it, "ALL GOOD"]

        def fix_one(tb):
            self.mine(tb, "a.py", "first try")
            self.write(tb, "a.py", SECOND)

        self.steps = [lambda tb: self.write(tb, "a.py", FIRST), lambda tb: None, fix_one, lambda tb: self.mine(tb, "a.py", "a.py")]
        self.loop = JobLoop(self.ws, self.run_once, FakePlanner(), lambda k, d: None, None, run_test=self.acceptance)
        self.loop.grow_mode, self.loop.team = "off", team
        p = self.loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker"})
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual([m.get("kind") for m in p.milestones][-1], "fix")
        self.assertEqual((self.seen["first try"], self.seen["a.py"]), (True, True))


# ---- from end to end: both front ends, a stub model, real tools and real approvals ------------------------------------------

PLAN = [{"title": "First", "task": "write a.py", "test": "echo ok"}, {"title": "Second", "task": "change a.py", "test": "echo ok"}]


def turn(n, *calls):
    """One building run: plan, the tool calls, step checked, the final answer, the harness's nudge, PASS."""
    return [oa_calls((f"p{n}", "plan", {"action": "set", "steps": "do it"})), *[oa_calls((f"w{n}{i}", *c)) for i, c in enumerate(calls)],
            oa_calls((f"q{n}", "plan", {"action": "done", "step": 1})), oa_text("Done."), oa_text("Done; plain script."),
            oa_text("PASS")]


def edit(new):
    return ("edit_file", {"path": "a.py", "old_text": "y = 2", "new_text": new})


def scratch(text):
    return ("write_file", {"path": ".scratch/try.py", "content": text})


def script():
    return [oa_text(json.dumps({"milestones": PLAN})), *turn(1, ("write_file", {"path": "a.py", "content": FIRST})),
            oa_text('{"unchanged": true}'), *turn(2, edit("y = 3"), scratch("n = 1\n")), *turn(3, edit("y = 4"), scratch("n = 2\n"))]


def fails_once():
    """The second milestone's command fails on the first try."""
    results = [True, False]

    def acceptance(_self, _command):
        return (results.pop(0) if results else True), "exit code 1\nboom"

    return mock.patch.object(loop_mod.JobLoop, "_acceptance", acceptance)


@needs_git
class CliEditAgainTests(CliCase):
    def setUp(self):
        super().setUp()
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))

    def test_the_second_try_edits_the_file_without_a_question(self):
        asked = []
        self.stub.queue(OPENAI_PATH, *script())
        with fails_once():
            code, out, err = self.run_cli("job", "--workspace", str(self.ws), "start", "make a.py", "--models", str(self.models),
                                          "--model", "stub", "--quiet", trust_env=False,
                                          confirm=lambda tool, args, reason: asked.append((tool, reason)) and False)
        self.assertEqual([a for a in asked if "file" in a[0]], [])
        self.assertEqual(code, 0, err + out)
        self.assertEqual((self.ws / "a.py").read_text(), "x = 1\ny = 4\n")
        self.assertEqual((self.ws / ".scratch" / "try.py").read_text(), "n = 2\n", "the failed try's scratch file, rewritten")
        self.assertEqual(pk.load(self.ws).milestones[1]["tries"], 1, "it did fail once")


@needs_git
class WindowEditAgainTests(JobCase):
    def setUp(self):
        super().setUp()
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))

    def test_the_second_try_edits_the_file_without_a_question(self):
        Approver(self, self.reader)
        self.stub.queue(OPENAI_PATH, *script())
        with fails_once():
            s, _h, body = self.c.post("/api/job/start", {"goal": "make a.py"})
            self.assertEqual(s, 200, body)
            final = self.wait_job_end(120)
        asked = [json.dumps(e["data"]) for e in self.reader.events("confirm")]
        self.assertEqual([a for a in asked if "_file" in a], [])
        self.assertEqual(final["state"], "done", final)
        self.assertEqual((self.ws / "a.py").read_text(), "x = 1\ny = 4\n")
        self.assertEqual((self.ws / ".scratch" / "try.py").read_text(), "n = 2\n", "the failed try's scratch file, rewritten")


if __name__ == "__main__":
    unittest.main()
