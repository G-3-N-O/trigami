"""Build 64, the owner's binding item 10: Wisdom works with any engine and any model (worker A, Wisdom side).

Token caps follow the model's context window, each lesson records the model and engine it was learned with, scores are also kept
per model family, and no engine- or model-specific name is in the Wisdom or Memory modules."""
import ast
import io
import re
import sqlite3
import tokenize
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import wisdom as W
from trigami import wisdom_db as db
from trigami.wisdom import Wisdom, WisdomRun, family_of, model_info
from trigami.wisdom_caps import caps_for

NOW = 1_800_000_000.0
PKG = Path(__file__).resolve().parent.parent / "trigami"


def mk(w, n=1, **kw):
    rows = []
    for i in range(n):
        x = {"id": f"v{i}", "scope": "global", "trigger": {"keywords": [f"kw{i}"]}, "wrong": f"w{i}", "works": f"k{i}", "created": NOW,
             "last_used": NOW, "source": "retry", **kw}
        W.sign(x)
        rows.append(x)
    w._put_many(rows)
    return [x["id"] for x in rows]


@pytest.fixture
def w(tmp_path):
    return Wisdom(tmp_path, clock=lambda: NOW)


# ---- caps ---------------------------------------------------------------------------------------------------------------
class TestCaps:
    @pytest.mark.parametrize("window,run,moment,answer,pin,top,tiny", [
        (4_096, 50, 0, 0, 50, 0, True),
        (8_192, 50, 0, 0, 50, 0, True),
        (32_768, 750, 150, 250, 200, 2, False),  # 0.5 of the 64k numbers (5 * 0.5 = 2.5 rounds to 2)
        (65_536, 1500, 300, 500, 400, 5, False),
        (131_072, 3000, 600, 1000, 800, 10, False),
        (1_000_000, 3000, 600, 1000, 800, 10, False),  # never more than 2x
        (None, 1500, 300, 500, 400, 5, False),  # unknown: the 64k numbers
    ])
    def test_table(self, window, run, moment, answer, pin, top, tiny):
        c = caps_for(window)
        assert (c["run_tokens"], c["moment_tokens"], c["answer_tokens"], c["pin_tokens"], c["top_lessons"], c["tiny"]) == (run, moment, answer, pin, top, tiny)

    @pytest.mark.parametrize("bad", [None, 0, -5, "many", "", 2.5e-9, True, object()])
    def test_unknown_or_nonsense_is_the_64k_numbers(self, bad):
        c = caps_for(bad)
        assert (c["run_tokens"], c["moment_tokens"], c["answer_tokens"], c["pin_tokens"], c["top_lessons"], c["scale"]) == (1500, 300, 500, 400, 5, 1.0)

    def test_the_scale_is_linear_between_a_floor_and_a_ceiling(self):
        assert caps_for(16_384)["scale"] == 0.25 and caps_for(9_000)["scale"] == 0.25  # floor
        assert caps_for(49_152)["scale"] == 0.75 and caps_for(10**9)["scale"] == 2.0
        assert caps_for("65536")["run_tokens"] == 1500  # a number as text still works
        assert caps_for(100_000)["run_tokens"] < caps_for(120_000)["run_tokens"]

    def test_the_default_matches_the_module_constants(self):
        c = caps_for(None)
        assert (c["run_tokens"], c["moment_tokens"], c["top_lessons"], c["moment_lessons"], c["pin_tokens"]) == (
            W.RUN_TOKENS, W.MOMENT_TOKENS, W.TOP_LESSONS, W.MOMENT_LESSONS, W.PIN_TOKENS)

    def test_a_tiny_window_gives_pinned_lessons_only(self, w):
        ids = mk(w, 6, trigger={"keywords": ["robocopy"]}, wrong="robocopy locked file problem", works="pass the retry flags quietly")
        assert w.pin("v0", True) == ""
        run = WisdomRun(w, "p", set())
        run.configure(None, 4096)
        block = run.block()
        assert block.count("\n- ") == 1 and "robocopy locked file problem" in block
        assert run.question_note("robocopy locked file problem fix", "") == ""
        assert run.lookup(text="robocopy", command="robocopy a b") == []
        assert run.retry_hint("shell", {"command": "robocopy a b"}, "error: the process cannot access the file being used by another process") == ""
        assert len(ids) == 6

    def test_a_big_window_lifts_the_run_cap(self, w):
        mk(w, 60, trigger={"tool": "shell", "program": "gamma", "signature": "widget jammed while closing the hatch"}, wrong="w" * 200, works="k" * 90)
        small, big = WisdomRun(w, "p", set()), WisdomRun(w, "p", set())
        small.configure(None, 32_768)
        big.configure(None, 131_072)
        for run in (small, big):
            for _ in range(40):  # build 69: at a failure at most 2 lessons per look-up, so more look-ups to fill the run cap
                run.lookup(tool="shell", command="gamma go", error="error: the widget jammed while closing the hatch", how="retry")
        assert small.tokens <= 750 and big.tokens <= 3000 and big.tokens > 1500 > small.tokens - 1

    def test_unconfigured_runs_keep_the_old_numbers(self, w):
        run = WisdomRun(w, "p", set())
        assert run.caps == caps_for(None) and (run.model, run.engine, run.family) == ("", "", "")


# ---- model, engine, family ----------------------------------------------------------------------------------------------
FAMILIES = [("qwen3-32b-q4", "qwen3"), ("Qwen/Qwen3-32B-Instruct-GGUF", "qwen3"), ("qwen3", "qwen3"), ("llama3.1:8b-instruct-q4_K_M", "llama3"),
            ("claude-sonnet-4-5-20251001", "claude-sonnet"), ("gpt-4o-mini", "gpt-4o-mini"), ("gemma-2-9b-it", "gemma"), ("qwen2.5-coder-7b", "qwen2-coder"),
            ("mistral-7b-instruct-v0.2", "mistral"), ("models\\Foo-70B-AWQ", "foo"), ("Some Model v2", "some-model"), ("", ""), (None, ""), ("7b", "7b")]


class TestFamily:
    @pytest.mark.parametrize("model,family", FAMILIES)
    def test_derivation(self, model, family):
        assert family_of(model) == family

    def test_model_info_is_generic(self):
        e = SimpleNamespace(name="mybox", model="Org/Thing-13B-Q5", protocol="openai", engine="llamacpp")
        assert model_info(e) == ("Org/Thing-13B-Q5", "openai/llamacpp", "thing")
        assert model_info(SimpleNamespace(name="only-a-name", model="", protocol="ollama", engine="auto")) == ("only-a-name", "ollama", "only-a-name")
        assert model_info(SimpleNamespace()) == ("", "", "")

    def test_the_run_records_model_and_engine_on_what_it_saves_and_they_are_not_signed(self, w):
        run = WisdomRun(w, "p1", set())
        run.configure(SimpleNamespace(name="n", model="Acme-7B-Q4", protocol="openai", engine="vllm"), 32_768)
        run.note_call("shell", {"command": "robocopy a b"}, False, "error: the process cannot access the file because it is being used by another process")
        run.note_call("shell", {"command": "robocopy a b /R:1"}, True, "exit code 0")
        assert run.save("robocopy hit a locked file", "pass /R:1 /W:1").startswith("Saved")
        x = w._bank_view()[0]
        assert (x["model"], x["engine"]) == ("Acme-7B-Q4", "openai/vllm")
        assert x["status"] == "verified" or w.approve(x["id"])  # a retry in a clean run is verified by the auto-approval setting (safe)
        c = db.connect(w.home)
        try:
            c.execute("UPDATE lessons SET model='another', engine='else' WHERE id=?", (x["id"],))
        finally:
            c.close()
        assert W.is_verified(w.get(x["id"]))  # neither is part of the signature

    def test_typed_lessons_can_carry_them_too_and_default_to_empty(self, w):
        _, a = w.add_user("a typed problem", "a typed fix", model="m1", engine="e1")
        _, b = w.add_user("another typed problem", "another typed fix")
        assert (a["model"], a["engine"], b["model"], b["engine"]) == ("m1", "e1", "", "")

    def test_a_merge_with_new_text_takes_the_new_model(self, w):
        w.add(scope="global", trigger={"keywords": ["z"]}, wrong="same trigger old", works="old fix", source="retry", model="old-model", engine="a")
        _, x = w.add(scope="global", trigger={"keywords": ["z"]}, wrong="same trigger new", works="new fix", source="retry", model="new-model", engine="b")
        assert (x["model"], x["engine"]) == ("new-model", "b")


# ---- schema 1 -> 2 ------------------------------------------------------------------------------------------------------
V1_COLUMNS = ("id", "problem", "fix", "error", "tags", "scope", "trig", "software", "version", "source", "status", "verified_by", "approval", "user_edited",
              "pinned", "shown", "helped", "unhelped", "thumbs_up", "thumbs_down", "score", "created", "last_used", "updated")


def make_v1(home: Path) -> dict:
    """A schema 1 database made from the 1.11.0-build-64-first-cut statements (no model, engine, family or scores)."""
    (home / "lessons").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(home / "lessons" / "wisdom.sqlite3"), isolation_level=None)
    for stmt in db._SCHEMA:
        conn.execute(stmt)
    conn.execute("INSERT INTO meta(key, value) VALUES('schema_version', '1')")
    conn.execute("INSERT INTO meta(key, value) VALUES('migrated_from', 'json-1.10.2:1 imported')")
    x = {"id": "old1", "scope": "global", "trigger": {"program": "robocopy"}, "wrong": "old problem", "works": "old fix", "source": "retry", "status": "verified",
         "verified_by": "user", "created": NOW, "last_used": NOW}
    x["approval"] = W._signature(x)
    conn.execute(f"INSERT INTO lessons({', '.join(V1_COLUMNS)}) VALUES({', '.join('?' * len(V1_COLUMNS))})",
                 ("old1", "old problem", "old fix", "", "", "global", '{"program": "robocopy"}', "", "", "retry", "verified", "user", x["approval"], 0, 0, 2, 1, 0, 0, 0, 1.0,
                  NOW, NOW, NOW))
    conn.execute("INSERT INTO shown_log(run_id, lesson_id, how) VALUES('r0', 'old1', 'top')")
    conn.close()
    return x


class TestSchemaUpgrade:
    def test_one_to_two_keeps_every_row_and_signature(self, tmp_path):
        x = make_v1(tmp_path)
        w = Wisdom(tmp_path)  # opening upgrades
        c = db.connect(tmp_path)
        try:
            assert db.get_meta(c, "schema_version") == "2"
            cols = {r[1] for r in c.execute("PRAGMA table_info(lessons)")}
            assert {"model", "engine"} <= cols and "family" in {r[1] for r in c.execute("PRAGMA table_info(shown_log)")}
            assert c.execute("SELECT COUNT(*) FROM scores").fetchone()[0] == 0
        finally:
            c.close()
        row = w.get("old1")
        assert (row["model"], row["engine"]) == ("", "") and (row["shown"], row["helped"]) == (2, 1)
        assert W.is_verified(row) and row["approval"] == x["approval"] and W.content_hash(row) == W.content_hash(x)
        assert w.search("old problem fix", "p", set())  # the index still works
        assert w.feedback("r0", True) == 1  # a shown_log row from before has an empty family

    def test_idempotent_and_safe_to_repeat(self, tmp_path):
        make_v1(tmp_path)
        for _ in range(3):
            db.connect(tmp_path).close()
        db._upgrade(db.connect(tmp_path))  # forced again on a current database: nothing breaks
        c = db.connect(tmp_path)
        try:
            assert [r[1] for r in c.execute("PRAGMA table_info(lessons)")].count("model") == 1
            assert db.get_meta(c, "schema_version") == "2"
        finally:
            c.close()

    def test_a_new_database_is_version_two_at_once(self, tmp_path):
        c = db.connect(tmp_path)
        try:
            assert db.get_meta(c, "schema_version") == "2"
            assert "scores" in {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
        finally:
            c.close()

    def test_the_json_migration_still_works_on_the_new_schema(self, tmp_path):
        import shutil
        fix = Path(__file__).parent / "fixtures" / "wisdom_1_10_2"
        (tmp_path / "lessons").mkdir()
        for n in ("bank.json", "state.json"):
            shutil.copyfile(fix / n, tmp_path / "lessons" / n)
        rows = Wisdom(tmp_path)._bank_view()
        assert len(rows) == 7 and all((r["model"], r["engine"]) == ("", "") for r in rows)


# ---- per-family scores --------------------------------------------------------------------------------------------------
class TestFamilyScores:
    def setup_pair(self, w):
        """Two verified lessons that match a question the same way; A has the better global score, B the better one for family qx."""
        for lid, fix in (("A", "alpha"), ("B", "beta")):
            x = {"id": lid, "scope": "global", "trigger": {}, "wrong": "printer queue stuck badly", "works": f"clear the spooler {fix}", "created": NOW, "last_used": NOW,
                 "source": "retry", "helped": 8 if lid == "A" else 0}
            W.sign(x)
            w._put(x)

    def first(self, w, family=""):
        return [x["id"] for _s, x in w.search("printer queue stuck badly", "p", set(), family=family)][0]

    def test_counters_are_kept_per_family_wherever_the_global_ones_move(self, w):
        self.setup_pair(w)
        w.count_shown(["A"], "qx")
        w.count_result("A", True, "qx")
        w.count_result("A", False, "qy")
        w.log_shown("r1", ["A"], "top", "qx")
        assert w.feedback("r1", False) == 1
        c = db.connect(w.home)
        try:
            got = {r["family"]: dict(r) for r in c.execute("SELECT * FROM scores WHERE lesson_id='A'")}
        finally:
            c.close()
        qx, qy = got["qx"], got["qy"]
        assert (qx["shown"], qx["helped"], qx["unhelped"], qx["thumbs_down"]) == (1, 1, 0, 1) and qx["score"] == 1 - 4
        assert (qy["shown"], qy["unhelped"]) == (0, 1) and qy["score"] == -1.5
        a = w.get("A")
        assert (a["shown"], a["helped"], a["unhelped"], a["thumbs_down"]) == (1, 9, 1, 1)  # the global counters moved too

    def test_a_family_with_three_showings_orders_by_its_own_score(self, w):
        self.setup_pair(w)
        assert self.first(w) == "A" and self.first(w, "qx") == "A"  # no history yet: the global score
        for _ in range(3):
            w.count_shown(["A", "B"], "qx")
        w.count_result("A", False, "qx")
        w.count_result("A", False, "qx")  # A: -3 in family qx
        w.count_result("B", True, "qx")  # B: +1 in family qx
        assert self.first(w, "qx") == "B"  # the family score, since both were shown 3 times
        assert self.first(w, "other") == "A" and self.first(w) == "A"  # another family, and no family: global

    def test_fewer_than_three_showings_uses_the_global_score(self, w):
        self.setup_pair(w)
        w.count_shown(["A", "B"], "qx")
        w.count_shown(["A", "B"], "qx")
        w.count_result("A", False, "qx")
        w.count_result("B", True, "qx")
        assert self.first(w, "qx") == "A"
        assert w.family_scores("qx", ["A", "B"]) == {}

    def test_trigger_match_orders_by_family_score_too(self, w):
        """Build 66, item 15: `match` uses the family score once the family has seen the lesson FAMILY_MIN_SHOWN times."""
        for lid, helped in (("A", 8), ("B", 0)):
            x = {"id": lid, "scope": "global", "trigger": {"keywords": ["spooler"]}, "wrong": f"w {lid}", "works": f"fix {lid}", "created": NOW,
                 "last_used": NOW, "source": "retry", "helped": helped}
            W.sign(x)
            w._put(x)

        def order(family=""):
            return [x["id"] for _s, x in w.match("p", set(), text="the spooler hangs", family=family)]
        assert order() == ["A", "B"] and order("qx") == ["A", "B"]  # no family history: the global score
        for _ in range(W.FAMILY_MIN_SHOWN):
            w.count_shown(["A", "B"], "qx")
        w.count_result("A", False, "qx")
        w.count_result("A", False, "qx")
        w.count_result("B", True, "qx")
        assert order("qx") == ["B", "A"]  # the family score
        assert order("other") == ["A", "B"] and order() == ["A", "B"]

    def test_the_constant_block_orders_by_family_too(self, w):
        self.setup_pair(w)
        w._put({"id": "C", "scope": "global", "trigger": {}, "wrong": "unrelated third", "works": "third fix", "created": NOW, "last_used": NOW, "source": "retry"})
        w._mut("C", resign=True)
        for _ in range(3):
            w.count_shown(["A", "B"], "qx")
        w.count_result("A", False, "qx")
        top = w.top("p", set(), limit=1, family="qx")
        assert top[0]["id"] != "A"
        assert w.top("p", set(), limit=1)[0]["id"] == "A"

    def test_a_run_records_its_own_family(self, w):
        self.setup_pair(w)
        run = WisdomRun(w, "p", set())
        run.configure(SimpleNamespace(name="n", model="Qx-8B-Q4", protocol="openai", engine="auto"), None)
        run.run_id = "r9"
        assert w.pin("A", True) == ""  # build 69: the block holds pinned lessons only
        assert run.family == "qx" and run.block()
        c = db.connect(w.home)
        try:
            assert c.execute("SELECT family FROM shown_log WHERE run_id='r9' LIMIT 1").fetchone()[0] == "qx"
            assert c.execute("SELECT shown FROM scores WHERE family='qx' LIMIT 1").fetchone()[0] == 1
        finally:
            c.close()

    def test_deleting_a_lesson_removes_its_family_rows(self, w):
        self.setup_pair(w)
        w.count_shown(["A"], "qx")
        assert w.delete("A")
        c = db.connect(w.home)
        try:
            assert c.execute("SELECT COUNT(*) FROM scores WHERE lesson_id='A'").fetchone()[0] == 0
        finally:
            c.close()


# ---- storage stays stdlib ----------------------------------------------------------------------------------------------
def test_storage_and_search_use_only_the_standard_library():
    import sys
    allowed = set(sys.stdlib_module_names) | {"trigami"}
    for name in ("wisdom.py", "wisdom_db.py", "wisdom_caps.py", "wisdom_retrieve.py", "wisdom_learn.py"):
        tree = ast.parse((PKG / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
            for m in mods:
                assert m.split(".")[0] in allowed, (name, m)


# ---- no engine or model names ------------------------------------------------------------------------------------------
BANNED = re.compile(r"basalt", re.IGNORECASE)


def code_hits(path: Path) -> list[str]:
    """Lines where a banned word is in code or a string, not in a comment or a docstring."""
    src = path.read_text(encoding="utf-8")
    docs = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docs.add((first.value.lineno, first.value.col_offset))
    hits = []
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT or (tok.type == tokenize.STRING and tok.start in docs):
            continue
        if BANNED.search(tok.string):
            hits.append(f"{path.name}:{tok.start[0]}: {tok.string[:60]}")
    return hits


def test_no_engine_specific_strings_in_wisdom_or_memory():
    files = sorted({*PKG.glob("wisdom*.py"), *PKG.glob("memory*.py")})
    assert {f.name for f in files} >= {"wisdom.py", "wisdom_db.py", "wisdom_caps.py", "memory.py", "memory_db.py", "memory_pictures.py"}
    hits = [h for f in files for h in code_hits(f)]
    assert hits == [], hits


def test_the_scanner_itself_catches_code_and_ignores_comments(tmp_path):
    p = tmp_path / "m.py"
    p.write_text('"""A Basalt docstring."""\nx = 1  # Basalt in a comment\ny = "uses Basalt here"\ndef f():\n    """Basalt again"""\n    return BASALT_URL\n', encoding="utf-8")
    assert [h.split(":")[1] for h in code_hits(p)] == ["3", "6"]
