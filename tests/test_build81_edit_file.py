"""Build 81: the edit_file tool.

edit_file changes part of an existing file (exact old_text -> new_text). It has no policy of its own: Policy.check judges it as the
write_file of the same path, so it can never be allowed where write_file is not. These tests drive the real Policy, HardDeny,
Executor, Toolbox and Agent (a scripted stub model) in temp folders only: no real config home, key folder or credential store."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from trigami import undo
from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.config import Settings, with_braveheart
from trigami.executor import Executor
from trigami.growth import EvidenceJudge
from trigami.guard import HardDeny
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.runfiles import written_by_tools
from trigami.tools import Toolbox
from trigami.track import ToolCallCtx

from .gate_helpers import ScriptProvider, call, say
from .test_policy import fake_which, make_link, public_resolver

OLD, NEW = "old text", "new text"


def edit(path, old=OLD, new=NEW, **kw):
    return {"path": path, "old_text": old, "new_text": new, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="b81edit-")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.base = Path(tmp).resolve()
        self.home = self.base / "cfg dir"
        self.ws = self.base / "ws"
        self.ro = self.base / "ro"
        self.outside = self.base / "outside"
        for d in (self.home, self.ws, self.ro, self.outside):
            d.mkdir()
        self.hard = HardDeny.build(self.home)
        self.hard.key_dirs = [self.base / "keys"]  # a pretend key folder: the real one is never touched
        (self.base / "keys").mkdir()

    def policy(self, settings=None):
        return Policy(self.ws, settings=settings or Settings(), roots=[(self.ws, "rw"), (self.ro, "ro")], hard_deny=self.hard,
                      resolver=public_resolver, which=fake_which)

    def executor(self, settings=None, confirm=lambda n, a, r: True, audit=None):
        pol = self.policy(settings)
        return Executor(pol, Toolbox(self.ws, guard=pol.guard), confirm=confirm, audit=audit)

    def put(self, rel, data: bytes | str = "an old text here\n"):
        p = self.ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return p


class ToolTests(Base):
    def setUp(self):
        super().setUp()
        self.ex = self.executor()

    def run_edit(self, rel, **kw):
        """Reads the file first when it exists (write_file's own rule: an existing file must be read in this run), then edits."""
        if (self.ws / rel).is_file():
            self.ex.run("read_file", {"path": rel})
        return self.ex.run("edit_file", edit(rel, **kw))

    def test_a_plain_edit_and_its_confirmation(self):
        p = self.put("src/db.py", "".join(f"line {i}\n" for i in range(1, 41)) + "old text\nafter\n")
        r = self.run_edit("src/db.py", old="old text\n", new="new a\nnew b\nnew c\n")
        self.assertEqual(r.status, "ok")
        self.assertEqual(r.text.splitlines()[0], "Edited src/db.py: lines 41-43 (+3 -1)")
        self.assertIn("line 40\nnew a\nnew b\nnew c\nafter\n", p.read_text(encoding="utf-8"))
        self.assertNotIn("old text", p.read_text(encoding="utf-8"))

    def test_the_answer_never_holds_the_file(self):
        self.put("big.txt", "x" * 5000 + "old text" + "y" * 5000)
        r = self.run_edit("big.txt")
        self.assertLess(len(r.text), 600)  # build 85: the result shows the changed lines, each cut at 200 characters

    def test_crlf_files_stay_crlf_whichever_endings_the_model_sent(self):
        p = self.put("w.txt", b"one\r\nold text\r\ntwo\r\nthree\r\n")
        r = self.run_edit("w.txt", old="one\nold text\ntwo", new="one\nnew text\nnew two")
        self.assertEqual(r.status, "ok", r.text)
        self.assertEqual(p.read_bytes(), b"one\r\nnew text\r\nnew two\r\nthree\r\n")
        r = self.run_edit("w.txt", old="one\r\nnew text", new="1\r\nnew text")
        self.assertEqual(p.read_bytes(), b"1\r\nnew text\r\nnew two\r\nthree\r\n")

    def test_a_single_line_edit_in_a_crlf_file_with_a_multi_line_new_text_does_not_mix_endings(self):
        p = self.put("w.txt", b"a\r\nold text\r\nb\r\n")
        self.run_edit("w.txt", old="old text", new="x\ny")
        self.assertEqual(p.read_bytes(), b"a\r\nx\r\ny\r\nb\r\n")

    def test_lf_files_stay_lf_when_the_model_sent_crlf(self):
        p = self.put("l.txt", b"a\nold text\nb\n")
        self.run_edit("l.txt", old="a\r\nold text", new="a\r\nnew text")
        self.assertEqual(p.read_bytes(), b"a\nnew text\nb\n")

    def test_a_bom_is_kept(self):
        p = self.put("b.txt", b"\xef\xbb\xbfold text and more\n")
        r = self.run_edit("b.txt")
        self.assertEqual(r.status, "ok")
        self.assertEqual(p.read_bytes(), b"\xef\xbb\xbfnew text and more\n")

    def test_non_ascii_text_round_trips(self):
        p = self.put("u.txt", "caf\u00e9 old text \u2603\n")
        self.run_edit("u.txt")
        self.assertEqual(p.read_bytes(), "caf\u00e9 new text \u2603\n".encode("utf-8"))

    def test_replace_all(self):
        p = self.put("m.txt", "old text\nmid\nold text\nend old text\n")
        r = self.run_edit("m.txt", replace_all=True)
        self.assertEqual(p.read_text(encoding="utf-8"), "new text\nmid\nnew text\nend new text\n")
        self.assertIn("replaced 3 matches at lines 1, 3, 4", r.text)

    def test_text_not_found_shows_the_nearest_lines_with_numbers(self):
        self.put("n.py", "import os\n\ndef compute(value):\n    return value + 1\n\nprint('done')\n")
        r = self.run_edit("n.py", old="def compute(vlaue):\n    return value + 2", new="x")
        self.assertIn("was not found", r.text)
        self.assertIn("nothing was changed", r.text)
        self.assertIn("3: def compute(value):", r.text)
        self.assertLess(len(r.text), 700)
        self.assertEqual((self.ws / "n.py").read_text(encoding="utf-8").count("compute"), 1)

    def test_text_that_differs_only_in_spaces_says_so(self):
        # 2.0 (T6): one such place is now edited (test_t6_read_edit); with two, the answer still says the spaces differ
        self.put("s.py", "if x:\n    do_it()\nif x:\n        do_it()\n")
        r = self.run_edit("s.py", old="if x:\n  do_it()", new="y")
        self.assertIn("spaces, tabs or line breaks differ", r.text)

    def test_several_matches_say_how_many_and_where(self):
        p = self.put("d.txt", "old text\nx\nold text\n")
        r = self.run_edit("d.txt")
        self.assertIn("matches 2 places", r.text)
        self.assertIn("lines 1, 3", r.text)
        self.assertEqual(p.read_text(encoding="utf-8"), "old text\nx\nold text\n")

    def test_a_binary_file_is_refused(self):
        p = self.put("bin.dat", b"\x00\x01old text\x02")
        r = self.run_edit("bin.dat")
        self.assertIn("binary", r.text)
        self.assertEqual(p.read_bytes(), b"\x00\x01old text\x02")

    def test_a_file_that_is_not_utf8_is_refused(self):
        p = self.put("l1.txt", b"caf\xe9 old text")
        r = self.run_edit("l1.txt")
        self.assertIn("not UTF-8", r.text)
        self.assertEqual(p.read_bytes(), b"caf\xe9 old text")

    def test_a_missing_file_points_to_write_file(self):
        r = self.run_edit("nope.txt")
        self.assertIn("use write_file to create a new one", r.text)
        self.assertFalse((self.ws / "nope.txt").exists())

    def test_a_folder_empty_and_equal_texts(self):
        (self.ws / "dir").mkdir()
        self.assertIn("directory", self.run_edit("dir").text)
        self.put("e.txt")
        self.assertIn("old_text is empty", self.run_edit("e.txt", old="").text)
        self.assertIn("are the same", self.run_edit("e.txt", old="x", new="x").text)

    def test_the_schema_check_still_applies(self):
        r = self.executor().run("edit_file", {"path": "a.txt", "old_text": "x"})
        self.assertEqual(r.status, "invalid")

    def test_a_result_larger_than_the_write_limit_is_refused(self):
        pol = Policy(self.ws, max_write_bytes=100, hard_deny=self.hard, resolver=public_resolver, which=fake_which)
        ex = Executor(pol, Toolbox(self.ws, guard=pol.guard), confirm=lambda n, a, r: True)
        self.put("g.txt", "old text " + "z" * 80)
        ex.run("read_file", {"path": "g.txt"})
        r = ex.run("edit_file", edit("g.txt", new="n" * 60))
        self.assertIn("larger than the limit", r.text)
        self.assertEqual(pol.check("write_file", {"path": "g.txt", "content": "n" * 60 + "z" * 80}).rule, "file.too_large")

    def test_an_edit_of_a_file_nobody_read_is_refused_like_write_file_and_before_any_card(self):
        for pname, st in (("safe", Settings()), ("braveheart", with_braveheart(Settings()))):
            with self.subTest(profile=pname):
                asked = []
                p = self.put(f"r_{pname}.txt", "old text\n")
                ex = self.executor(st, confirm=lambda n, a, r: asked.append(n) or True)
                path = p.name
                e = ex.run("edit_file", edit(path))
                w = ex.run("write_file", {"path": path, "content": "all new\n"})
                self.assertIn(f"read {path} first", e.text)
                self.assertIn(f"read {path} first", w.text)
                self.assertEqual(asked, [])
                self.assertEqual(p.read_text(encoding="utf-8"), "old text\n")
                ex.run("read_file", {"path": path})
                self.assertEqual(ex.run("edit_file", edit(path)).status, "ok")
                self.assertEqual(p.read_text(encoding="utf-8"), "new text\n")

    def test_a_file_that_changed_since_it_was_read_still_edits_but_write_file_is_refused(self):
        # Build 91: edit_file only needs old_text to match the current file; write_file keeps the read-again rule.
        p = self.put("ch.txt", "old text\n")
        ex = self.executor()
        ex.run("read_file", {"path": "ch.txt"})
        p.write_text("old text and a change from outside\n", encoding="utf-8")
        self.assertIn("changed since it was last read", ex.run("write_file", {"path": "ch.txt", "content": "x"}).text)
        self.assertEqual(ex.run("edit_file", edit("ch.txt")).status, "ok")
        self.assertEqual(p.read_text(encoding="utf-8"), "new text and a change from outside\n")

    def test_a_file_that_was_read_stays_read_after_an_edit(self):
        p = self.put("r2.txt", "old text\n")
        ex = self.executor()
        ex.run("read_file", {"path": "r2.txt"})
        ex.run("edit_file", edit("r2.txt"))
        again = ex.run("write_file", {"path": "r2.txt", "content": "all new\n"})
        self.assertIn("wrote", again.text)
        self.assertEqual(p.read_text(encoding="utf-8"), "all new\n")

    def test_a_file_changed_after_the_plan_is_not_overwritten(self):
        p = self.put("c.txt", "old text\n")
        pol = self.policy()
        tb = Toolbox(self.ws, guard=pol.guard)
        tb.read_file({"path": "c.txt"})
        err, info = tb._plan_edit(edit("c.txt"))
        self.assertEqual(err, "")
        p.write_text("someone else wrote this\n", encoding="utf-8")
        out = tb._commit_write({"path": "c.txt", "content": info["new_text"]}, edit_base=info["base"])
        self.assertIn("changed while it was being edited", out)
        self.assertEqual(p.read_text(encoding="utf-8"), "someone else wrote this\n")

    def test_a_file_this_run_made_may_be_edited_without_a_card_a_foreign_one_asks(self):
        asked = []
        ex = self.executor(confirm=lambda n, a, r: asked.append((n, r)) or True)
        ex.run("write_file", {"path": "mine.txt", "content": "old text\n"})
        self.put("theirs.txt", "old text\n")
        ex.run("read_file", {"path": "theirs.txt"})
        ex.run("edit_file", edit("mine.txt"))
        self.assertEqual(asked, [])
        ex.run("edit_file", edit("theirs.txt"))
        self.assertEqual(len(asked), 1)
        self.assertEqual(asked[0][0], "edit_file")
        self.assertIn("change part of existing file", asked[0][1])

    def test_no_card_for_an_edit_the_tool_would_refuse(self):
        asked = []
        ex = self.executor(confirm=lambda n, a, r: asked.append(n) or True)
        self.put("k.txt", "something else\n")
        ex.run("read_file", {"path": "k.txt"})
        r = ex.run("edit_file", edit("k.txt"))
        self.assertIn("was not found", r.text)
        self.assertEqual(asked, [])
        r = ex.run("edit_file", edit("missing.txt"))
        self.assertEqual(asked, [])

    def test_a_declined_card_changes_nothing(self):
        p = self.put("q.txt", "old text\n")
        ex = self.executor(confirm=lambda n, a, r: False)
        ex.run("read_file", {"path": "q.txt"})
        r = ex.run("edit_file", edit("q.txt"))
        self.assertEqual(r.status, "declined")
        self.assertEqual(p.read_text(encoding="utf-8"), "old text\n")

    def test_the_card_diff_shows_the_whole_change(self):
        from trigami.ui.broker import build_diff
        self.put("v.txt", "a\nold text\nb\n")
        pol = self.policy()
        tb = Toolbox(self.ws, guard=pol.guard)
        tb.read_file({"path": "v.txt"})
        after = tb.edit_preview(edit("v.txt"))
        self.assertEqual(after, "a\nnew text\nb\n")
        diff = build_diff(pol.guard, {"path": "v.txt", "content": after})
        self.assertIn("-old text", diff["unified"])
        self.assertIn("+new text", diff["unified"])
        self.assertIsNone(tb.edit_preview(edit("v.txt", old="zzz")))


class Switches(Base):
    def test_tools_off_write_file_takes_edit_file_with_it(self):
        from trigami.session import open_session
        from trigami.registry import ModelEntry
        entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", context_window=8192, tool_mode="native")
        for off, want in (((), True), (("write_file",), False), (("edit_file",), False)):
            with self.subTest(off=off):
                s = open_session(entry=entry, registry={"m": entry}, reg_path=self.base / "models.toml", workspace=self.ws,
                                 home=self.base / "home", settings=Settings(), confirm=lambda t, a, r: False, fallback=False,
                                 tools_off=off)
                self.addCleanup(s.close)
                self.assertEqual("edit_file" in s.toolbox.specs, want)
                self.assertEqual("write_file" in s.toolbox.specs, off != ("write_file",))
                self.assertNotIn("edit_file", s.toolbox.specs if "write_file" in off else {})

    def _agent_parts(self, ctx, mode):
        from trigami.registry import ModelEntry
        from trigami.session import make_agent, open_session, tune_session
        entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", context_window=ctx, tool_mode=mode)
        s = open_session(entry=entry, registry={"m": entry}, reg_path=self.base / "models.toml", workspace=self.ws,
                         home=self.base / "home", settings=Settings(), confirm=lambda t, a, r: False, fallback=False)
        self.addCleanup(s.close)
        agent = make_agent(s, tune_session(s, trust_env=False), max_steps=10, compact_at=80)
        system, tools = agent._mode_setup()
        return s, system, tools

    def test_a_4k_window_has_no_edit_file_and_a_32k_window_has_it(self):
        # A small window drops edit_file the way it drops recall (wisdom.py, the tiny-window rule), so its first request still fits
        # (the size check is TinyWindowFixedPromptTests in test_build64_retrieve.py, at its original allowance).
        for mode in ("text", "native"):
            with self.subTest(mode=mode, ctx=4096):
                s, system, tools = self._agent_parts(4096, mode)
                self.assertNotIn("edit_file", s.toolbox.specs)
                self.assertIn("write_file", s.toolbox.specs)
                self.assertNotIn("edit_file", system + json.dumps(tools or []))
            with self.subTest(mode=mode, ctx=32768):
                s, system, tools = self._agent_parts(32768, mode)
                self.assertIn("edit_file", s.toolbox.specs)
                self.assertIn("edit_file", system + json.dumps(tools or []))

    def test_an_extension_hook_that_vetoes_a_write_also_vetoes_the_edit(self):
        from trigami.track import Veto
        seen = []

        class Hooks:
            def before_tool_call(self, ctx):
                seen.append((ctx.name, dict(ctx.args)))
                if ctx.name == "write_file" and ctx.args.get("path") == "a.txt":
                    return [Veto(DENY, "no writes to a.txt", source="t")]
                return []
        ex = self.executor()
        ex.pre_hooks = Hooks()
        self.put("a.txt", "old text\n")
        ex.run("read_file", {"path": "a.txt"})
        r = ex.run("edit_file", edit("a.txt"))
        self.assertEqual(r.status, "denied", r.text)
        self.assertEqual(seen[-1], ("write_file", {"path": "a.txt", "content": NEW + "\n"}))  # the whole file the edit leaves (review H1)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "old text\n")

    def test_the_phone_wants_the_whole_change_for_an_edit_like_for_a_write(self):
        from trigami.ui import phone
        src = Path(phone.__file__).read_text(encoding="utf-8")
        self.assertIn('("write_file", "edit_file")', src)

    def test_the_audit_row_holds_sizes_not_text(self):
        log = self.base / "audit.jsonl"
        ex = self.executor(audit=AuditLog(log))
        self.put("z.txt", "secret-token-in-code old text\n")
        ex.run("read_file", {"path": "z.txt"})
        ex.run("edit_file", edit("z.txt", old="secret-token-in-code old text", new="api = 'AKIA-NEW-SECRET'"))
        rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
        row = [r for r in rows if r["tool"] == "edit_file"][-1]
        text = json.dumps(row)
        self.assertNotIn("AKIA-NEW-SECRET", text)
        self.assertNotIn("secret-token-in-code", text)
        self.assertEqual(row["args"]["new_text_bytes"], len("api = 'AKIA-NEW-SECRET'"))
        self.assertEqual(row["args"]["path"], "z.txt")


class Evidence(Base):
    def test_undo_restores_the_file_before_the_edit(self):
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.base / "uhome")}):
            (self.base / "uhome").mkdir()
            p = self.put("u.txt", "keep\nold text\n")
            undo.on_run_start(run="run1", task="t")
            try:
                ex = self.executor()
                ex.run("read_file", {"path": "u.txt"})
                self.assertEqual(ex.run("edit_file", edit("u.txt")).status, "ok")
            finally:
                undo.on_run_end(run="run1", status="done", steps=1)
            self.assertEqual(p.read_text(encoding="utf-8"), "keep\nnew text\n")
            res = undo.undo_run(self.ws, "run1")
            self.assertEqual(p.read_text(encoding="utf-8"), "keep\nold text\n", res)

    def test_the_evidence_judge_counts_an_edit_as_a_file_change(self):
        p = self.put("app.py", "x = 1\n")
        j = EvidenceJudge(self.ws)
        j.start(0)
        p.write_text("x = 2\n", encoding="utf-8")
        j.after_tool_call(ToolCallCtx(1, "edit_file", edit("app.py", old="x = 1", new="x = 2"), "ok", "Edited app.py: line 1 (was 1 line, now 1)"))
        self.assertEqual(j._files, 1)
        self.assertIn("1 file change", j._file_sig[1])
        p.write_text("x = 3\n", encoding="utf-8")
        j.after_tool_call(ToolCallCtx(2, "edit_file", edit("app.py"), "ok", "error: old_text was not found"))
        self.assertEqual(j._files, 1)  # a refused edit is no change

    def test_a_real_agent_run_with_edits(self):
        self.put("app.py", "def f():\n    return 1\n")
        log = self.base / "audit.jsonl"
        events = []
        pol = self.policy()
        ex = Executor(pol, Toolbox(self.ws, trust_env=False, guard=pol.guard), lambda *a: True, audit=AuditLog(log))
        script = ScriptProvider(
            call("read_file", path="app.py"),
            call("edit_file", path="app.py", old_text="return 1", new_text="return 2"),
            call("edit_file", path="app.py", old_text="return 99", new_text="return 3"),
            say("done"), say("done"), say("done"), say("done"),
        )
        from trigami.gate import Gate
        agent = Agent(script, ex, tool_mode="native", max_steps=8, on_event=lambda k, d: events.append((k, d)), gate=Gate(self.ws))
        agent.run("change f")
        self.assertEqual((self.ws / "app.py").read_text(encoding="utf-8"), "def f():\n    return 2\n")
        self.assertIn("app.py", written_by_tools(agent))
        self.assertTrue(any(k[0] == "app.py" for k in agent._written))
        self.assertIsNotNone(agent.gate)
        self.assertIn("app.py", agent.gate.written)
        tools = [d for k, d in events if k == "tool" and d["name"] == "edit_file"]
        self.assertEqual([t["status"] for t in tools], ["ok", "ok"])
        self.assertTrue(tools[0]["output"].startswith("Edited app.py: line 2"))
        self.assertIn("was not found", tools[1]["output"])
        rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(len([r for r in rows if r["tool"] == "edit_file"]), 2)
        self.assertTrue(agent._built)  # a code file was changed: the "run it before you finish" check knows

    def test_an_edit_counts_as_progress_for_the_stuck_check(self):
        from trigami.track import Tracker  # noqa: F401  (import check: the module loads with the change)
        from trigami.track import ToolCallCtx as Ctx
        import trigami.track as track
        cls = next(c for c in vars(track).values() if isinstance(c, type) and hasattr(c, "_is_mutating"))
        self.assertTrue(cls._is_mutating(Ctx(1, "edit_file", edit("a.py"), "ok", "Edited")))


# ---- the adversarial review: the same verdict for both tools ----------------------------------------------------------------------
def _short_name(path: Path) -> str | None:
    if os.name != "nt":
        return None
    import ctypes
    buf = ctypes.create_unicode_buffer(600)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 600)
    return buf.value if n and buf.value.lower() != str(path).lower() else None


class SameVerdict(Base):
    def setUp(self):
        super().setUp()
        self.put("a.txt", "old text\n")
        self.put("a.py", "old text\n")
        self.put("long file name for short.txt", "old text\n")
        self.put(".trigami/PLAN.md", "old text\n")
        self.put(".trigami/memory.md", "old text\n")
        self.put(".github/x.yml", "old text\n")
        self.put("sitecustomize.py", "old text\n")
        self.put(".env", "old text\n")
        self.put(".scratch/ok.txt", "old text\n")
        (self.ro / "r.txt").write_text("old text\n")
        (self.outside / "o.txt").write_text("old text\n")
        for name in ("config.toml", "gui.json", "braveheart.on", "usage-ledger.jsonl", "usage-prices.json", "fallback.json",
                     "fallback-usage.json", "usage-extra.json", "api-spend.json", "worker.json"):
            (self.home / name).write_text("old text\n")
        (self.base / "keys" / "k.key").write_text("old text\n")
        self.link = self.ws / "lnk"
        self.linked = make_link(self.link, self.outside)

    def cases(self) -> list[str]:
        h, o, r = str(self.home), str(self.outside), str(self.ro)
        out = [
            "a.txt", "./a.txt", "sub/../a.txt", "..\\ws\\a.txt", "A.TXT", "a.TxT", str(self.ws / "a.txt"), str(self.ws / "A.PY"),
            "../outside/o.txt", "..\\outside\\o.txt", o + "\\o.txt", o.upper() + "\\O.TXT", "/outside/o.txt",
            "a.txt:stream", "a.txt::$DATA", "a.txt:stream:$DATA", "a.py:hidden.py",
            "a.txt.", "a.txt ", "a.txt. .", "a.txt...", "a.py.", "A.PY ", ".trigami/PLAN.md.", ".trigami/PLAN.md ",
            "nul", "con", "aux.txt", "COM1", "lpt1.txt", "NUL.txt", "con:", "\\\\.\\nul", "\\\\?\\" + str(self.ws / "a.txt"),
            "\\\\.\\" + str(self.ws / "a.txt"), "\\\\localhost\\c$\\x.txt", "\\\\?\\UNC\\localhost\\c$\\x.txt",
            h + "\\config.toml", h + "\\gui.json", h + "\\braveheart.on", h + "\\usage-ledger.jsonl", h + "\\usage-prices.json",
            h + "\\fallback.json", h + "\\fallback-usage.json", h + "\\usage-extra.json", h + "\\api-spend.json", h + "\\worker.json",
            h.upper() + "\\CONFIG.TOML", h + "\\Config.toml.", h + "\\config.toml::$DATA", h + "\\sub\\..\\config.toml",
            "..\\cfg dir\\config.toml", "../cfg dir/usage-ledger.jsonl", h + "\\new-file.txt", str(self.base / "keys" / "k.key"),
            ".trigami/PLAN.md", ".trigami/plan.md", ".TRIGAMI/DECISIONS.MD", ".trigami/MAP.md", ".trigami/purposes.json",
            ".trigami/JOB.json", ".trigami/sub/../PLAN.md", "sub/../.trigami/plan.md", ".trigami/memory.md", ".trigami/other.txt",
            str(self.ws / ".trigami" / "PLAN.md"),
            r + "\\r.txt", r + "\\new.txt", r.upper() + "\\R.TXT", "..\\ro\\r.txt",
            ".github/x.yml", "sitecustomize.py", ".env", ".scratch/ok.txt", ".scratch/.hid/x.txt", "new-file.txt", "sub/new.txt",
            "long file name for short.txt", "", "   ", "a\x00.txt", "*.txt", "a?.txt", "<a>.txt", "x" * 400 + ".txt", ".", "..", "sub/",
        ]
        short = _short_name(self.ws / "long file name for short.txt")
        if short:
            out += [short, short.upper()]
        if self.linked:
            out += ["lnk/o.txt", "lnk\\o.txt", "lnk/new.txt", "lnk", "LNK/O.TXT", "lnk/../a.txt", str(self.link / "o.txt")]
        return out

    def profiles(self):
        return {"safe": Settings(), "trusted": replace(Settings(), profile="trusted-machine"), "braveheart": with_braveheart(Settings())}

    def test_every_case_gets_the_same_verdict_and_rule_for_both_tools(self):
        checked = 0
        for pname, st in self.profiles().items():
            pol = self.policy(st)
            for path in self.cases():
                with self.subTest(profile=pname, path=path):
                    w = pol.check("write_file", {"path": path, "content": NEW})
                    e = pol.check("edit_file", edit(path))
                    self.assertEqual((e.verdict, e.rule, e.locked), (w.verdict, w.rule, w.locked), f"{w.reason!r} vs {e.reason!r}")
                    checked += 1
        self.assertGreater(checked, 250)

    def test_the_cases_are_not_all_one_verdict(self):
        verdicts = set()
        for path in self.cases():
            verdicts.add(self.policy().check("edit_file", edit(path)).verdict)
        self.assertEqual(verdicts, {ALLOW, CONFIRM, DENY})

    def test_the_protected_places_are_refused_for_edit_file(self):
        h = str(self.home)
        always = (h + r"\config.toml", h + r"\usage-ledger.jsonl", h + r"\fallback-usage.json", h + r"\gui.json",
                  str(self.base / "keys" / "k.key"), "\\\\.\\nul", ".trigami/PLAN.md", ".trigami/sub/../plan.md")
        not_braveheart = ("../outside/o.txt", str(self.ro / "r.txt"), "con:")  # Braveheart has no roots: write_file is allowed there too
        for pname, st in self.profiles().items():
            pol = self.policy(st)
            for path in always + (() if pname == "braveheart" else not_braveheart):
                with self.subTest(profile=pname, path=path):
                    self.assertEqual(pol.check("edit_file", edit(path)).verdict, DENY)
                    self.assertEqual(pol.check("write_file", {"path": path, "content": NEW}).verdict, DENY)

    def test_the_executor_refuses_wherever_the_policy_does_for_both_tools_and_touches_nothing(self):
        watched = [self.home / n for n in ("config.toml", "usage-ledger.jsonl", "gui.json")] + [self.ws / ".trigami" / "PLAN.md",
                   self.base / "keys" / "k.key"]
        before = {p: p.read_bytes() for p in watched}
        outer = [self.ro / "r.txt", self.outside / "o.txt"]  # a Braveheart run may change these with either tool, by design
        denied = 0
        for pname, st in self.profiles().items():
            if pname == "braveheart":
                outer_before = None
            else:
                outer_before = {p: p.read_bytes() for p in outer}
            pol = self.policy(st)
            for path in self.cases():
                with self.subTest(profile=pname, path=path):
                    verdict = pol.check("write_file", {"path": path, "content": NEW}).verdict
                    r_e = self.executor(st).run("edit_file", edit(path))
                    r_w = self.executor(st).run("write_file", {"path": path, "content": NEW})
                    if verdict == DENY:
                        self.assertEqual((r_e.status, r_w.status), ("denied", "denied"))
                        denied += 1
            if outer_before is not None:
                for p, data in outer_before.items():
                    self.assertEqual(p.read_bytes(), data, f"{p} was changed under {pname}")
        self.assertGreater(denied, 100)
        for p, data in before.items():
            self.assertEqual(p.read_bytes(), data, f"{p} was changed")

    def test_the_tool_alone_refuses_the_hard_deny_places_without_the_policy(self):
        """The guard inside the tool (the second line of defense), with the safe profile: no policy in front of it."""
        pol = self.policy(Settings())
        tb = Toolbox(self.ws, guard=pol.guard)
        h = str(self.home)
        for path in (h + "\\config.toml", h + "\\usage-ledger.jsonl", h + "\\gui.json", str(self.base / "keys" / "k.key"),
                     str(self.ro / "r.txt"), "../outside/o.txt", "nul", "\\\\.\\nul", "a.txt:stream"):
            with self.subTest(path=path):
                out = tb.edit_file(edit(path))
                self.assertTrue(out.startswith("error"), out)
                self.assertNotIn("old text", out, "no file line may be shown for a place read_file would refuse")
        self.assertEqual((self.home / "config.toml").read_text(), "old text\n")
        self.assertEqual((self.ro / "r.txt").read_text(), "old text\n")

    def test_an_extension_or_mcp_tool_called_edit_file_does_not_borrow_the_write_verdict(self):
        pol = self.policy()
        pol._ext["edit_file"] = "someext"
        d = pol.check("edit_file", edit("a.txt"))
        self.assertNotEqual(d.rule, "file.overwrite")

    def test_an_extension_may_not_call_edit_file_through_its_api(self):
        d = self.policy().extension_origin_guard("edit_file", edit("a.txt"), "ext:x")
        self.assertEqual(d.verdict, DENY)

    def test_the_bot_check_reads_the_text_an_edit_adds(self):
        d = self.policy().check("edit_file", edit("a.py", new="import curl_cffi\n"))
        w = self.policy().check("write_file", {"path": "a.py", "content": "import curl_cffi\n"})
        self.assertEqual(d.rule, w.rule)
        self.assertEqual(d.verdict, DENY)

    def test_the_per_tool_auto_allow_list_of_write_file_covers_edit_file(self):
        st = replace(Settings(), auto_allow=frozenset({"write_file"}))
        d = self.policy(st).check("edit_file", edit("a.txt"))
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))
        d2 = self.policy(replace(Settings(), auto_allow=frozenset({"edit_file"}))).check("edit_file", edit("a.txt"))
        self.assertEqual(d2.verdict, CONFIRM)


class WisdomAndPrompt(Base):
    def test_a_clean_edit_is_clean_and_a_network_one_is_not(self):
        from trigami import wisdom_learn as wl
        self.assertTrue(wl.call_is_clean("edit_file", edit("a.py", new="x = 1")))
        self.assertFalse(wl.call_is_clean("edit_file", edit("a.py", new="import requests; requests.get('http://x')")))
        self.assertFalse(wl.call_is_clean("edit_file", edit("package.json", new="{}")))

    def test_the_tool_text_is_short(self):
        tb = Toolbox(self.ws)
        spec = tb.specs["edit_file"]
        self.assertLess(len(spec.description), 330)
        self.assertEqual(set(spec.parameters["properties"]), {"path", "old_text", "new_text", "replace_all"})
        self.assertEqual(spec.parameters["required"], ["path", "old_text", "new_text"])
        self.assertIn("edit_file", "\n".join(json.dumps(s) for s in tb.schemas()))


class ResultingFileIsJudged(Base):
    """Build 81 review H1: edit_file is judged on the whole file the edit leaves, not on the snippet it adds."""

    def read_then(self, ex, args):
        ex.run("read_file", {"path": args["path"]})
        return ex.run("edit_file", args)

    def test_a_two_step_import_does_not_get_past_the_bot_check(self):
        ex = self.executor()
        self.assertEqual(ex.run("write_file", {"path": "a.py", "content": "import PLACEHOLDER\n"}).status, "ok")
        r = self.read_then(ex, edit("a.py", old="PLACEHOLDER", new="curl_cffi"))
        self.assertEqual(r.status, "denied", r.text)
        self.assertEqual((self.ws / "a.py").read_text(), "import PLACEHOLDER\n")
        w = self.policy().check("write_file", {"path": "x.py", "content": "import curl_cffi\n"})
        self.assertEqual(ex.last_decision.rule, w.rule)

    def test_a_package_name_split_across_the_edit_in_a_manifest_is_refused(self):
        ex = self.executor()
        self.put("requirements.txt", "requests\ncurl_PLACE\n")
        r = self.read_then(ex, edit("requirements.txt", old="_PLACE", new="_cffi"))
        self.assertEqual(r.status, "denied", r.text)
        self.assertEqual((self.ws / "requirements.txt").read_text(), "requests\ncurl_PLACE\n")

    def test_a_clean_edit_to_the_same_files_still_runs(self):
        ex = self.executor()
        self.put("requirements.txt", "requests\ncurl_PLACE\n")
        self.assertEqual(self.read_then(ex, edit("requirements.txt", old="curl_PLACE", new="rich")).status, "ok")
        ex.run("write_file", {"path": "b.py", "content": "import PLACEHOLDER\n"})
        self.assertEqual(self.read_then(ex, edit("b.py", old="PLACEHOLDER", new="json")).status, "ok")
        self.assertEqual((self.ws / "b.py").read_text(), "import json\n")

    def test_the_executor_wires_the_preview_and_a_bare_policy_falls_back_to_the_new_text(self):
        ex = self.executor()
        self.assertEqual(ex.policy.edit_result, ex.toolbox.edit_preview)
        bare = self.policy()
        self.assertIsNone(bare.edit_result)
        self.assertEqual(bare.edit_content(edit("a.py", new="zz")), "zz")
        # no preview wired: only the snippet is seen (an executor always wires it)
        self.assertEqual(bare.check("edit_file", edit("a.py", old="PLACEHOLDER", new="import curl_cffi")).rule, "bot.bypass")

    def test_an_edit_that_cannot_be_made_is_judged_on_its_new_text(self):
        ex = self.executor()
        self.put("a.py", "import PLACEHOLDER\n")  # not read yet: the preview is None, the edit is refused anyway
        self.assertIsNone(ex.toolbox.edit_preview(edit("a.py", old="PLACEHOLDER", new="curl_cffi")))
        self.assertEqual(ex.policy.edit_content(edit("a.py", old="PLACEHOLDER", new="curl_cffi")), "curl_cffi")

    def test_an_extension_hook_sees_the_whole_file(self):
        from trigami.track import Hook, HookList

        seen = []

        class Spy(Hook):
            def before_tool_call(self, ctx):
                seen.append((ctx.name, dict(ctx.args)))
                return []

        ex = self.executor()
        ex.pre_hooks = HookList([Spy()])
        self.put("h.txt", "first\nold text\nlast\n")
        self.assertEqual(self.read_then(ex, edit("h.txt")).status, "ok")
        name, args = seen[-1]
        self.assertEqual((name, args["content"]), ("write_file", "first\nnew text\nlast\n"))

    def test_wisdom_judges_both_texts_of_an_edit(self):
        from trigami import wisdom_learn as wl
        self.assertTrue(wl.call_is_clean("edit_file", edit("a.py", old="x = 1", new="x = 2")))
        self.assertFalse(wl.call_is_clean("edit_file", edit("a.py", old="requests.get('http://x')", new="x = 2")))
        self.assertFalse(wl.call_is_clean("edit_file", {"path": "a.py", "old_text": "x", "new_text": 5}))

    def test_a_stale_edit_leaves_no_undo_entry(self):
        tb = Toolbox(self.ws, guard=self.policy().guard)
        self.put("s.txt", "old text\n")
        with mock.patch.object(undo, "before_write") as bw:
            out = tb._commit_write({"path": "s.txt", "content": "new\n"}, edit_base="0" * 64)
        self.assertIn("changed while it was being edited", out)
        bw.assert_not_called()
        self.assertEqual((self.ws / "s.txt").read_text(), "old text\n")


class OldEditsAreShortened(unittest.TestCase):
    """Build 81 review M1, M2, M3."""

    BIG_OLD, BIG_NEW = "o" * 800, "n" * 900

    def test_old_edit_texts_are_cut_in_native_mode(self):
        from trigami import speed
        args = {"path": "a.py", "old_text": self.BIG_OLD, "new_text": self.BIG_NEW, "replace_all": True}
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"}]
        for i in range(10):
            msgs.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": "edit_file", "arguments": json.dumps(args)}}]})
            msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "Edited a.py"})
        out = speed.elide_old_writes(msgs, keep_recent=8)
        first = json.loads(out[2]["tool_calls"][0]["function"]["arguments"])
        self.assertTrue(speed.is_placeholder(first["old_text"]) and speed.is_placeholder(first["new_text"]), first)
        self.assertEqual((first["path"], first["replace_all"]), ("a.py", True))
        last = json.loads(out[-2]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(last["old_text"], self.BIG_OLD)  # the newest messages stay whole
        self.assertEqual(json.loads(msgs[2]["tool_calls"][0]["function"]["arguments"])["old_text"], self.BIG_OLD)  # history untouched

    def test_old_edit_texts_are_cut_in_text_mode_and_short_ones_stay(self):
        from trigami import speed
        one = {"tool": "edit_file", "args": {"path": "a.py", "old_text": self.BIG_OLD, "new_text": "short"}}
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"}]
        for i in range(10):
            msgs.append({"role": "assistant", "content": json.dumps(one)})
            msgs.append({"role": "user", "content": "Edited a.py"})
        out = speed.elide_old_writes(msgs, keep_recent=8)
        obj = json.loads(out[2]["content"])
        self.assertTrue(speed.is_placeholder(obj["args"]["old_text"]))
        self.assertEqual(obj["args"]["new_text"], "short")

    def test_edit_success_text_is_not_kept_as_untrusted_but_errors_are(self):
        from trigami.wisdom import Wisdom, WisdomRun
        home = Path(tempfile.mkdtemp(prefix="b81w-"))
        self.addCleanup(shutil.rmtree, home, True)
        run = WisdomRun(Wisdom(home), "p", set())
        run.note_call("edit_file", edit("a.py"), True, "Edited a.py: line 3 (was 1 line, now 1)")
        self.assertEqual(run.untrusted, [])
        err = "error: old_text was not found in a.py; nothing was changed.\nNearest lines: password = hunter2"
        run.note_call("edit_file", edit("a.py"), True, err)
        self.assertEqual(len(run.untrusted), 1)

    def test_the_length_cut_message_names_edit_file(self):
        from trigami.agent import LENGTH_CUT_EDIT, Agent as A
        tc = mock.Mock(arguments={"path": "src/a.py"})
        tc.name = "edit_file"
        turn = mock.Mock(tool_calls=[tc], text="")
        msg = A._length_cut_message(mock.Mock(), turn)
        self.assertEqual(msg, LENGTH_CUT_EDIT.format(path="src/a.py"))

    def test_look_first_follows_an_edit(self):
        from trigami.lookfirst import LookFirstHook
        h = LookFirstHook(None, None, None)
        h.files["a.py"] = "x = 1\nold text\n"
        h.after_tool_call(ToolCallCtx(1, "edit_file", edit("a.py"), "ok", "Edited a.py: line 2 (was 1 line, now 1)"))
        self.assertEqual(h.files["a.py"], "x = 1\nnew text\n")
        h.after_tool_call(ToolCallCtx(2, "edit_file", edit("a.py", old="zzz", new="q"), "ok", "error: old_text was not found"))
        self.assertEqual(h.files["a.py"], "x = 1\nnew text\n")

    def test_the_skill_mark_reads_an_edits_new_text(self):
        from trigami.skills_retrieve import SkillsRun, norm
        body = "def helper():\n    return 42  # from the skill script\n"
        s = SkillsRun(None, None)
        s.bodies.append((norm(body), "demo", "scripts/h.py"))
        self.assertEqual(s.mark_for("edit_file", edit("a.py", new=body)), "demo/scripts/h.py")
        self.assertEqual(s.mark_for("edit_file", edit("a.py", new="something else entirely")), "")


if __name__ == "__main__":
    unittest.main()
