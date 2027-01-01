"""Team jobs, after the security review (build 127): links that leave the project, the outside-content mark between turns, that
a team adds no questions, copies before a rollback, the Build model on resume, `.git/commondir`, extensions in the check turn,
fixes only for stated requirements, data tags, Cancel, engines at the end of a job and what is reported as put back. Some of it
changes a plain `/job` too, and those tests run without a team."""

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import session as session_mod
from trigami.config import Settings, project_policy_path, save_settings
from trigami.executor import Executor, ToolResult
from trigami.job import gitops
from trigami.job import headless
from trigami.job import packet as pk
from trigami.job import team as tm
from trigami.policy import ALLOW, DENY, OUTSIDE_SUFFIX, Policy
from trigami.providers import cancelctl
from trigami.tools import Toolbox
from trigami.ui import runner

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_job_front import CliCase, run_script
from .test_job_ui import Approver, JobCase
from .test_team import GIT, GOAL, TeamCase, done, needs_git, problem, registry_in
from .ui_harness import wait_for

SEEN = "web search results" + OUTSIDE_SUFFIX
MILESTONES = [{"title": "First file", "task": "write a.py (see files.example.net)", "test": "echo ok"},
              {"title": "Second file", "task": "write b.py", "test": "hostname"}]


def link(at: Path, target: Path) -> None:
    """A link from `at` to the folder `target`: a junction on Windows (no rights needed), else a symlink."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(at))
    else:
        os.symlink(target, at, target_is_directory=True)


def unlink(at: Path) -> None:
    """Remove the link itself, never what is behind it."""
    if os.path.isjunction(at):
        os.rmdir(at)
    elif os.path.islink(at):
        os.unlink(at)


def git(ws, *args) -> str:
    return subprocess.run([GIT, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=ws, check=True,
                          capture_output=True, text=True).stdout


class LinkCase(TeamCase):
    def setUp(self):
        super().setUp()
        self.outside = self.dir / "outside"
        self.outside.mkdir()
        (self.outside / "keep.txt").write_text("not the project's\n", encoding="utf-8")

    def make(self, name="jn", target=None):
        link(self.ws / name, target or self.outside)
        self.addCleanup(unlink, self.ws / name)

    def outside_is_untouched(self):
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["keep.txt"])
        self.assertEqual((self.outside / "keep.txt").read_text(encoding="utf-8"), "not the project's\n")


class LinkTests(LinkCase):
    """1: git reads a junction as an ordinary folder."""

    def test_a_plain_job_leaves_an_outside_link_out_of_commits_and_rollbacks(self):
        self.make()
        oks = [False, True, True]  # the first milestone fails once, so there is a rollback too
        loop = self.loop(team=False)
        loop.run_test = lambda command: (oks.pop(0) if oks else True, "exit code 0")
        p = loop.start(GOAL, "builder")
        self.assertEqual(p.state, "done", p.reason)
        self.assertNotIn("jn", git(self.ws, "ls-files"))
        self.outside_is_untouched()
        self.assertTrue(os.path.isdir(self.ws / "jn"), "the link stays")
        self.assertEqual(self.said().count("'jn' is a link that leads outside this project"), 1)

    def test_tracked_files_behind_an_outside_link_refuse_the_job(self):
        (self.ws / "d").mkdir()
        (self.ws / "d" / "f.txt").write_text("tracked\n", encoding="utf-8")
        git(self.ws, "init", "-q")
        git(self.ws, "add", "-A")
        git(self.ws, "commit", "-qm", "base")
        (self.ws / "d" / "f.txt").unlink()
        (self.ws / "d").rmdir()
        self.make("d")
        p = self.loop(team=False).start(GOAL, "builder")
        self.assertEqual(p.state, "failed")
        self.assertIn("'d' is a link that leads outside the project", p.reason)
        self.outside_is_untouched()

    def test_a_rollback_stops_before_it_writes_through_a_link(self):
        (self.ws / "d").mkdir()
        (self.ws / "d" / "f.txt").write_text("tracked\n", encoding="utf-8")

        def swap():
            (self.ws / "d" / "f.txt").unlink()
            (self.ws / "d").rmdir()
            self.make("d")
            return done("Built.")

        self.runs.builds = [swap]
        loop = self.loop(team=False)
        loop.run_test = lambda command: (False, "exit code 1")
        p = loop.start(GOAL, "builder")
        self.assertEqual(p.state, "failed")
        self.assertIn("'d' is a link", p.reason)
        self.outside_is_untouched()

    def test_a_link_that_stays_inside_is_left_alone(self):
        (self.ws / "real").mkdir()
        self.make("inner", self.ws / "real")
        self.assertEqual(gitops.outside_links(self.ws), [])
        self.make()
        self.assertEqual(gitops.outside_links(self.ws), ["jn"])

    def test_an_empty_git_folder_hides_no_link(self):
        (self.ws / "sub" / ".git").mkdir(parents=True)
        self.make("sub/jn")
        self.assertEqual(gitops.outside_links(self.ws), ["sub/jn"])
        p = self.loop(team=False).start(GOAL, "builder")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual([f for f in git(self.ws, "ls-files").split() if f.startswith("sub/")], [])
        self.outside_is_untouched()

    def test_an_inside_link_that_leads_to_an_outside_one_is_left_out_too(self):
        (self.ws / "real").mkdir()
        (self.ws / "real" / "r.txt").write_text("r\n", encoding="utf-8")
        self.make("real/jn")
        self.make("inner", self.ws / "real")
        want = ["inner/jn", "real/jn"] if os.name == "nt" else ["real/jn"]  # git reads a junction as a folder, never a symlink
        self.assertEqual(gitops.outside_links(self.ws), want)
        p = self.loop(team=False).start(GOAL, "builder")
        self.assertEqual(p.state, "done", p.reason)
        self.assertNotIn("keep.txt", git(self.ws, "ls-files"))
        self.outside_is_untouched()

    @unittest.skipUnless(os.name == "nt", "git follows junctions only")
    def test_a_link_back_up_the_tree_is_left_out_whole(self):
        (self.ws / "a").mkdir()
        self.make("a/out")
        self.make("a/up", self.ws)
        self.assertEqual(gitops.outside_links(self.ws), ["a/out", "a/up"])

    def base(self, *files) -> str:
        """A repository that tracks `files`; its commit."""
        for rel in files:
            (self.ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.ws / rel).write_text("tracked\n", encoding="utf-8")
        if not (self.ws / ".git").exists():
            git(self.ws, "init", "-q")
        git(self.ws, "add", "-A")
        git(self.ws, "commit", "-qm", "base")
        return git(self.ws, "rev-parse", "HEAD").strip()

    def nested(self, name):
        (self.ws / name).mkdir(exist_ok=True)
        git(self.ws / name, "init", "-q")
        (self.ws / name / "inner.txt").write_text("x\n", encoding="utf-8")
        git(self.ws / name, "add", "-A")
        git(self.ws / name, "commit", "-qm", "inner")

    def rollback_is_refused(self, sha, words):
        with self.assertRaises(gitops.GitError) as cm:
            gitops.Git(self.ws).rollback(sha)
        self.assertIn(words, str(cm.exception))
        self.outside_is_untouched()

    def test_a_repository_made_where_tracked_files_were_hides_no_link(self):
        sha = self.base("h/d/keep.txt")
        (self.ws / "h" / "d" / "keep.txt").unlink()
        (self.ws / "h" / "d").rmdir()
        git(self.ws, "commit", "-qam", "gone")
        self.nested("h")
        self.make("h/d")
        git(self.ws, "add", "-A")
        git(self.ws, "commit", "-qm", "nested")
        self.rollback_is_refused(sha, "git tracks files behind it")

    def test_a_repository_the_rollback_would_open_hides_no_link(self):
        sha = self.base("h/x.txt")
        git(self.ws, "rm", "-qr", "h")
        git(self.ws, "commit", "-qm", "gone")
        self.nested("h")
        self.make("h/d")
        git(self.ws, "add", "-A")
        git(self.ws, "commit", "-qm", "nested")
        self.rollback_is_refused(sha, "inside a repository")

    def test_a_link_inside_a_repository_of_its_own_is_left_alone(self):
        self.base("a.txt")
        self.nested("sub")
        sha = self.base()
        self.make("sub/jn")
        p = self.loop(team=False).start(GOAL, "builder")
        self.assertEqual(p.state, "done", p.reason)
        gitops.Git(self.ws).rollback(sha)
        self.outside_is_untouched()

    def closed(self, folder, error=None):
        """As if `folder` was held by another program, listing it was denied, or its path was too long (`error`)."""
        real, target = os.scandir, os.path.normcase(str(self.ws / folder))

        def scandir(path="."):
            if os.path.normcase(os.fspath(path)) == target:
                raise error or PermissionError(13, "held")
            return real(path)

        return mock.patch.object(os, "scandir", scandir)

    def test_a_folder_that_cannot_be_listed_stops_a_rollback_over_its_tracked_files(self):
        sha = self.base("h/d/keep.txt")
        (self.ws / "h" / "d" / "keep.txt").unlink()
        (self.ws / "h" / "d").rmdir()
        self.make("h/d")
        with self.closed("h"):
            self.rollback_is_refused(sha, "'h' cannot be listed")

    def test_a_folder_whose_path_is_too_long_is_not_taken_for_gone(self):
        sha = self.base("h/d/keep.txt")
        (self.ws / "h" / "d" / "keep.txt").unlink()
        (self.ws / "h" / "d").rmdir()
        self.make("h/d")
        with self.closed("h", FileNotFoundError(2, "path not found")):
            self.rollback_is_refused(sha, "'h' cannot be listed")

    def test_a_folder_removed_while_it_is_walked_is_no_reason_to_stop(self):
        sha = self.base("h/keep.txt")
        real = os.scandir

        def scandir(path="."):
            if os.path.normcase(os.fspath(path)) == os.path.normcase(str(self.ws / "h")):
                (self.ws / "h" / "keep.txt").unlink()
                (self.ws / "h").rmdir()
            return real(path)

        with mock.patch.object(os, "scandir", scandir):
            gitops.Git(self.ws).guard_links(sha)

    def test_a_link_that_cannot_be_read_counts_as_leading_outside(self):
        (self.ws / "real").mkdir()
        self.make("inner", self.ws / "real")
        with mock.patch.object(os, "readlink", side_effect=OSError("too long")):
            self.assertEqual(gitops.outside_links(self.ws), ["inner"])

    def test_a_folder_that_cannot_be_listed_and_holds_nothing_tracked_is_no_reason_to_stop(self):
        sha = self.base("a.txt")
        (self.ws / "h").mkdir()
        with self.closed("h"):
            gitops.Git(self.ws).guard_links(sha)

    def test_copies_never_read_through_a_link(self):
        self.make()
        self.assertEqual(tm.keep_copies(self.ws, ["jn/keep.txt"]), ("", [], []))

    def test_the_message_says_where_the_copies_are_when_git_fails(self):
        loop = self.loop(team=False)
        loop.start(GOAL, "builder")
        (self.ws / "app.py").write_text("total = 9\n", encoding="utf-8")
        with mock.patch.object(loop.git, "rollback", side_effect=gitops.GitError("git reset failed")):
            with self.assertRaises(gitops.GitError) as cm:
                loop.restore_after_check()
        self.assertIn(".scratch/team_kept/", str(cm.exception))


class CopyTests(TeamCase):
    """4: nothing is lost to the rollback of a resume or of a fix that is given up."""

    def interrupted(self, team):
        loop = self.loop(team=bool(team))
        p = loop.start(GOAL, "builder", team=team)
        p.state, p.phase = "stopped", "check" if team else ""
        pk.save(self.ws, p)
        (self.ws / "app.py").write_text("total = 7\n", encoding="utf-8")
        (self.ws / "made.txt").write_text("new\n", encoding="utf-8")
        self.events.clear()
        return self.loop(team=bool(team))

    def test_resume_keeps_copies_and_names_the_folder(self):
        for team, folder in (({}, "job_kept"), ({"plan": "", "check": "checker"}, "team_kept")):
            with self.subTest(folder):
                (self.ws / "app.py").write_text("total = 1\n", encoding="utf-8")
                p = self.interrupted(team).resume()
                self.assertEqual(p.state, "done", p.reason)
                kept = sorted((self.ws / ".scratch" / folder).iterdir())[-1]
                self.assertEqual((kept / "app.py").read_text(encoding="utf-8"), "total = 7\n")
                self.assertEqual((kept / "made.txt").read_text(encoding="utf-8"), "new\n")
                self.assertIn(f"kept in .scratch/{folder}/", self.said())

    def test_an_edit_git_was_told_to_overlook_is_copied_first(self):
        loop = self.loop(team=False)
        loop.start(GOAL, "builder")
        git(self.ws, "update-index", "--assume-unchanged", "app.py")
        (self.ws / "app.py").write_text("total = 9\n", encoding="utf-8")
        said = "\n".join(loop.restore_after_check())
        self.assertIn("app.py", said)
        kept = list((self.ws / ".scratch" / "team_kept").glob("*/app.py"))
        self.assertEqual([k.read_text(encoding="utf-8") for k in kept], ["total = 9\n"])

    def test_a_file_that_cannot_be_copied_is_not_deleted(self):
        loop = self.interrupted({})
        with mock.patch.object(tm, "keep_copies", lambda root, names, folder="": ("", [], ["made.txt"])):
            p = loop.resume()
        self.assertEqual(p.state, "failed")
        self.assertIn("made.txt", p.reason)
        self.assertTrue((self.ws / "made.txt").exists())
        self.assertEqual((self.ws / "app.py").read_text(encoding="utf-8"), "total = 7\n")

    def test_giving_up_a_fix_keeps_copies_too(self):
        self.runs.checks = [problem("part a", "assert total == 2")]
        loop = self.loop()
        real = self.team.fake_judge

        def judge(language, test, commands):
            (self.ws / "late.txt").write_text("saved by hand meanwhile\n", encoding="utf-8")
            return real(language, test, commands)

        self.team.judge = judge
        self.team.results = {"assert total == 2": ["asserted"]}
        loop.grow_mode = "off"
        p = loop.start(GOAL, "builder", {"max_total_steps": 6}, team={"plan": "", "check": "checker"})
        self.assertEqual(p.milestones[2]["state"], "not_fixed")
        copies = list((self.ws / ".scratch" / "team_kept").glob("*/late.txt"))
        self.assertEqual(len(copies), 1, self.said())


class PutBackTests(TeamCase):
    """12: what git cannot put back is not said to be put back."""

    def test_a_nested_repository_and_a_hidden_edit_are_not_reported_as_put_back(self):
        def meddle():
            (self.ws / "sub").mkdir()
            git(self.ws / "sub", "init", "-q")
            (self.ws / "sub" / "x.txt").write_text("x\n", encoding="utf-8")
            (self.ws / "app.py").write_text("total = 8\n", encoding="utf-8")
            git(self.ws, "update-index", "--skip-worktree", "app.py")
            (self.ws / "made.txt").write_text("by the checker\n", encoding="utf-8")
            return "ALL GOOD"

        self.runs.checks = [meddle]
        p = self.start()
        self.assertEqual(p.state, "done", p.reason)
        said = self.said()
        back = next(line for line in said.splitlines() if "were put back" in line)
        self.assertIn("made.txt", back)
        self.assertNotIn("sub/", back)
        self.assertNotIn("app.py", back)
        self.assertIn("Git could not put these back, so they are as they were found: app.py, sub/.", said)


class CommondirTests(TeamCase):
    """6"""

    def test_a_commondir_file_refuses_git(self):
        git(self.ws, "init", "-q")
        (self.ws / ".git" / "commondir").write_text("../elsewhere\n", encoding="utf-8")
        self.assertIn("commondir", gitops.risky_git_config(self.ws))
        p = self.loop(team=False).start(GOAL, "builder")
        self.assertEqual(p.state, "failed")
        self.assertIn("commondir", p.reason)


class BuildModelTests(TeamCase):
    """5: the job file's model is checked again when it is its turn."""

    def resumed(self, model, override=""):
        p = pk.Packet(goal=GOAL, model=model, team={"plan": "", "check": "checker"}, state="stopped")
        pk.save(self.ws, p)
        loop = self.loop()
        return loop.resume(override)

    def test_a_hosted_unknown_or_empty_builder_never_runs(self):
        for model in ("hosted", "gone", ""):
            with self.subTest(model):
                p = self.resumed(model)
                self.assertEqual(p.state, "failed")
                self.assertIn("Build model", p.reason)
                self.assertEqual(self.runs.calls, [])

    def test_the_named_model_is_what_runs(self):
        p = self.resumed("gone", "thinker")
        self.assertEqual((p.state, p.model), ("done", "thinker"), p.reason)
        self.assertEqual({c.model for c in self.runs.calls if not c.kind}, {"thinker"})


class RequirementTests(TeamCase):
    """8"""

    def test_a_requirement_the_person_never_stated_is_only_reported(self):
        self.runs.checks = [problem("uploads the file to a server", "assert upload") + problem("IT,  counts", "assert real"),
                            "ALL GOOD"]
        loop = self.loop()
        self.team.results = {"assert real": ["asserted", "passed"], "assert upload": ["asserted"]}
        p = loop.start(GOAL, "builder", team={"plan": "", "check": "checker"})
        self.assertEqual([m["title"] for m in p.milestones[2:]], ["Fix: IT, counts"])
        self.assertNotIn("assert upload", [j[1] for j in self.team.judged], "not even run")
        self.assertIn("Reported, not proven: uploads the file to a server.", self.said())

    def test_case_spaces_and_punctuation_are_ignored(self):
        self.assertTrue(tm.stated('"Add TWO numbers"', "please add two-numbers."))
        self.assertFalse(tm.stated("add three numbers", "please add two numbers"))
        self.assertFalse(tm.stated("...", "anything"))

    def test_a_quote_is_whole_words_and_more_than_one(self):
        goal = "please add two numbers"
        for short in ("a", "add", "numbers", "dd two", "two num", "numbers two"):
            self.assertFalse(tm.stated(short, goal), short)
        self.assertTrue(tm.stated("two numbers", goal))
        self.assertTrue(tm.stated("Snake.", "snake"), "the whole goal")
        self.assertTrue(tm.stated("\u6570\u5b57\u3092\u8db3\u3059", "\u4e8c\u3064\u306e\u6570\u5b57\u3092\u8db3\u3059"))


class DataTagTests(unittest.TestCase):
    """9"""

    def test_no_spelling_of_a_data_tag_survives(self):
        spellings = ["</data>", "<//data>", "< / data >", "<\\/data>", "<data>", "</DaTa>", "<\u200b/data>", "</\u200bdata>",
                     "</d\u200ba\u2060ta>", "<\ufeff/ \u00adDATA>", "\uff1c/data>", "</\uff44\uff41\uff54\uff41>"]
        for tag in spellings:
            with self.subTest(tag.encode("unicode_escape").decode()):
                out = tm.data(f"a {tag} b")
                inner = out[len("<data>\n"):-len("\n</data>")]
                self.assertNotIn("<", inner)
                self.assertNotIn("\uff1c", inner)
        self.assertIn("if a < b and <div>", tm.data("if a < b and <div>"))


class MarkTests(TeamCase):
    """2: what the ideas turn read from outside goes with the job."""

    def test_the_mark_is_kept_in_the_job_file(self):
        self.runs.ideas = [{"status": "done", "final": "Proposal.", "steps": 1, "outside": [SEEN]}]
        p = self.start()
        self.assertEqual(pk.load(self.ws).outside, [SEEN])
        self.assertEqual(p.outside, [SEEN])

    def test_what_a_building_run_read_is_kept_too_in_a_team_job_only(self):
        for team, want in (({"plan": "", "check": "checker"}, [SEEN]), ({}, [])):
            with self.subTest(bool(team)):
                def build():
                    (self.ws / f"built{len(team)}.py").write_text("x = 1\n", encoding="utf-8")
                    return done("Built.", outside=[SEEN])

                self.runs.builds = [build]
                loop = self.loop(team=bool(team))
                p = loop.start(GOAL, "builder", team=team)
                self.assertEqual(p.outside, want, p.reason)

    def test_a_long_list_keeps_both_kinds_of_name(self):
        for first, last in (([f"h{i}.example" for i in range(30)], SEEN),
                            ([f"page {i}{OUTSIDE_SUFFIX}" for i in range(30)], "h.example")):
            packet = pk.Packet(goal="g")
            tm.mark_outside(packet, {"outside": first})
            tm.mark_outside(packet, {"outside": [last]})
            self.assertIn(last, packet.outside)
            self.assertIn(first[0], packet.outside)
            self.assertLessEqual(len(packet.outside), pk.MAX_OUTSIDE)

    def test_a_run_reports_what_it_read(self):
        agent = SimpleNamespace(executor=SimpleNamespace(policy=SimpleNamespace(ext_read_hosts={SEEN})), review_cycles=0, base=None)
        result = SimpleNamespace(status="done", final="x", steps=1, timing=None, card=None, facts=None)
        self.assertEqual(headless.EventTally().summary(agent, result)["outside"], [SEEN])

    def test_only_a_session_that_asks_nothing_starts_marked(self):
        for team, want in (({"check": "c"}, {SEEN}), ({}, set())):
            policy = SimpleNamespace(ext_read_hosts=set())
            tm.put_no_question(SimpleNamespace(policy=policy), pk.Packet(goal="g", team=team, outside=[SEEN]))
            self.assertEqual(policy.ext_read_hosts, want)

    def test_the_persons_own_words_stand_for_the_turns_and_a_fix_only(self):
        packet = pk.Packet(goal="g", team={"check": "c"}, milestones=[pk.new_milestone("a", "do", "t")])
        self.assertEqual((tm.own_words(packet, True), tm.own_words(packet, False)), ("g", None))
        packet.milestones[0]["kind"] = "fix"
        self.assertEqual(tm.own_words(packet, False), "g")
        self.assertIsNone(tm.own_words(pk.Packet(goal="g"), False))


class NoQuestionTests(unittest.TestCase):
    """A team adds no questions (the person's rule, build 127). A real policy and executor; only the sandboxed shell is stubbed,
    with the sandbox on and the network not blocked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "ws"
        self.root.mkdir()
        (self.root / "app.py").write_text("print('hi')\n", encoding="utf-8")
        self.asked, self.rows, self.ran = [], [], []

    def session(self, side, shell="default", sandbox="on", output="ok"):
        policy = Policy(self.root, settings=Settings(sandbox=sandbox, sandbox_network="allow", shell=shell))
        tb = Toolbox(self.root, sandbox=sandbox)

        def run(args, *, unsandboxed=False):
            self.ran.append((args["command"], tb.shell_guarded, unsandboxed))
            return output
        tb.shell = run
        tb.specs["shell"] = replace(tb.specs["shell"], func=run)
        audit = SimpleNamespace(record=lambda name, args, **kw: self.rows.append(dict(kw, tool=name)) or True)
        ex = Executor(policy, tb, lambda *a: self.asked.append(a) or False, audit=audit)
        session = SimpleNamespace(executor=ex)
        if side:
            tm.put_no_question(session, None)
        return ex

    def run_shell(self, command, **kw):
        return self.session(**kw).run("shell", {"command": command})

    def test_the_check_turn_runs_the_projects_own_program_unasked(self):
        res = self.run_shell("python app.py", side=True)
        self.assertEqual((res.status, self.asked), ("ok", []), res.text)
        self.assertEqual((self.rows[-1]["auto_allowed"], self.rows[-1]["confirmed"]), (True, None))
        self.assertTrue(self.ran[-1][1], "guarded, as a command no person approved")
        self.assertEqual(self.run_shell("python app.py", side=False).status, "declined")
        self.assertEqual(len(self.asked), 1, "a building turn asks what a normal job asks")

    def test_a_full_path_to_an_interpreter_outside_the_project_is_declined_even_in_a_checkers_test(self):
        """A locked rule, so no waiver: a team cannot ask here, and the check reports its finding as not proven."""
        ex = self.session(side=True)
        with tempfile.TemporaryDirectory() as other:
            program = Path(other) / "python.exe"
            program.write_text("", encoding="utf-8")
            res = ex.run("shell", {"command": f'& "{program}" app.py'}, harness_command=True)
        self.assertEqual((res.status, self.asked, self.ran), ("declined", [], []), res.text)
        self.assertEqual(ex.last_decision.rule, "locked.shell_path")

    def test_what_would_need_a_question_is_declined_without_one(self):
        for command in ("python ../outside.py", "curl https://192.0.2.1/x", "pip install x", "Remove-Item -Recurse ."):
            with self.subTest(command):
                res = self.run_shell(command, side=True)
                self.assertNotEqual(res.status, "ok", res.text)
        self.assertEqual((self.asked, self.ran), ([], []))
        self.assertTrue(all(r["confirmed"] is None for r in self.rows))
        self.assertIn("nobody was asked", self.rows[0]["reason"])

    def test_shell_ask_and_no_sandbox_give_no_waiver_and_still_no_question(self):
        for kw in ({"shell": "ask"}, {"sandbox": "off"}):
            with self.subTest(kw):
                self.assertEqual(self.run_shell("python app.py", side=True, **kw).status, "declined")
        self.assertEqual(self.asked, [])

    def test_a_blocked_command_offers_no_run_without_the_sandbox(self):
        ex = self.session(side=True)
        out = ex._sandbox_blocked("shell", {"command": "python app.py"}, "out", "Blocked by the sandbox.")
        self.assertIn("did not allow it", out)
        self.assertEqual((self.asked, self.ran, self.rows[-1]["confirmed"]), ([], [], None))
        self.assertIn("nobody was asked", self.rows[-1]["reason"])

    def test_a_checkers_test_runs_as_a_milestone_test_does(self):
        ex = self.session(side=True)
        result, _out, _notes = tm.judge_with(ex.run, self.root, "python", "assert True\n", [], confined=tm.confined(ex))
        self.assertEqual(self.asked, [])
        self.assertIn("team_check", self.ran[-1][0], (result, self.rows))
        self.assertTrue([r for r in self.rows if r["tool"] == "shell"][-1]["auto_allowed"])

class ExtensionTests(unittest.TestCase):
    """7"""

    def test_an_extension_still_holds_back_a_command_of_the_check_turn(self):
        from trigami.config import project_key
        from trigami.extensions import host
        from trigami.extensions.discover import discover
        from trigami.extensions.store import ExtensionStore
        from .test_extensions import HOOK_CODE, write_ext
        import tempfile
        with mock.patch.object(host, "INPROCESS_FOLDER_CODE", True), tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "ws").mkdir()
            (root / "home").mkdir()
            registry = registry_in(root)
            write_ext(root / "home", "guard", perms='["tools", "hooks"]', hooks='["before_tool_call"]',
                      code=HOOK_CODE.replace("__MODE__", repr("deny")))
            digest = next(x for x in discover(root / "home") if x.name == "guard").digest
            ExtensionStore(root / "home").enable(project_key(root / "ws"), "guard", digest)
            s = session_mod.open_session(entry=registry["builder"], registry=registry, reg_path=root / "models.toml",
                                         workspace=root / "ws", home=root / "home", settings=Settings(sandbox="off"),
                                         confirm=lambda *a: True, trust_env=False, only=tm.CHECK_TOOLS, recall=False,
                                         fallback=False)
            try:
                ran = s.executor.run("shell", {"command": "echo ran > ran.txt"})
                own = s.executor.run("ext-guard__hi", {})
                self.assertFalse((root / "ws" / "ran.txt").exists(), ran.text)
                self.assertNotEqual((ran.status, own.status), ("ok", "ok"))
                self.assertNotEqual(own.text, "ok")
            finally:
                s.close()

    def test_extensions_load_for_a_turn_that_runs_commands(self):
        import tempfile
        loaded = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "ws").mkdir()
            (root / "home").mkdir()
            registry = registry_in(root)
            for only in (tm.CHECK_TOOLS, tm.IDEAS_TOOLS, None):
                with mock.patch.object(session_mod, "_attach_extensions",
                                       lambda *a, **k: loaded.append(only) or (None, ())):
                    s = session_mod.open_session(entry=registry["builder"], registry=registry, reg_path=root / "models.toml",
                                                 workspace=root / "ws", home=root / "home", settings=Settings(sandbox="off"),
                                                 confirm=lambda *a: False, trust_env=False, only=only, recall=False,
                                                 fallback=False)
                    s.close()
        self.assertEqual(loaded, [tm.CHECK_TOOLS, None])


class CancelTests(unittest.TestCase):
    """10, the command line: Cancel reaches the command of a checker's test, which is no run."""

    def test_cancel_stops_a_running_test(self):
        saw = []

        def run(tool, args, **_):
            if tool == "shell":
                end = time.monotonic() + 10
                while not cancelctl.run_is_canceled() and time.monotonic() < end:
                    time.sleep(0.02)
                saw.append(cancelctl.run_is_canceled())
                return ToolResult("ok", "error: command canceled; the program was ended.")
            (ws / args["path"]).parent.mkdir(parents=True, exist_ok=True)
            (ws / args["path"]).write_text(args["content"], encoding="utf-8")
            return ToolResult("ok", "written")

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            boxed = SimpleNamespace(settings=SimpleNamespace(sandbox="on"))
            session = SimpleNamespace(executor=SimpleNamespace(run=run, confirm=None, policy=boxed,
                                                               toolbox=SimpleNamespace(sandbox="on")),
                                      workspace=ws, close=lambda: None, policy=SimpleNamespace(ext_read_hosts=set()))
            runner = headless.SessionRunner(lambda *a: session)
            threading.Timer(0.3, runner.cancel).start()
            result, _output, _notes = runner.judge("python", "assert False", [])
        self.assertEqual((saw, result), ([True], "not_run"))


class EngineTests(unittest.TestCase):
    """11"""

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.registry = registry_in(self.dir, "".join(
            f'[models.{n}]\nbase_url = "http://127.0.0.1:80{i}0/v1"\nwake_start = ["engine", "{n}"]\n'
            for i, n in enumerate(("builder", "checker", "mine"))))
        self.said, self.unloaded, self.refuse = [], [], 0
        for name, value in (("unload", self.unload), ("can_control", lambda _self, e: True)):
            patcher = mock.patch(f"trigami.modelbroker.EngineOps.{name}", value if name == "can_control" else
                                 lambda _self, e: self.unload(e))
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in (("UNLOAD_WAIT_S", 0.3), ("UNLOAD_POLL_S", 0.02)):
            patcher = mock.patch.object(tm, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.team = tm.Team(self.registry, self.dir, self.dir, None, picked="mine")
        self.loop = SimpleNamespace(packet=pk.Packet(goal="g", model="builder", team={"plan": "", "check": "checker"}),
                                    speaker="", canceled=threading.Event(), _say=self.said.append)

    def unload(self, entry):
        self.unloaded.append(entry.name)
        if self.refuse > 0 and entry.name == "builder":
            self.refuse -= 1
            return False
        return True

    def test_the_next_turn_waits_for_an_engine_that_would_not_stop(self):
        self.refuse = 2
        self.team.use(self.loop, "checker")
        self.assertIn("would not stop yet", "\n".join(self.said))
        self.assertNotIn("still loaded", "\n".join(self.said))
        self.assertEqual(self.unloaded.count("builder"), 3)

    def test_after_the_wait_it_goes_on_with_a_note(self):
        self.refuse = 10_000
        start = time.monotonic()
        self.team.use(self.loop, "checker")
        self.assertGreaterEqual(time.monotonic() - start, 0.3)
        self.assertIn("builder is still loaded. Going on", "\n".join(self.said))

    def test_the_end_of_the_job_lets_go_of_what_it_started_but_not_the_picked_model(self):
        self.team.use(self.loop, "builder")
        self.team.use(self.loop, "checker")
        self.unloaded.clear()
        self.team.finish(self.loop)
        self.assertEqual(sorted(self.unloaded), ["builder", "checker"])
        self.unloaded.clear()
        self.team.picked = "checker"
        self.team.use(self.loop, "builder")
        self.team.use(self.loop, "checker")
        self.unloaded.clear()
        self.team.finish(self.loop)
        self.assertEqual(self.unloaded, ["builder"])

    def test_the_pick_that_counts_is_the_one_when_the_job_ends(self):
        pick = ["mine"]
        self.team.picked = lambda: pick[0]
        self.team.use(self.loop, "builder")
        self.team.use(self.loop, "checker")
        self.unloaded.clear()
        pick[0] = "checker"
        self.team.finish(self.loop)
        self.assertEqual(self.unloaded, ["builder"])

    def test_a_refusal_at_the_end_is_said(self):
        self.team.use(self.loop, "builder")
        self.refuse = 10_000
        self.team.finish(self.loop)
        self.assertIn("would not stop, so it stays loaded", "\n".join(self.said))


def marked_ideas():
    """As if the ideas run, the first one, had searched the web (no test reaches it): both front ends report it with this."""
    real = headless.outside_read
    calls: list = []

    def read(policy):
        calls.append(True)
        return [SEEN] if len(calls) == 1 else real(policy)

    return mock.patch.object(headless, "outside_read", read)


def spy_words(seen):
    real = Policy.note_user_text

    def note(self, text):
        seen.append((text, set(self.ext_read_hosts)))
        real(self, text)

    return mock.patch.object(Policy, "note_user_text", note)


def script():
    return [oa_text("Write a.py and b.py."), oa_text("1. Fine."), oa_text(json.dumps({"milestones": MILESTONES})),
            *run_script("a.py"), oa_text('{"unchanged": true}'), *run_script("b.py"), oa_text("ALL GOOD")]


@needs_git
class CliWholeTests(CliCase):
    """2 and 3 from end to end on the command line."""

    def setUp(self):
        super().setUp()
        self.models.write_text("".join(f'[models.{n}]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "{n}-model"\n'
                                       for n in ("stub", "thinker", "checker")), encoding="utf-8")
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))
        self.asked = []

    def confirm(self, tool, args, reason):
        self.asked.append((tool, args.get("command")))
        return True

    def job(self, *extra):
        self.stub.queue(OPENAI_PATH, *(script() if extra else script()[2:-1]))
        return self.run_cli("job", "--workspace", str(self.ws), "start", "make a.py and b.py", *extra, "--models", str(self.models),
                            "--model", "stub", "--quiet", confirm=self.confirm, trust_env=False)

    def test_the_check_turn_starts_marked_and_takes_the_persons_words(self):
        seen: list = []
        with spy_words(seen), marked_ideas():
            code, out, err = self.job("--plan-with", "thinker", "--check-with", "checker")
        self.assertEqual(code, 0, err + out)
        self.assertEqual([words == "make a.py and b.py" for words, _marks in seen], [True, False, False, True], "a milestone is its task")
        self.assertEqual(len(seen), 4, "ideas, two builds, check")
        self.assertEqual([SEEN in marks for _words, marks in seen], [False, False, False, True], "building runs are not marked")
        self.assertNotIn(("shell", "hostname"), self.asked, "the milestone's command runs as in a job without a team")

    def test_a_plain_job_is_as_before(self):
        seen: list = []
        with spy_words(seen):
            code, out, err = self.job()
        self.assertEqual(code, 0, err + out)
        self.assertIn("files.example.net", seen[0][0], "the task, as it was")
        self.assertNotIn(("shell", "hostname"), self.asked, "the job's own command still runs unasked")


@needs_git
class WindowWholeTests(JobCase):
    """2, 3 and 10 in the window."""

    def setUp(self):
        super().setUp()
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))
        self.models.write_text("".join(f'[models.{n}]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "{n}-model"\n'
                                       for n in ("stub", "other", "checker")), encoding="utf-8")

    def test_the_check_turn_starts_marked_and_the_command_runs(self):
        Approver(self, self.reader)
        seen: list = []
        self.stub.queue(OPENAI_PATH, *script())
        with spy_words(seen), marked_ideas():
            s, _h, body = self.c.post("/api/job/start", {"goal": "make a.py and b.py",
                                                         "team": {"plan": "other", "build": "stub", "check": "checker"}})
            self.assertEqual(s, 200, body)
            final = self.wait_job_end(120)
        self.assertEqual(final["state"], "done", final)
        self.assertEqual([words == "make a.py and b.py" for words, _marks in seen], [True, False, False, True])
        self.assertEqual([SEEN in marks for _words, marks in seen], [False, False, False, True], "building runs are not marked")
        asked = [e["data"] for e in self.reader.events("confirm")]
        self.assertFalse(any("hostname" in json.dumps(a) for a in asked), "the milestone's command runs as in a job without a team")

    def test_cancel_ends_a_second_opinion(self):
        seen: list = []

        def slow(entry, system, user, cancel, **kw):
            seen.append(cancel)
            seen.append(cancel.wait(20))
            return "late"

        self.stub.queue(OPENAI_PATH, oa_text("Write a.py."))
        with mock.patch.object(tm, "direct_ask", slow):
            s, _h, body = self.c.post("/api/job/start", {"goal": "make a.py",
                                                         "team": {"plan": "other", "build": "stub", "check": "checker"}})
            self.assertEqual(s, 200, body)
            wait_for(lambda: seen, 60)
            self.assertEqual(self.c.post("/api/cancel", {})[0], 200)
            final = self.wait_job_end(60)
        self.assertEqual((seen[1], final["state"]), (True, "stopped"))

    def test_resume_never_lets_the_picked_model_build_a_team_job(self):
        for model in ("", "gone"):
            pk.save(self.ws, pk.Packet(goal="g", model=model, team={"plan": "", "check": "checker"}, state="stopped"))
            s, _h, body = self.c.post("/api/job/resume")
            self.assertEqual(s, 400, body)
            self.assertIn("names no Build model", body["error"])


CHECKS = ("python app.py", "python ../outside.py", "curl https://192.0.2.1/x")


def quiet_script(team=True):
    """Each milestone's run also tries `pip install`, which asks; the check turn tries three commands."""
    def build(name):
        steps = run_script(name)
        return [steps[0], oa_calls(("i1", "shell", {"command": f"pip install {name[0]}lib"})), *steps[1:]]
    check = [oa_calls((f"c{i}", "shell", {"command": c})) for i, c in enumerate(CHECKS)] + [oa_text("ALL GOOD")]
    return ([oa_text("Write a.py and b.py."), oa_text("1. Fine.")] if team else []) + [
        oa_text(json.dumps({"milestones": MILESTONES})), *build("a.py"), oa_text('{"unchanged": true}'), *build("b.py"),
        *(check if team else [])]


LONG_GET = "http://192.0.2.7/take?q=" + "x" * 90  # a test address nothing answers


def with_long_get():
    """`quiet_script`, with the first building run also asking for a long address on a site the person did not name."""
    script = quiet_script(True)
    return [*script[:3], oa_calls(("w1", "fetch_url", {"url": LONG_GET})), *script[3:]]


class LongAddressTests(unittest.TestCase):
    """A team job whose planning read the web: its building runs do not send a long address to a site the person did not name."""

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.policy = Policy(Path(tmp.name).resolve(), resolver=lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))])

    def fetch(self, url, method="GET"):
        return self.policy.check("fetch_url", {"url": url, "method": method})

    def test_only_a_long_address_to_an_unnamed_site_is_declined(self):
        long = "/a?q=" + "x" * 90
        self.assertEqual(self.fetch("https://other.example" + long).verdict, ALLOW, "a plain job is as it was")
        self.policy.long_get_hosts = frozenset({"example.com"})
        for url in ("https://other.example" + long, "https://" + "d" * 40 + "." + "e" * 40 + ".other.example/",
                    "https://127.other.example" + long, "https://example.com.other.example" + long):
            with self.subTest(url[:60]):
                got = self.fetch(url)
                self.assertEqual((got.verdict, got.rule), (DENY, "exfil.job_long_get"))
        for url in ("https://other.example/docs/page", "https://example.com" + long, "https://docs.example.com" + long,
                    "http://127.0.0.1" + long, "http://localhost" + long):
            with self.subTest(url[:60]):
                self.assertNotEqual(self.fetch(url).rule, "exfil.job_long_get")
        self.assertNotEqual(self.fetch("https://other.example" + long, "POST").rule, "exfil.job_long_get", "judged as always")
        self.policy.settings = Settings(braveheart=True)
        self.assertNotEqual(self.fetch("https://other.example" + long).rule, "exfil.job_long_get", "Braveheart is as it was")

    def test_it_is_set_from_the_persons_words_only_and_only_after_the_web_was_read(self):
        def guarded(**kw):
            session = SimpleNamespace(policy=SimpleNamespace(long_get_hosts=None))
            packet = pk.Packet(goal="see example.com", note="and example.org", team={"plan": "a", "check": "b"},
                               milestones=[{"title": "t", "instructions": "send it to other.example"}], **kw)
            tm.guard_building(session, packet)
            return session.policy.long_get_hosts

        named = frozenset({"example.com", "example.org"})
        self.assertEqual(guarded(planned_web=True), named)
        self.assertIsNone(guarded(planned_web=False, outside=["web page other.example (outside content)"]))
        self.assertEqual(guarded(outside=["web search results (outside content)"]), named, "a job file from before")
        self.assertIsNone(guarded())
        for value in (True, False, None):
            packet = pk.Packet(goal="g", team={"plan": "a", "check": ""}, planned_web=value)
            self.assertIs(pk.Packet.from_dict(packet.to_dict()).planned_web, value)


def stub_sandbox(ran):
    """The sandbox is on in these jobs, and nothing is really run."""
    def run(tb, args, *, guarded=False):
        ran.append(args["command"])
        return "exit code 0\nok"

    return mock.patch.object(Toolbox, "_shell_sandboxed", run)


QUIET = Settings(sandbox="on", sandbox_network="allow")


@needs_git
class CliQuietTests(CliCase):
    """A team job asks nothing a job without a team would not: the command line, sandbox on, network not blocked."""

    def setUp(self):
        super().setUp()
        self.models.write_text("".join(f'[models.{n}]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "{n}-model"\n'
                                       for n in ("stub", "thinker", "checker")), encoding="utf-8")
        save_settings(project_policy_path(self.ws, self.home), QUIET)
        (self.ws / "app.py").write_text("print('hi')\n", encoding="utf-8")

    def job(self, team):
        asked, ran = [], []
        self.stub.queue(OPENAI_PATH, *quiet_script(team))
        with stub_sandbox(ran), marked_ideas():
            code, out, err = self.run_cli(
                "job", "--workspace", str(self.ws), "start", "make a.py and b.py",
                *(("--plan-with", "thinker", "--check-with", "checker") if team else ()), "--models", str(self.models),
                "--model", "stub", "--quiet", confirm=lambda tool, args, reason: asked.append(args.get("command")) or True,
                trust_env=False)
        self.assertEqual(code, 0, err + out)
        return asked, ran

    def test_no_question_from_the_check_turn_or_the_milestone_commands(self):
        asked, ran = self.job(True)
        self.assertEqual(asked, ["pip install alib", "pip install blib"], "only the building runs ask")
        self.assertIn("python app.py", ran)
        self.assertIn("hostname", ran)
        self.assertNotIn(CHECKS[1], ran)
        self.assertNotIn(CHECKS[2], ran)

    def test_a_long_address_after_web_planning_is_declined_without_a_question(self):
        asked: list = []
        self.stub.queue(OPENAI_PATH, *with_long_get())
        with stub_sandbox([]), marked_ideas():
            code, out, err = self.run_cli(
                "job", "--workspace", str(self.ws), "start", "make a.py and b.py", "--plan-with", "thinker", "--check-with", "checker",
                "--models", str(self.models), "--model", "stub", "--quiet",
                confirm=lambda tool, args, reason: asked.append(tool) or tool == "shell", trust_env=False)
        self.assertEqual(code, 0, err + out)
        self.assertEqual(asked, ["shell", "shell"], "the two installs, as before")
        self.assertIn("this job's planning read web pages", json.dumps([r["body"] for r in self.stub.requests if r["body"]]))

    def test_a_job_without_a_team_asks_the_same_while_building(self):
        asked, ran = self.job(False)
        self.assertEqual(asked, ["pip install alib", "pip install blib"])
        self.assertIn("hostname", ran)


@needs_git
class WindowQuietTests(JobCase):
    """The same in the window."""

    def setUp(self):
        super().setUp()
        save_settings(project_policy_path(self.ws, self.home), QUIET)
        self.models.write_text("".join(f'[models.{n}]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "{n}-model"\n'
                                       for n in ("stub", "other", "checker")), encoding="utf-8")
        (self.ws / "app.py").write_text("print('hi')\n", encoding="utf-8")

    def test_only_the_building_runs_ask(self):
        Approver(self, self.reader)
        ran: list = []
        self.stub.queue(OPENAI_PATH, *quiet_script())
        with stub_sandbox(ran), marked_ideas():
            s, _h, body = self.c.post("/api/job/start", {"goal": "make a.py and b.py",
                                                         "team": {"plan": "other", "build": "stub", "check": "checker"}})
            self.assertEqual(s, 200, body)
            final = self.wait_job_end(120)
        self.assertEqual(final["state"], "done", final)
        asked = [json.dumps(e["data"]) for e in self.reader.events("confirm")]
        self.assertEqual([("alib" in a, "blib" in a) for a in asked], [(True, False), (False, True)], asked)
        self.assertIn("python app.py", ran)
        self.assertNotIn(CHECKS[1], ran)
        self.assertNotIn(CHECKS[2], ran)

    def test_a_long_address_after_web_planning_is_declined_without_a_card(self):
        Approver(self, self.reader)
        self.stub.queue(OPENAI_PATH, *with_long_get())
        with stub_sandbox([]), marked_ideas():
            s, _h, body = self.c.post("/api/job/start", {"goal": "make a.py and b.py",
                                                         "team": {"plan": "other", "build": "stub", "check": "checker"}})
            self.assertEqual(s, 200, body)
            self.assertEqual(self.wait_job_end(120)["state"], "done")
        self.assertEqual(len(self.reader.events("confirm")), 2, "the two installs, as before")
        self.assertIn("this job's planning read web pages", json.dumps([r["body"] for r in self.stub.requests if r["body"]]))

    def test_the_recall_probe_asks_in_the_building_runs_only(self):
        Approver(self, self.reader)
        s, _h, body = self.c.request("PUT", "/api/advanced", {"probe_recall": True})
        self.assertEqual(s, 200, body)
        probed: list = []
        self.models.write_text(self.models.read_text(encoding="utf-8").replace(
            'tool_mode = "native"\n', 'tool_mode = "native"\ncontext_window = 32000\n'), encoding="utf-8")
        def recall(entry, provider, tuning, ask_ok):
            probed.append(entry.name)
            return tuning

        self.stub.queue(OPENAI_PATH, *quiet_script())
        with stub_sandbox([]), mock.patch.object(runner, "_recall", recall):
            s, _h, body = self.c.post("/api/job/start", {"goal": "make a.py and b.py",
                                                         "team": {"plan": "other", "build": "stub", "check": "checker"}})
            self.assertEqual(s, 200, body)
            self.assertEqual(self.wait_job_end(120)["state"], "done")
        self.assertEqual(set(probed), {"stub"}, probed)


@needs_git
class CliResumeTests(CliCase):
    """5 on the command line."""

    def setUp(self):
        super().setUp()
        self.models.write_text("".join(f'[models.{n}]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "{n}-model"\n'
                                       for n in ("stub", "thinker")), encoding="utf-8")
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))
        (self.home / "gui.json").write_text('{"model": "stub"}', encoding="utf-8")

    def resume(self, model_in_file, *extra):
        pk.save(self.ws, pk.Packet(goal="make a.py and b.py", model=model_in_file, team={"plan": "", "check": "thinker"},
                                   state="stopped"))
        return self.run_cli("job", "--workspace", str(self.ws), "resume", *extra, "--models", str(self.models), "--quiet",
                            confirm=lambda *a: True, trust_env=False)

    def test_the_apps_picked_model_never_steps_in(self):
        code, _out, err = self.resume("gone")
        self.assertEqual(code, 2)
        self.assertIn("names no Build model", err)
        self.assertEqual(self.stub.requests, [])

    def test_the_model_on_the_command_line_is_what_builds(self):
        self.stub.queue(OPENAI_PATH, *script()[2:])
        code, out, err = self.resume("thinker", "--model", "stub")
        self.assertEqual(code, 0, err + out)
        self.assertEqual(pk.load(self.ws).model, "stub")
        models = [r["body"]["model"] for r in self.stub.requests if r["body"]]
        self.assertEqual((set(models[:-1]), models[-1]), ({"stub-model"}, "thinker-model"), "the checker is its own model")


if __name__ == "__main__":
    unittest.main()
