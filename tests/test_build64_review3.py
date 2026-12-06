"""Build 64, third review: own_hardware is local-only (R1), a trusted camera never saves a person (R2), git config and hooks taint (Low)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_build64_pictures import Base, jpeg_with_exif, solid_png
from tests.ui_harness import GuiCase
from trigami import memory_pictures as mp
from trigami import wisdom_learn
from trigami.ui.store import ENTRY_KEYS
from ._pro import needs_pro

REMOTE = "trigami.ui.console_link.request_is_remote"


class OwnHardwareRouteTests(GuiCase):
    def body(self, name, **over):
        _s, _h, out = self.c.get("/api/models")
        row = next(e for e in out["entries"] if e["name"] == name)
        body = {k: row[k] for k in ENTRY_KEYS if k in row and row[k] not in (None, "")}
        body.pop("own_hardware", None)
        body.update(over)
        return body

    def put(self, name, body, remote=False):
        with mock.patch(REMOTE, return_value=remote):
            return self.c.put(f"/api/models/{name}", body)[0]

    @needs_pro
    def test_setting_it_or_moving_a_flagged_entry_is_this_computers_screen_only(self):
        base = self.body("other")
        lan = {**base, "base_url": "http://192.168.1.50:8080/v1", "own_hardware": True}
        self.assertEqual(self.put("other", lan, remote=True), 403)  # another device cannot set it
        self.assertEqual(self.put("fresh", {**lan}, remote=True), 403)  # nor create an entry that has it
        self.assertEqual(self.put("other", lan, remote=False), 200)  # this computer can
        _s, _h, out = self.c.get("/api/models")
        view = next(e for e in out["entries"] if e["name"] == "other")
        self.assertIs(view["own_hardware"], True)  # shown in the model's view
        moved = {**lan, "base_url": "http://192.168.1.99:8080/v1"}
        self.assertEqual(self.put("other", moved, remote=True), 403)  # another device cannot point a flagged entry elsewhere
        self.assertEqual(self.put("other", {**moved, "protocol": "anthropic"}, remote=True), 403)
        self.assertEqual(self.put("other", {**lan, "own_hardware": False}, remote=True), 403)  # nor clear it
        self.assertEqual(self.put("other", {**lan, "timeout": 99}, remote=True), 200)  # an unrelated edit of the entry is fine
        # the editor leaves the flag out of its body: a save from this computer keeps it
        plain = {k: v for k, v in lan.items() if k != "own_hardware"}
        self.assertEqual(self.put("other", {**plain, "timeout": 77}, remote=False), 200)
        _s, _h, out = self.c.get("/api/models")
        self.assertIs(next(e for e in out["entries"] if e["name"] == "other")["own_hardware"], True)
        self.assertEqual(self.put("other", {**plain, "base_url": "http://192.168.1.77:8080/v1"}, remote=False), 200)
        self.assertEqual(self.put("other", {**plain, "own_hardware": "yes"}, remote=False), 400)

    @needs_pro
    def test_unrelated_remote_edits_of_an_unflagged_entry_are_unchanged(self):
        base = self.body("other")
        self.assertEqual(self.put("other", {**base, "timeout": 55}, remote=True), 200)
        self.assertEqual(self.put("other", {**base, "base_url": "http://192.168.1.60:1/v1", "timeout": 56}, remote=True), 200)
        self.assertEqual(self.put("other", {**base, "own_hardware": False}, remote=True), 200)  # not setting it


class CameraKindTests(Base):
    def test_a_camera_never_saves_a_person_and_never_takes_a_users_name(self):
        src = "camera:cam"
        mp.save_picture(self.home, solid_png(), "Max", "person")  # the user's own
        mp.save_picture(self.home, solid_png(), "Luna", "pet")
        mp.save_picture(self.home, solid_png(), "Dock", "thing")
        for name, kind in (("Max", "person"), ("Max", "thing"), ("max", "place"), ("  MAX ", "pet"), ("\uff2dax", "thing"),  # fullwidth S
                           ("Luna", "thing"), ("Luna", "place"), ("dock", "pet"), ("Newcomer", "person")):
            with self.assertRaises(mp.PictureProblem, msg=f"{name}/{kind}"):
                mp.save_picture(self.home, solid_png(21, 20), name, kind, source=src)
        mp.save_picture(self.home, solid_png(22, 20), "luna", "pet", source=src)  # the same kind as the user's: fine
        mp.save_picture(self.home, solid_png(23, 20), "Hallway", "place", source=src)
        self.assertEqual({p["name"] for p in mp.list_pictures(self.home) if p["source"] == src}, {"luna", "Hallway"})

    def test_the_tool_says_so(self):
        folder = self.camera_folder("vac")
        (folder / "x.jpg").write_bytes(jpeg_with_exif())
        mp.add_camera(self.home, "cam", str(folder), self.ws)
        spec = mp.make_spec(self.home, None, None, None, self.ws, {})
        self.assertIn("never a person", spec.parameters["properties"]["kind"]["description"])
        self.assertIn("never kept as a person", spec.description)


class NameFoldTests(Base):
    def test_punctuation_and_spacing_cannot_get_around_a_users_person_name(self):
        src = "camera:cam"
        mp.save_picture(self.home, solid_png(), "Max", "person")
        for name in ("Max.", "Max's", "M a x", "m-a-x", "MAX!", "Ma_x"):
            with self.assertRaises(mp.PictureProblem, msg=name):
                mp.save_picture(self.home, solid_png(21, 20), name, "thing", source=src)
        mp.save_picture(self.home, solid_png(22, 20), "Samba", "thing", source=src)  # a different name

    def test_references_match_names_by_the_same_folding(self):
        mp.save_picture(self.home, solid_png(), "Max", "person")
        mp.save_picture(self.home, solid_png(21, 20), "Hallway 2", "place")
        key = self.key

        def names(task):
            return [p["name"] for p in mp.choose_references(self.home, key, task)]

        for task in ("is that Max's dog?", "who is M a x here", "MAX, look", "is this max?"):
            self.assertEqual(names(task), ["Max"], task)
        self.assertEqual(names("a sample of sampling"), [])  # not inside another word
        self.assertEqual(names("the hallway-2 looks dark"), ["Hallway 2"])


class OrderBypassTests(Base):
    def test_a_camera_frame_under_a_later_person_name_is_never_a_reference(self):
        src = "camera:cam"
        mp.save_picture(self.home, solid_png(21, 20), "Rex", "pet", source=src)
        mp.save_picture(self.home, solid_png(22, 20), "rex.", "pet", source=src)
        got = mp.save_picture(self.home, solid_png(23, 20), "Rex", "person")  # the user saves Rex as a person afterwards
        self.assertIn("2 camera frames are saved under this name", got["warning"])
        self.assertIn("never be used as references", got["warning"])
        picks = mp.choose_references(self.home, self.key, "is this Rex?")
        self.assertEqual([(p["name"], p["source"]) for p in picks], [("Rex", "user")])
        plain = mp.save_picture(self.home, solid_png(24, 20), "Luna", "pet")
        self.assertNotIn("warning", plain)
        mp.save_picture(self.home, solid_png(25, 20), "Mia", "pet", source=src)  # another pet name: unaffected
        self.assertEqual([p["name"] for p in mp.choose_references(self.home, self.key, "is this Mia?")], ["Mia"])

    def test_a_person_saved_in_another_project_still_blocks_camera_frames(self):
        """Last Low of the re-check: the user person set is built from every scope, so a person saved only in project X keeps
        camera frames of that name out of project Y's references too."""
        src = "camera:cam"
        mp.save_picture(self.home, solid_png(21, 20), "Rex", "pet", source=src)  # global camera frame, saved first
        mp.save_picture(self.home, solid_png(23, 20), "Rex", "person", scope="project:0ff0ff")
        picks = mp.choose_references(self.home, self.key, "is this Rex?")
        self.assertEqual(picks, [])


class GitFilesTaintTests(unittest.TestCase):
    def test_any_git_path_segment_taints_and_a_shell_copy_into_git_counts(self):
        for path in (".git/config.worktree", ".git/modules/x/config", "a/b/.git/hooks/pre-commit", ".git", "x\\.git\\info\\attributes"):
            self.assertFalse(wisdom_learn.write_is_clean({"path": path, "content": "x"}), path)
        for path in (".gitignore", ".gitattributes", "repo.git/x.txt", "src/gitconfig.py"):
            self.assertTrue(wisdom_learn.write_is_clean({"path": path, "content": "x"}), path)
        for cmd in ("cp hook.sh .git/hooks/pre-commit", "copy x .git\\config", "echo x > .git/info/exclude"):
            self.assertFalse(wisdom_learn.shell_is_clean(cmd), cmd)
        self.assertTrue(wisdom_learn.shell_is_clean("echo hello > notes.txt"))
        self.assertTrue(wisdom_learn.shell_is_clean("cp a.txt .gitignore"))


    def test_writes_to_git_config_and_hooks_are_not_clean(self):
        for path in (".git/config", ".git/hooks/pre-commit", "sub/.git/hooks/post-merge", ".git\\config", "C:\\proj\\.git\\hooks\\pre-push"):
            self.assertFalse(wisdom_learn.write_is_clean({"path": path, "content": "x"}), path)
        for path in (".gitignore", "docs/git/config.md", ".github/workflows/ci.yml", "src/config"):
            self.assertTrue(wisdom_learn.write_is_clean({"path": path, "content": "x"}), path)


if __name__ == "__main__":
    unittest.main()
