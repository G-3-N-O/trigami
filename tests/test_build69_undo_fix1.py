"""Build 69 fix round F1 for undo (B3): secrets stay out of the store, a person's own edits during a run are not undone,
restore re-checks links, the store is private on Mac and Linux, copies are reused only when they still match, caps and pruning."""
import hashlib
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import undo

from .test_build69_undo import Base, shell_write


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def all_blobs(home: Path) -> dict:
    out = {}
    for p in (home / "undo").rglob("blobs/*/*"):
        out[p.name] = p.read_bytes()
    return out


def age(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


class SecretsTests(Base):
    NAMES = [".env", ".env.local", "server.pem", "tls.key", "cert.p12", "cert.pfx", "id_rsa", "id_ed25519", "id_ecdsa_sk",
             "aws_credentials.json", ".git-credentials", ".netrc", "_netrc", ".pgpass", ".htpasswd", "prod.tfstate"]
    DIRS = [".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker"]

    def test_skip_name(self):
        for n in self.NAMES + self.DIRS:
            self.assertTrue(undo._skip_name(n, False), n)
        for n in ("id_card.txt", "notes.txt", "keyboard.py", "environment.md", "main.py"):
            self.assertFalse(undo._skip_name(n, False), n)

    def test_secrets_are_never_copied_into_the_store(self):
        for n in self.NAMES:
            (self.root / n).write_text("SECRET-" + n, encoding="utf-8")
        for d in self.DIRS:
            (self.root / d).mkdir()
            (self.root / d / "config").write_text("SECRET-" + d, encoding="utf-8")
        (self.root / "ok.txt").write_text("fine", encoding="utf-8")
        self.start()
        self.tb.shell(shell_write("out.txt", "x"))
        self.end()
        blobs = all_blobs(self.home)
        self.assertIn(sha(b"fine"), blobs)
        for data in blobs.values():
            self.assertNotIn(b"SECRET", data)
        index = (next((self.home / "undo").glob("*/index.json"))).read_text(encoding="utf-8")
        self.assertNotIn("SECRET", index)
        for n in self.NAMES + self.DIRS:
            self.assertNotIn(f'"{n}"', index)

    def test_a_secret_is_not_restored_even_if_a_manifest_names_it(self):
        self.assertFalse(undo._rel_ok(".ssh/config"))
        self.assertFalse(undo._rel_ok("deploy/id_rsa"))


class PruneTests(Base):
    def store(self):
        st = undo._Store(self.root)
        st.blobs.mkdir(parents=True)
        return st

    def blob(self, st, data: bytes, old: float):
        d = sha(data)
        st.put(d, data)
        age(st.blob_path(d), old)
        return d

    def test_unreferenced_unindexed_copies_always_go(self):
        st = self.store()
        orphan = self.blob(st, b"orphan", 2 * 3600)
        young = self.blob(st, b"young", 60)  # inside the grace period: a live run may not have named it yet
        st.prune()
        self.assertFalse(st.has(orphan))
        self.assertTrue(st.has(young))

    def test_indexed_copies_older_than_30_days_go_and_younger_stay(self):
        st = self.store()
        old = self.blob(st, b"old one", 31 * 86400)
        mid = self.blob(st, b"mid one", 5 * 86400)
        st.save_index({"a.txt": [7, 1, old, "q"], "b.txt": [7, 2, mid, "q"]})
        st.prune()
        self.assertFalse(st.has(old))
        self.assertTrue(st.has(mid))

    def test_copies_a_run_names_stay(self):
        st = self.store()
        d = self.blob(st, b"kept by a run", 10 * 86400)
        st.save("r1", {"run": "r1", "root": undo._norm(self.root), "files": {"a.txt": {"before": d, "left": None}}})
        st.prune()
        self.assertTrue(st.has(d))

    def test_index_entries_for_secret_names_are_dropped_with_their_copies(self):
        st = self.store()
        d = self.blob(st, b"SECRET", 2 * 3600)
        st.save_index({".env": [6, 1, d, "q"]})
        st.prune()
        self.assertFalse(st.has(d))
        self.assertEqual(st.load_index(), {})

    def test_total_cap_across_projects_shrinks_the_least_recently_used(self):
        stores = []
        for i, key in enumerate(("p1", "p2")):
            st = undo._Store(None, self.home / "undo" / key)
            data = bytes([i]) * 100
            d = sha(data)
            st.put(d, data)
            age(st.blob_path(d), 2 * 3600)
            st.save("r1", {"run": "r1", "root": "x", "files": {"a.txt": {"before": d, "left": None}}})
            stores.append((st, d))
        age(stores[0][0].manifest_path("r1"), 3600)  # p1 was used longer ago
        with mock.patch.object(undo, "TOTAL_CAP", 150):
            undo.prune_all()
        self.assertFalse(stores[0][0].has(stores[0][1]))
        self.assertTrue(stores[1][0].has(stores[1][1]))

    def test_prune_all_with_no_store_is_quiet(self):
        undo.prune_all()


class UserEditTests(Base):
    def test_a_manual_edit_between_commands_is_not_this_runs_change(self):
        (self.root / "mine.txt").write_text("original", encoding="utf-8")
        time.sleep(0.05)
        self.start()
        self.tb.shell(shell_write("made.txt", "a"))
        # the person edits another file while the run is going; the edit lands well outside every command window
        (self.root / "mine.txt").write_text("my edit", encoding="utf-8")
        age(self.root / "mine.txt", 300)
        self.tb.shell(shell_write("made2.txt", "b"))
        self.end()
        man = undo._Store(self.root).load("run1")
        self.assertNotIn("mine.txt", man["files"])
        self.assertIn("made.txt", man["files"])
        undo.undo_run(self.root, "run1")
        self.assertEqual(self.read("mine.txt"), "my edit")
        self.assertFalse((self.root / "made.txt").exists())

    def test_a_manual_edit_after_the_last_command_is_not_undone(self):
        self.start()
        self.tb.shell(shell_write("made.txt", "from the run"))
        self.end_edit = None
        (self.root / "made.txt").write_text("edited by me", encoding="utf-8")
        age(self.root / "made.txt", -600)  # modified time well after the command
        self.end()
        res = undo.undo_run(self.root, "run1")
        self.assertEqual(res["kept"], ["made.txt"])
        self.assertEqual(self.read("made.txt"), "edited by me")
        undo.undo_run(self.root, "run1", paths=["made.txt"], also_later=True)  # only when the person says so
        self.assertFalse((self.root / "made.txt").exists())

    def test_a_person_edit_after_a_command_then_a_second_command_keeps_the_edit_as_the_start(self):
        (self.root / "f.txt").write_text("v0", encoding="utf-8")
        time.sleep(0.05)
        self.start()
        self.tb.shell(shell_write("other.txt", "o"))
        (self.root / "f.txt").write_text("v1 mine", encoding="utf-8")
        age(self.root / "f.txt", 300)
        self.tb.shell(shell_write("f.txt", "v2 run"))
        self.end()
        undo.undo_run(self.root, "run1")
        self.assertEqual(self.read("f.txt"), "v1 mine")  # back to how it was when the run touched it, not to v0


class LinkTests(Base):
    def test_a_folder_that_turns_into_a_link_while_restoring_stops_the_restore(self):
        (self.root / "a" / "b").mkdir(parents=True)
        (self.root / "a" / "b" / "f.txt").write_text("old", encoding="utf-8")
        self.start()
        self.tb._seen.clear()
        self.tb.read_file({"path": "a/b/f.txt"})
        self.write("a/b/f.txt", "new")
        self.end()
        import shutil
        shutil.rmtree(self.root / "a" / "b")
        real = undo._is_link

        def fake(path):  # the folder "b" is a link as soon as it exists again (as if swapped in during the restore)
            return Path(path).name == "b" and os.path.exists(path) or real(path)
        written = []
        with mock.patch.object(undo, "_is_link", fake), mock.patch.object(undo, "_atomic_write", lambda *a, **k: written.append(a)):
            res = undo.undo_run(self.root, "run1", also_later=True)
        self.assertEqual(written, [])
        self.assertTrue(any("link" in s for s in res["skipped"]), res)
        self.assertEqual(res["restored"], [])

    def test_folders_are_made_one_at_a_time_with_a_check_after_each(self):
        calls = []
        real = undo._is_link

        def fake(path):
            calls.append(Path(path).name)
            return Path(path).name == "mid" and os.path.exists(path) or real(path)
        with mock.patch.object(undo, "_is_link", fake):
            with self.assertRaises(undo.UndoError):
                undo._make_folders(self.root, self.root / "top" / "mid" / "leaf")
        self.assertTrue((self.root / "top").is_dir())
        self.assertFalse((self.root / "top" / "mid" / "leaf").exists())  # never reached the folder under the link

    def test_normal_restore_into_a_removed_folder_still_works(self):
        (self.root / "a" / "b").mkdir(parents=True)
        (self.root / "a" / "b" / "f.txt").write_text("old", encoding="utf-8")
        self.start()
        self.tb._seen.clear()
        self.tb.read_file({"path": "a/b/f.txt"})
        self.write("a/b/f.txt", "new")
        self.end()
        import shutil
        shutil.rmtree(self.root / "a")
        res = undo.undo_run(self.root, "run1", also_later=True)
        self.assertEqual(res["restored"], ["a/b/f.txt"])
        self.assertEqual(self.read("a/b/f.txt"), "old")


class PrivateStoreTests(Base):
    def test_store_folders_and_files_are_made_owner_only(self):
        modes = {"open": [], "mkdir": []}
        real_open, real_mkdir = os.open, os.mkdir

        def spy_open(path, flags, mode=0o777, *a, **k):
            modes["open"].append((str(path), mode))
            return real_open(path, flags, mode, *a, **k)

        def spy_mkdir(path, mode=0o777, *a, **k):
            modes["mkdir"].append((str(path), mode))
            return real_mkdir(path, mode, *a, **k)
        (self.root / "f.txt").write_text("x", encoding="utf-8")
        with mock.patch.object(undo, "_POSIX", True), mock.patch.object(os, "open", spy_open), mock.patch.object(os, "mkdir", spy_mkdir):
            self.start()
            self.tb.shell(shell_write("g.txt", "y"))
            self.end()
        store_opens = [m for p, m in modes["open"] if os.sep + "undo" + os.sep in p]
        store_mkdirs = [m for p, m in modes["mkdir"] if os.sep + "undo" in p]
        self.assertTrue(store_opens)
        self.assertTrue(store_mkdirs)
        self.assertTrue(all(m == 0o600 for m in store_opens), store_opens)
        self.assertTrue(all(m == 0o700 for m in store_mkdirs), store_mkdirs)

    def test_restored_project_files_do_not_become_private(self):
        with mock.patch.object(undo, "_POSIX", True), mock.patch.object(os, "open", wraps=os.open) as op:
            (self.root / "a.txt").write_text("old", encoding="utf-8")
            self.start()
            self.tb._seen.clear()
            self.tb.read_file({"path": "a.txt"})
            self.write("a.txt", "new")
            self.end()
            op.reset_mock()
            undo.undo_run(self.root, "run1")
        restore_opens = [c for c in op.call_args_list if str(c.args[0]).startswith(str(self.root))]
        self.assertTrue(all(len(c.args) < 3 or c.args[2] != 0o600 for c in restore_opens))

    @unittest.skipIf(os.name == "nt", "file modes are a Mac and Linux thing")
    def test_real_modes_on_posix(self):
        self.start()
        self.tb.shell(shell_write("g.txt", "y"))
        self.end()
        base = self.home / "undo"
        for p in [base, *base.rglob("*")]:
            if p.name.startswith("."):
                continue
            expect = 0o700 if p.is_dir() else 0o600
            self.assertEqual(p.stat().st_mode & 0o777, expect, p)


class QuickHashTests(Base):
    def test_same_size_and_mtime_but_different_start_is_not_reused(self):
        f = self.root / "f.txt"
        f.write_text("aaaa", encoding="utf-8")
        st0 = f.stat()
        self.start()
        self.tb.shell(shell_write("one.txt", "1"))
        self.end()
        f.write_text("bbbb", encoding="utf-8")
        os.utime(f, ns=(st0.st_atime_ns, st0.st_mtime_ns))
        self.assertEqual(f.stat().st_size, st0.st_size)
        self.start("run2")
        self.tb.shell(shell_write("two.txt", "2"))
        self.end("run2")
        self.assertTrue(undo._Store(self.root).has(sha(b"bbbb")))
        entry = undo._Store(self.root).load_index()["f.txt"]
        self.assertEqual(entry[2], sha(b"bbbb"))
        self.assertEqual(len(entry), 4)

    def test_an_unchanged_file_is_reused_without_a_new_copy(self):
        (self.root / "f.txt").write_text("same", encoding="utf-8")
        self.start()
        self.tb.shell(shell_write("one.txt", "1"))
        self.end()
        with mock.patch.object(undo, "_save_blob", wraps=undo._save_blob) as sb:
            self.start("run2")
            self.tb.shell(shell_write("two.txt", "2"))
            self.end("run2")
        saved = [c for c in sb.call_args_list if c.args[1] == b"same"]
        self.assertEqual(saved, [])


class StartHookTests(unittest.TestCase):
    def test_launch_starts_the_prune(self):
        src = (Path(__file__).resolve().parents[1] / "trigami" / "ui" / "launch.py").read_text(encoding="utf-8")
        self.assertIn("_undo.prune_all", src)


if __name__ == "__main__":
    unittest.main()
