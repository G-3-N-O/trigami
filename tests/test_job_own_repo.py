"""Build 127: the job's git names the project's own repository on every call. A command that removed `.git/HEAD` must not make git
look upward and commit, reset or clean a repository around the project."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.job import gitops
from trigami.job.gitops import NOT_OWN_REPO, Git, GitError


@unittest.skipUnless(gitops.find_git(), "git is not installed on this computer")
class OwnRepositoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name).resolve() / "parent"
        self.proj = self.parent / "proj"
        self.proj.mkdir(parents=True)
        (self.parent / "theirs.txt").write_text("committed\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("add", "theirs.txt")
        self.git("-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "theirs")
        (self.parent / "theirs.txt").write_text("not committed yet\n", encoding="utf-8")
        (self.parent / "untracked.txt").write_text("new\n", encoding="utf-8")
        (self.proj / "a.txt").write_text("one\n", encoding="utf-8")

    def git(self, *args, cwd=None) -> str:
        return subprocess.run([gitops.find_git(), *args], cwd=str(cwd or self.parent), capture_output=True, text=True, check=True).stdout

    def state(self):
        """What a commit, reset or clean in the parent repository would change."""
        return (self.git("rev-parse", "HEAD"), self.git("diff", "--cached", "--name-only"),
                (self.parent / "theirs.txt").read_text(), (self.parent / "untracked.txt").is_file())

    def assert_refused(self, git, sha):
        for call in (lambda: git.commit_all("a milestone"), lambda: git.rollback(sha)):
            with self.assertRaises(GitError) as caught:
                call()
            self.assertEqual(str(caught.exception), NOT_OWN_REPO)

    def broken(self, damage, fresh: bool):
        git = Git(self.proj)
        sha, created = git.prepare()  # `init` still makes the project its own repository
        self.assertTrue(created and (self.proj / ".git" / "HEAD").is_file())
        before = self.state()
        (self.proj / "a.txt").write_text("two\n", encoding="utf-8")
        damage()
        self.assert_refused(Git(self.proj) if fresh else git, sha)
        self.assertEqual(self.state(), before)
        self.assertEqual((self.proj / "a.txt").read_text(), "two\n")

    def test_no_head_in_the_middle_of_a_job(self):
        self.broken((self.proj / ".git" / "HEAD").unlink, fresh=False)

    def test_no_head_when_a_job_is_resumed(self):
        self.broken((self.proj / ".git" / "HEAD").unlink, fresh=True)

    def test_no_git_folder_at_all(self):
        self.broken(lambda: shutil.rmtree(self.proj / ".git", onexc=_writable), fresh=False)

    def test_a_folder_of_somebody_else_is_still_refused(self):
        git = Git(self.proj)
        git.prepare()
        plain = Git._env

        def other_owner(self_, named=True):
            return dict(plain(self_, named), GIT_TEST_ASSUME_DIFFERENT_OWNER="1")  # git's own switch for its tests

        with mock.patch.object(Git, "_env", other_owner), self.assertRaises(GitError) as caught:
            Git(self.proj).head()
        self.assertIn("safe.directory", str(caught.exception))

    def test_a_pointer_file_is_refused_as_before(self):
        (self.proj / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
        with self.assertRaisesRegex(GitError, "pointer file"):
            Git(self.proj).head()

    def commit_in(self, folder):
        (folder / "f.txt").write_text("f\n", encoding="utf-8")
        self.git("add", "f.txt", cwd=folder)
        self.git("-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "lib", cwd=folder)

    def commit_and_roll_back_around(self, inner):
        git = Git(self.proj)
        sha, _created = git.prepare()
        pointer = (inner / ".git").is_file() and (inner / ".git").read_text()
        (self.proj / "a.txt").write_text("two\n", encoding="utf-8")
        self.assertTrue(git.commit_all("a milestone")[1])
        git.rollback(sha)
        self.assertEqual((self.proj / "a.txt").read_text(), "one\n")
        self.assertEqual((inner / "f.txt").read_text(), "f\n")
        self.assertEqual((inner / ".git").is_file() and (inner / ".git").read_text(), pointer)

    def test_a_nested_repository_is_committed_and_rolled_back_around(self):
        inner = self.proj / "lib"
        inner.mkdir()
        self.git("init", "-q", cwd=inner)
        self.commit_in(inner)
        self.commit_and_roll_back_around(inner)

    def test_a_submodule_with_a_git_file_is_too(self):
        inner = self.proj / "lib"
        self.git("init", "-q", f"--separate-git-dir={self.parent.parent / 'lib.git'}", str(inner))
        self.assertTrue((inner / ".git").is_file())
        self.commit_in(inner)
        self.commit_and_roll_back_around(inner)

    def test_a_linked_worktree_inside_the_project_is_too(self):
        other = self.parent.parent / "other"
        other.mkdir()
        self.git("init", "-q", cwd=other)
        self.commit_in(other)
        inner = self.proj / "wt"
        self.git("worktree", "add", "-q", str(inner), cwd=other)
        self.assertTrue((inner / ".git").is_file())
        (inner / "f.txt").write_text("f\n", encoding="utf-8")  # the line ends as git wrote them may differ
        self.commit_and_roll_back_around(inner)


def _writable(func, path, _exc):  # git's object files are read-only
    import os
    os.chmod(path, 0o666)
    func(path)


if __name__ == "__main__":
    unittest.main()
