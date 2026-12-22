"""Build 89: the file map that survives trims (trigami/filemap.py). Real Agent loop and Tracker; the model is a script. No network, no real model."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import filemap
from trigami.agent import Agent
from trigami.filemap import FileMap, build_map
from trigami.track import FILEMAP_EVERY, AnchorLog, Tracker, estimate_tokens

from .gate_helpers import call, say
from .test_b85_stuck import Model, Stuck

MARK = "Project files (name:"
PY = ("import os\n\nclass Executor:\n    def __init__(self):\n        pass\n\n    def execute(self, q):\n        return q\n\n"
      "    def _select(self, q):\n        return q\n\n\ndef eval_expr(e):\n    return e\n")


def common_prefix(a: str, b: str) -> int:
    return len(os.path.commonprefix([a, b]))


def prefix_ratio(payloads: list[list[dict]]) -> float:
    """Mean over consecutive requests of (shared leading characters) / (length of the newer request): a stand-in for a server's prompt-cache hit rate."""
    ratios = []
    for old, new in zip(payloads, payloads[1:]):
        a, b = json.dumps(old, sort_keys=True), json.dumps(new, sort_keys=True)
        ratios.append(common_prefix(a, b) / max(1, len(b)))
    return sum(ratios) / len(ratios) if ratios else 1.0


def same(a, b) -> bool:
    """Equal as JSON, with the scripted call ids (a global counter) made alike."""
    norm = lambda x: re.sub(r'"c\d+"', '"c"', json.dumps(x, sort_keys=True))
    return norm(a) == norm(b)


def note_chars(payloads: list[list[dict]]) -> int:
    """Characters of progress notes and file maps in the last request (every note sent stays in the history)."""
    last = payloads[-1]
    return sum(len(str(m.get("content"))) for m in last if "Harness progress note" in str(m.get("content")) or MARK in str(m.get("content")))


class MapCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def put(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p


class TestMapContent(MapCase):
    def test_python_names_and_lines(self):
        self.put("minisql/executor.py", PY)
        text = build_map(self.root)
        self.assertTrue(text.startswith(filemap.HEADER))
        self.assertIn("minisql/executor.py", text)
        self.assertIn("class Executor 3 (__init__ 4, execute 7, _select 10)", text)
        self.assertIn("def eval_expr 14", text)

    def test_non_python_and_broken_python(self):
        self.put("web/app.js", "export function boot() {}\nclass Panel {}\n  function inner() {}\nconst x = 1;\n")
        self.put("half.py", "def ok():\n    pass\n\ndef broken(:\n")  # does not parse: the pattern scan still lists it
        text = build_map(self.root)
        self.assertIn("web/app.js", text)
        self.assertIn("def boot 1", text)
        self.assertIn("class Panel 2", text)
        self.assertNotIn("inner", text)
        self.assertIn("def ok 1", text)

    def test_skips_and_secrets(self):
        self.put("keep.py", "def a():\n    pass\n")
        self.put(".env", "KEY=1\n")
        self.put("secrets.py", "def s():\n    pass\n")
        self.put("sub/.env.py", "def e():\n    pass\n")
        self.put(".git/hook.py", "def g():\n    pass\n")
        self.put(".trigami/x.py", "def t():\n    pass\n")
        self.put("venv/lib/m.py", "def v():\n    pass\n")
        self.put("node_modules/p/i.js", "function n() {}\n")
        self.put("img.png", "binary")
        text = build_map(self.root)
        self.assertIn("keep.py", text)
        for bad in (".env", "hook.py", "x.py", "m.py", "i.js", "img.png"):
            self.assertNotIn(bad, text)

    def test_guard_veto(self):
        self.put("ok.py", "def a():\n    pass\n")
        self.put("denied/no.py", "def b():\n    pass\n")
        text = build_map(self.root, allow=lambda rel: not rel.startswith("denied/"))
        self.assertIn("ok.py", text)
        self.assertNotIn("no.py", text)
        self.assertEqual(build_map(self.root, allow=lambda rel: 1 / 0), "")  # a guard that raises leaves files out, never stops the map

    def test_cap_and_more_files(self):
        for i in range(60):
            self.put(f"pkg/mod_{i:02d}.py", "".join(f"def func_{i}_{j}():\n    pass\n\n" for j in range(30)))
        text = build_map(self.root)
        self.assertLessEqual(len(text), filemap.MAP_CHARS)
        self.assertRegex(text, r"\.\.\. and \d+ more files$")
        self.assertTrue(all(len(line) <= filemap.LINE_CHARS + 5 for line in text.splitlines()))

    def test_touched_first_then_largest(self):
        self.put("big.py", "def a():\n    pass\n" * 200)
        self.put("small.py", "def b():\n    pass\n")
        self.put("mid.py", "def c():\n    pass\n" * 20)
        rows = FileMap(self.root).entries(["small.py"])
        self.assertEqual([r[0] for r in rows], ["small.py", "big.py", "mid.py"])

    def test_big_file_listed_by_size_only(self):
        self.put("huge.py", "def a():\n    pass\n" + "# pad\n" * 70_000)
        fm = FileMap(self.root)
        text = fm.text()
        self.assertIn("huge.py", text)
        self.assertNotIn("def a", text)
        self.assertEqual(fm.parses, 0)

    def test_refresh_only_on_change(self):
        self.put("a.py", "def a():\n    pass\n")
        fm = FileMap(self.root)
        fm.text()
        self.assertEqual((fm.scans, fm.parses), (1, 1))
        for _ in range(5):
            fm.text()
            fm.signature()
        self.assertEqual((fm.scans, fm.parses), (1, 1))  # nothing changed: no walk, no parse
        self.put("b.py", "def b():\n    pass\n")
        fm.dirty = True
        fm.text()
        self.assertEqual((fm.scans, fm.parses), (2, 2))  # a.py came from the cache
        p = self.put("a.py", "def a():\n    pass\n\ndef a2():\n    pass\n")
        os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 5))
        fm.dirty = True
        self.assertIn("def a2", fm.text())
        self.assertEqual(fm.parses, 3)

    def test_signature_ignores_sizes_and_line_moves(self):
        p = self.put("a.py", "def a():\n    pass\n")
        fm = FileMap(self.root)
        sig = fm.signature()
        p.write_text("\n\n# comment\ndef a():\n    return 1\n", encoding="utf-8")
        os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 5))
        fm.dirty = True
        self.assertEqual(fm.signature(), sig)
        self.put("b.py", "def b():\n    pass\n")
        fm.dirty = True
        self.assertNotEqual(fm.signature(), sig)


class TestTrackerNote(MapCase):
    def make(self):
        self.put("a.py", "def a():\n    pass\n")
        tr = Tracker("make a thing", 100, ladder=None)
        tr.fm = FileMap(self.root)
        return tr

    def test_periodic_note_carries_map_only_when_names_change(self):
        tr = self.make()
        first = tr.anchor(2)
        self.assertNotIn(MARK, first)  # build 89 review: a folder that was already populated at the start is no news
        self.put("c.py", "def c():\n    pass\n")
        tr.fm.dirty = True
        self.assertIn("c.py", tr.anchor(10))
        for step in (18, 34):  # notes with the task are due, the names did not change
            note = tr.anchor(step)
            self.assertTrue(note)
            self.assertNotIn(MARK, note)
        self.put("b.py", "def b():\n    pass\n")
        tr.fm.dirty = True
        self.assertIn("b.py", tr.anchor(42))
        self.assertNotIn(MARK, tr.anchor(50))

    def test_a_populated_folder_gets_no_map_at_the_first_note_but_a_changed_set_does(self):
        tr = self.make()
        for step in (2, 10, 18):
            self.assertNotIn(MARK, tr.anchor(step))
        tr2 = self.make()
        tr2.anchor(1)  # seeded at the run's first call
        self.put("new.py", "def n():\n    pass\n")
        tr2.fm.dirty = True
        self.assertIn("new.py", tr2.anchor(2))

    def test_a_changed_map_alone_does_not_make_a_note_due(self):
        tr = self.make()
        tr.anchor(2)
        self.put("b.py", "def b():\n    pass\n")
        tr.fm.dirty = True
        self.assertEqual(tr.anchor(3), "")

    def test_map_is_not_built_on_a_step_without_a_note(self):
        tr = self.make()
        tr.anchor(2)
        scans = tr.fm.scans
        for step in range(3, 9):
            self.assertEqual(tr.anchor(step), "")
        self.assertEqual(tr.fm.scans, scans)

    def test_compaction_restates_the_map(self):
        tr = self.make()
        tr.anchor(2)
        tr.on_compaction(mock.Mock(before=10, after=3, method="summary", tokens_before=0, tokens_after=0, manual=False))
        self.assertIn(MARK, tr.anchor(5))

    def test_every_trim_carries_the_map(self):
        """Build 93: trims are rare and deep, so the map goes out with each one (build 89 sent every 4th)."""
        self.assertEqual(FILEMAP_EVERY, 1)
        tr = self.make()
        tr.anchor(2)
        tr.filemap_note(force=True)  # the map has gone out once
        sent = [bool(tr.filemap_at_elision()) for _ in range(9)]
        self.assertEqual(sent, [True] * 9)
        tr.on_compaction(mock.Mock(before=10, after=3, method="summary", tokens_before=0, tokens_after=0, manual=False))
        self.assertTrue(tr.filemap_at_elision())

    def test_force_gives_the_map_again(self):
        tr = self.make()
        tr.anchor(2)
        self.assertEqual(tr.filemap_note(), "")
        self.assertIn(MARK, tr.filemap_note(force=True))

    def test_no_map_without_filemap(self):
        tr = Tracker("goal", 100, ladder=None)
        self.assertNotIn(MARK, tr.anchor(2))

    def test_anchor_log_append_keeps_the_note(self):
        log = AnchorLog()
        msgs = [{"role": "user", "content": "task"}]
        log.add(msgs, "NOTE")
        log.append(msgs, "MAP")
        self.assertEqual(log.apply(msgs)[0]["content"], "task\n\nNOTE\nMAP")
        other = [{"role": "user", "content": "x"}]
        log.append(other, "MAP")
        self.assertEqual(log.apply(other)[0]["content"], "x\n\nMAP")


class RunCase(Stuck):
    """A scripted run on a folder that already holds files: every model call writes a file; the cut points are made low so elisions happen."""

    STEPS = 60

    def setUp(self):
        super().setUp()
        (self.root / "engine.py").write_text(PY)
        (self.root / ".env").write_text("SECRET=1\n")
        self.enterContext(mock.patch("trigami.agent.ELIDE_AT_TOKENS", 600))  # build 93: nominal budget 750, so a trim is due at 600 tokens and must free 112

    def run_script(self, feature=True, steps=None):
        steps = steps or self.STEPS
        for f in self.root.glob("mod*.py"):
            f.unlink()

        def rule(messages, n):
            if n >= steps:
                return say("All done.")
            body = "".join(f"def f{n}_{j}(x):\n    return x + {j}\n\n" for j in range(30))
            return call("write_file", path=f"mod{n % 6}.py", content=body)
        self.model = Model(rule)
        agent = self.build(self.model, max_steps=steps + 20, elide_after=12, ladder=False)
        patch = mock.patch.object(Agent, "_start_filemap", lambda *a: None) if not feature else mock.patch.object(Agent, "_start_filemap", Agent._start_filemap)
        with patch:
            res = self.run_agent(agent)
        self.agent = agent
        return res

    def maps_in(self, payload):
        return [i for i, m in enumerate(payload) if MARK in str(m.get("content"))]


class TestInRun(RunCase):
    def test_map_goes_out_with_the_elision_and_not_the_secret(self):
        self.run_script()
        elisions = [d for k, d in self.events if k == "elision"]
        self.assertGreaterEqual(len(elisions), 2)
        last = self.model.calls[-1]
        text = "\n".join(str(m.get("content")) for m in last)
        self.assertIn("engine.py", text)
        self.assertIn("class Executor 3", text)
        self.assertNotIn(".env", text.split(MARK, 1)[1].split("\n\n")[0])
        # build 93: a map goes out with every trim (FILEMAP_EVERY is 1); trims are rare, so the notes that stay in the history are few
        self.assertGreaterEqual(len(self.maps_in(last)), len(elisions) // FILEMAP_EVERY)

    def test_the_first_map_does_not_touch_the_cached_prefix(self):
        self.run_script(feature=False)
        off = [list(c) for c in self.model.calls]
        self.run_script(feature=True)
        on = [list(c) for c in self.model.calls]
        k = next(i for i, p in enumerate(on) if self.maps_in(p))
        self.assertEqual(k, 1)  # the first progress note, at model call 2
        self.assertTrue(same(on[k][:-1], off[k][:-1]))  # the history before the last message is byte-identical
        self.assertTrue(str(on[k][-1]["content"]).startswith(str(off[k][-1]["content"]).split("\n\n[Harness progress note")[0]))
        self.assertIn(MARK, str(on[k][-1]["content"]))
        self.assertNotIn(MARK, str(off[k][-1]["content"]))

    def test_the_map_is_always_after_the_history_it_joined(self):
        """Every request starts with the previous request's messages, except where an elision or a compaction cut the history."""
        self.run_script()
        cuts = {d["messages"] for k, d in self.events if k == "elision"}
        broke = 0
        for old, new in zip(self.model.calls, self.model.calls[1:]):
            n = min(len(old), len(new)) - 1
            if json.dumps(old[:n]) != json.dumps(new[:n]):
                broke += 1
        self.assertLessEqual(broke, len(cuts))

    def test_forced_elision_sends_no_map_and_the_next_due_note_does(self):
        agent = self.build(Model(lambda m, n: say("x")), elide_after=4, ladder=False)
        tr = Tracker("goal", 100, ladder=None)
        tr.fm = FileMap(self.root)
        tr.anchor(2)
        tr.filemap_note(force=True)  # the map has gone out once
        agent._tracker = tr
        msgs = [{"role": "user", "content": "task"}]
        for i in range(20):
            msgs += [{"role": "assistant", "content": f"a{i}"}, {"role": "user", "content": f"u{i}"}]
        out = agent._payload(msgs, "", [], force_elide=True)
        self.assertGreater(agent._elide_cut, 0)
        self.assertFalse(any(MARK in str(m.get("content")) for m in out))
        self.assertIn(MARK, tr.anchor(10))  # the next refresh note carries it

    def test_measure_prefix_ratio_with_and_without(self):
        self.run_script(feature=False)
        off = [list(c) for c in self.model.calls]
        self.run_script(feature=True)
        on = [list(c) for c in self.model.calls]
        r_off, r_on = prefix_ratio(off), prefix_ratio(on)
        self.assertGreater(r_on, 0.5)
        self.assertGreater(r_on, r_off - 0.05)  # the map costs the cache almost nothing
        self.assertGreater(note_chars(on), note_chars(off))


class TestTokens(MapCase):
    def test_token_estimate_is_a_few_hundred(self):
        for i in range(30):
            self.put(f"p/m{i}.py", PY)
        text = build_map(self.root)
        self.assertLess(estimate_tokens([{"role": "user", "content": text}]), 600)


if __name__ == "__main__":
    unittest.main()
