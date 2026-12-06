"""Build 64: the second security review's picture and locality findings (N1 to N11). Temp folders and fakes only."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.test_build64_pictures import LOCAL, Base, jpeg_with_exif, solid_png
from trigami import advisor, history, memory_db as mdb, memory_pictures as mp
from trigami.agent import Agent
from trigami.config import Settings, project_key
from trigami.fallback import FallbackProvider
from trigami.providers import AssistantTurn
from trigami.registry import ModelEntry, RegistryError, _parse_entry
from trigami.session import MEMORY_REFUSAL, _ask_for_help_spec
from trigami.ui import models_api

LAN = ModelEntry(name="basalt", base_url="http://192.168.1.50:8080/v1", vision=True)
LAN_OWN = ModelEntry(name="basalt", base_url="http://192.168.1.50:8080/v1", vision=True, own_hardware=True, own_hardware_for="192.168.1.50")


def clean_agent(**kw):
    return SimpleNamespace(wisdom_run=SimpleNamespace(tainted=kw.get("tainted", False)), _written=set(kw.get("written", ())))


class CameraFolderTests(Base):
    """N1: the model can write into projects, tool folders, downloads and the config home, so none of them may be a camera folder."""

    def refused(self, folder):
        with self.assertRaises(mp.PictureProblem, msg=str(folder)):
            mp.add_camera(self.home, "cam", str(folder), self.ws)

    def test_forbidden_places(self):
        self.refused(self.ws)  # the workspace itself
        (self.ws / "sub").mkdir()
        self.refused(self.ws / "sub")  # inside it
        self.refused(self.dir)  # contains it (and the config home)
        self.refused(self.home)
        (self.home / "lessons").mkdir(exist_ok=True)
        self.refused(self.home / "lessons")
        other = self.dir / "otherproject"
        other.mkdir()
        from trigami.ui.projects import ProjectStore
        ProjectStore(self.home).add("Other", str(other))
        self.refused(other)  # a project known to Trigami
        tools = self.dir / "mytools"
        tools.mkdir()
        with mock.patch("trigami.toolfolders.folders", lambda home: [tools]):
            self.refused(tools)
        dl = self.dir / "Downloads"
        (dl / "cam").mkdir(parents=True)
        self.refused(dl)
        self.refused(dl / "cam")  # inside a downloads folder
        prof = self.dir / "profile"
        (prof / "Pictures" / "cam").mkdir(parents=True)
        with mock.patch("pathlib.Path.home", return_value=prof):
            self.refused(prof)  # the user profile root
            self.refused(self.dir)  # holds it
            mp.add_camera(self.home, "ok", str(prof / "Pictures" / "cam"), self.ws)  # inside the profile is fine
        self.refused(Path(self.dir.anchor))  # a drive root

    def test_a_plain_folder_is_accepted_and_rechecked_when_used(self):
        cam = self.camera_folder("vac")
        (cam / "dock.jpg").write_bytes(jpeg_with_exif())
        mp.add_camera(self.home, "AI vac camera", str(cam), self.ws)
        self.assertEqual(mp.camera_save(self.home, "AI vac camera", "dock.jpg", "dock", "thing", "", self.ws)["name"], "dock")
        from trigami.ui.projects import ProjectStore
        ProjectStore(self.home).add("Vac folder as a project", str(cam))  # it became a project since
        with self.assertRaises(mp.PictureProblem):
            mp.camera_save(self.home, "AI vac camera", "dock.jpg", "dock2", "thing", "", self.ws)


class ToolRunTests(Base):
    def setUp(self):
        super().setUp()
        self.cam = self.camera_folder("vac")
        (self.cam / "dock.jpg").write_bytes(jpeg_with_exif())
        (self.cam / "room.png").write_bytes(solid_png())
        mp.add_camera(self.home, "AI vac camera", str(self.cam), self.ws)

    def run_tool(self, s, **args):
        base = {"camera": "AI vac camera", "file": "dock.jpg", "name": "dock", "kind": "thing"}
        return s.executor.run("remember_picture", {**base, **args}).text

    def test_unbound_or_tainted_runs_may_not_save(self):
        s = self.session()
        self.assertTrue(self.run_tool(s).startswith("error"))  # no agent bound: it cannot tell, so it refuses
        mp.bind_agent(s, clean_agent(tainted=True))
        self.assertIn("outside text", self.run_tool(s))
        agent = clean_agent()
        mp.bind_agent(s, agent)
        self.assertTrue(self.run_tool(s).startswith("Saved"))  # the first save in a clean run works
        agent.wisdom_run.tainted = True  # ... and the run is tainted afterwards by the tool itself
        self.assertTrue(self.run_tool(s, name="dock again").startswith("error"))
        self.assertEqual(len(mp.list_pictures(self.home)), 1)

    def test_a_file_written_in_this_run_is_refused(self):
        s = self.session()
        for written in ({(str(self.cam / "dock.jpg"), "h", False)}, {("../vac/dock.jpg", "h", False)}):
            mp.bind_agent(s, clean_agent(written=written))
            self.assertIn("written during this run", self.run_tool(s))
        mp.bind_agent(s, clean_agent(written={("notes.txt", "h", False)}))
        self.assertTrue(self.run_tool(s).startswith("Saved"))

    def test_the_tool_checks_locality_again_when_it_runs(self):
        s = self.session()
        mp.bind_agent(s, clean_agent())
        s.toolbox.specs["remember_picture"]  # offered
        spec = mp.make_spec(self.home, None, LAN, SimpleNamespace(calls=0, private=None), self.ws, {"agent": clean_agent()})
        self.assertIn("own computer", spec.func({"camera": "AI vac camera", "file": "dock.jpg", "name": "x", "kind": "thing"}))
        spec = mp.make_spec(self.home, None, LOCAL, SimpleNamespace(calls=1, private=None), self.ws, {"agent": clean_agent()})
        self.assertIn("own computer", spec.func({"camera": "AI vac camera", "file": "dock.jpg", "name": "x", "kind": "thing"}))

    def test_not_in_a_session_without_the_recall_switch(self):
        self.assertIn("remember_picture", self.session().toolbox.specs)
        s = self.session(recall=False)  # the MCP worker and jobs
        self.assertNotIn("remember_picture", s.toolbox.specs)
        self.assertNotIn("recall", s.toolbox.specs)


class SeparatePoolTests(Base):
    def test_a_person_is_never_a_camera_kind(self):
        src = "camera:cam"
        mp.save_picture(self.home, solid_png(), "Max", "person")  # the user's own
        for kind in ("person", "animal", ""):
            with self.assertRaises(mp.PictureProblem):
                mp.save_picture(self.home, solid_png(), "Max", kind, source=src)
        mp.save_picture(self.home, solid_png(), "Luna", "pet", source=src)  # pets and things need nothing

    def test_camera_names_have_their_own_limit_and_never_take_the_users_slots(self):
        src = "camera:cam"
        for i in range(mp.CAMERA_NAMES):
            mp.save_picture(self.home, solid_png(20, 20 + i), f"spot {i}", "place", source=src) if i < mp.CAMERA_PER_DAY else None
        with self.assertRaises(mp.PictureProblem) as cm:
            con = mdb.connect(self.home)
            con.execute("DELETE FROM meta WHERE key LIKE 'camera_day:%'")
            con.close()
            mp.save_picture(self.home, solid_png(), "one too many", "place", source=src)
        self.assertIn(str(mp.CAMERA_NAMES), str(cm.exception))
        for i in range(mp.MAX_NAMES - 1):  # the user still has all 50 names
            mp.save_picture(self.home, solid_png(), f"mine {i}", "thing")
        for i in range(mp.MAX_PER_NAME):  # ... and 5 pictures under a name a camera frame also uses
            mp.save_picture(self.home, solid_png(30 + i, 20), "spot 0", "place")
        with self.assertRaises(mp.PictureProblem):
            mp.save_picture(self.home, solid_png(40, 20), "spot 0", "place")


class LocalityTests(Base):
    def test_references_allowed_matrix(self):
        yes = ["http://127.0.0.1:9/v1", "http://127.0.0.2:9/v1", "http://[::1]:9/v1", "http://localhost:9/v1"]
        for url in yes:
            self.assertTrue(mp.references_allowed(ModelEntry(name="m", base_url=url)), url)
        self.assertFalse(mp.references_allowed(LAN))  # on the network, not marked
        self.assertTrue(mp.references_allowed(LAN_OWN))
        self.assertFalse(mp.references_allowed(ModelEntry(name="h", base_url="https://api.openai.com/v1", own_hardware=True)))
        self.assertFalse(mp.references_allowed(ModelEntry(name="h", base_url="http://127.0.0.1:9/v1", hosted=True, own_hardware=True)))
        for name in ("gpt-oss:cloud", "kimi-cloud"):
            self.assertFalse(mp.references_allowed(ModelEntry(name="m", base_url="http://127.0.0.1:11434", model=name, own_hardware=True)), name)
        self.assertFalse(mp.references_allowed(ModelEntry(name="x:cloud", base_url="http://127.0.0.1:9/v1")))
        self.assertFalse(mp.references_allowed(None))

    def test_recall_and_self_review_also_refuse_cloud_proxy_names(self):
        self.assertTrue(mdb.provider_is_local(LOCAL, None))
        self.assertFalse(mdb.provider_is_local(ModelEntry(name="m", base_url="http://127.0.0.1:11434", model="qwen3-coder:480b-cloud"), None))

    def test_the_registry_flag(self):
        e = _parse_entry("basalt", {"base_url": "http://192.168.1.50:8080/v1", "own_hardware": True})
        self.assertTrue(e.own_hardware)
        self.assertFalse(_parse_entry("m", {"base_url": "http://127.0.0.1:9/v1"}).own_hardware)
        with self.assertRaises(RegistryError):
            _parse_entry("m", {"base_url": "http://127.0.0.1:9/v1", "own_hardware": "yes"})
        self.assertFalse(_parse_entry("h", {"base_url": "https://api.example.com/v1", "hosted": True, "own_hardware": True}).own_hardware)

    def test_references_follow_the_flag_in_a_real_session(self):
        mp.save_picture(self.home, solid_png(), "Luna", "pet")
        from trigami import tripwire  # build 66: Trigami must have recorded the flag (the screen does this when it is set)
        tripwire.bless(self.home, "model", "basalt", tripwire.model_hash(LAN_OWN), "1")
        for entry, expect in ((LAN, []), (LAN_OWN, ["Luna"])):
            s = self.session(entry)
            agent = Agent(_Rec(AssistantTurn(text="ok")), s.executor, tool_mode="native")
            self.assertEqual(mp.give_references(s, agent, "is this Luna?"), expect, entry.name)
        mp.add_camera(self.home, "cam", str(self.camera_folder("vac")), self.ws)
        self.assertNotIn("remember_picture", self.session(LAN).toolbox.specs)
        self.assertIn("remember_picture", self.session(LAN_OWN).toolbox.specs)


class _Rec:
    supports_stream = False
    schema_ok = False

    def __init__(self, *turns):
        self.turns, self.requests = list(turns), []

    def chat(self, messages, tools, **kw):
        self.requests.append([dict(m) for m in messages])
        return self.turns.pop(0) if self.turns else AssistantTurn(text="done")

    def close(self):
        pass


class MemoryUseTests(Base):
    def test_recall_with_hits_marks_the_run_and_without_does_not(self):
        s = self.session()
        mdb.index_turn(self.home, "111111111111", 0, project_key(self.ws), "caching decision", "use redis")
        used = mdb.memory_use(s.toolbox)
        self.assertFalse(used.any)
        s.executor.run("recall", {"query": "nothing matches xyzzy"})
        self.assertFalse(used.any)
        s.executor.run("recall", {"query": "caching decision"})
        self.assertTrue(used.recall and used.any)

    def test_references_mark_the_run(self):
        mp.save_picture(self.home, solid_png(), "Luna", "pet")
        s = self.session()
        mp.give_references(s, Agent(_Rec(), s.executor, tool_mode="native"), "is this Luna?")
        self.assertTrue(mdb.memory_use(s.toolbox).refs)

    def test_ask_advisor_and_ask_for_help_are_refused_afterwards(self):
        s = self.session()
        agent = SimpleNamespace(executor=SimpleNamespace(toolbox=s.toolbox), _task_text="t")
        provider = SimpleNamespace(private=None, cfg=SimpleNamespace(mode="auto"), _question_handoff=lambda *a, **k: "advice",
                                   fallback_name="fb")
        ask = advisor.make_runner(provider, agent)
        self.assertIn("Advice from", ask({"question": "which way?"}))
        mdb.memory_use(s.toolbox).refs = True
        self.assertEqual(ask({"question": "which way?"}), advisor.MEMORY_REFUSAL)
        called = []
        provider.ask_for_help = lambda args: called.append(args) or "help"
        spec = _ask_for_help_spec(provider, s.toolbox)
        self.assertEqual(spec.func({"question": "q"}), MEMORY_REFUSAL)
        self.assertEqual(called, [])
        mdb.memory_use(s.toolbox).refs = False
        self.assertEqual(spec.func({"question": "q"}), "help")

    def fallback(self, mode):
        seen, cards = [], []

        class Fb:
            schema_ok = True

            def chat(self, messages, tools, **kw):
                seen.append(messages)
                return AssistantTurn(text="advice")

            def close(self):
                pass

        primary = SimpleNamespace(chat=lambda m, t, **k: AssistantTurn(text="main"), close=lambda: None)
        cfg = SimpleNamespace(mode=mode, on_stuck=True, stuck_after=1, daily_cap=50, on_unsure=True, on_down=True)
        counter = SimpleNamespace(take=lambda cap: True, used=lambda: 1)

        def confirm(tool, args, reason):
            cards.append((args, reason))
            return True

        fp = FallbackProvider(primary, "m", lambda: Fb(), "fb", cfg, counter, confirm, None)
        fp.memory_used = mdb.MemoryUse()
        return fp, seen, cards

    def test_a_handoff_after_memory_use_needs_a_card_with_the_extra_line(self):
        msgs = [{"role": "user", "content": "go"}]
        fp, seen, cards = self.fallback("ask")
        fp._fallback(msgs, None, {}, "stuck", None, "stuck")
        self.assertNotIn(mdb.MemoryUse().why(), cards[0][1])  # nothing used yet: the ordinary card
        fp, seen, cards = self.fallback("ask")
        fp.memory_used.refs = True
        fp._fallback(msgs, None, {}, "stuck", None, "stuck")
        self.assertIn("This task used your Memory (past chats or reference pictures)", cards[0][1])
        self.assertEqual(len(seen), 1)
        fp.memory_used.refs = True
        cards.clear()
        fp._question_handoff("short question", "unsure")
        self.assertIn("This task used your Memory", cards[0][1])

    def test_without_a_card_path_the_handoff_is_refused(self):
        msgs = [{"role": "user", "content": "go"}]
        fp, seen, cards = self.fallback("auto")
        fp._fallback(msgs, None, {}, "stuck", None, "stuck")
        self.assertEqual(len(seen), 1)  # no Memory used: goes as before
        fp, seen, cards = self.fallback("auto")
        fp.memory_used.recall = True
        self.assertIsNone(fp._fallback(msgs, None, {}, "stuck", None, "stuck"))
        self.assertIsNone(fp._question_handoff("short question", "unsure"))
        self.assertEqual((seen, cards), ([], []))

    def test_the_mark_is_saved_with_the_turn_and_carried_into_the_next_run(self):
        rec = history.new_record("m", str(self.ws))
        history.add_turn(rec, "q1", "a1", "done", 1, [], memory=True)
        history.add_turn(rec, "q2", "a2", "done", 1, [])
        self.assertTrue(rec["turns"][0]["memory"])
        self.assertNotIn("memory", rec["turns"][1])
        store = history.HistoryStore(self.home)
        store.save(rec)
        self.assertTrue(store.load(rec["id"])["turns"][0]["memory"])
        from trigami.ui.chats import ChatBook
        app = SimpleNamespace(home=self.home, model="m", workspace=self.ws, run_id=None, private_skip="",
                              settings_for=lambda ws=None: Settings())
        book = ChatBook(app)
        book.begin("what next")
        book.finish({"run": "0123456789ab", "final": "x", "status": "done", "steps": 1, "used_memory": True})
        self.assertTrue(book.record["turns"][-1]["memory"])


class FrameTests(Base):
    def test_a_swapped_file_is_refused(self):
        cam = self.camera_folder("vac")
        (cam / "dock.jpg").write_bytes(jpeg_with_exif())
        real = os.fstat

        def swapped(fd):
            st = real(fd)
            return os.stat_result((st.st_mode, st.st_ino + 1, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size,
                                   int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))

        with mock.patch.object(mp.os, "fstat", swapped):
            with self.assertRaises(mp.PictureProblem):
                mp.read_camera_file(str(cam), "dock.jpg")
        self.assertTrue(mp.read_camera_file(str(cam), "dock.jpg").startswith(b"\xff\xd8"))

    def test_a_jpeg_is_cut_at_the_first_end_marker(self):
        tail = b"TRAILING-SECRET-TEXT AND A SECOND PICTURE" + jpeg_with_exif()
        blob, ext, w, h = mp.normalize(jpeg_with_exif() + tail)
        self.assertNotIn(b"TRAILING-SECRET-TEXT", blob)
        self.assertTrue(blob.endswith(bytes((0xFF, 0xD9))))
        self.assertEqual((w, h), (64, 48))
        with self.assertRaises(mp.PictureProblem):
            mp.normalize(jpeg_with_exif()[:-2])  # no end marker at all


class UploadLedgerTests(Base):
    def post(self, bind_host, w=33):
        app = SimpleNamespace(home=self.home, workspace=self.ws, bind_host=bind_host)
        import base64
        return models_api.post_attachment(app, None, {"data": base64.b64encode(solid_png(w, 22)).decode("ascii"), "source": "attach"})

    def test_only_uploads_from_this_computer_are_recorded(self):
        _s, out = self.post("127.0.0.1")
        self.assertEqual(mp.remember_user_picture(self.home, self.ws, out["path"], "Luna", "pet")["name"], "Luna")
        _s, out = self.post("0.0.0.0", 34)  # sent from another device
        with self.assertRaises(mp.PictureProblem):
            mp.remember_user_picture(self.home, self.ws, out["path"], "Remote", "pet")


class WindowTests(Base):
    def test_reference_budget_scales_with_the_window_and_tiny_windows_get_none(self):
        mp.save_picture(self.home, solid_png(), "Luna", "pet")
        entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", vision=True, context_window=4096)
        s = self.session(entry)
        agent = Agent(_Rec(), s.executor, tool_mode="native")
        self.assertEqual(mp.give_references(s, agent, "is this Luna?"), [])  # tiny: no references
        budgets = []
        real = mp.references_for

        def spy(home, project, task, max_tokens=mp.REF_TOKENS):
            budgets.append(max_tokens)
            return real(home, project, task, max_tokens)

        for window in (16384, 65536, 262144):
            e = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", vision=True, context_window=window)
            s = self.session(e)
            with mock.patch.object(mp, "references_for", spy):
                self.assertEqual(mp.give_references(s, Agent(_Rec(), s.executor, tool_mode="native"), "is this Luna?"), ["Luna"])
        self.assertLess(budgets[0], budgets[1])
        self.assertEqual(budgets[1], budgets[2])
        self.assertLessEqual(budgets[2], mp.REF_TOKENS)


if __name__ == "__main__":
    unittest.main()
