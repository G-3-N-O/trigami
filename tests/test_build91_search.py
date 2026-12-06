"""Build 91: the harness never searches the same query twice in a run, and a query has no file names.

help_query is a pure function; HelpSteps.search runs against a stub agent (no network, no real home folder).
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trigami import helpsteps
from trigami.helpsteps import HelpSteps, help_query


class QueryCleaning(unittest.TestCase):
    def test_file_names_are_dropped_from_an_error_query(self):
        q = help_query(dict(cmd="python pk5.py", err="AttributeError: 'Engine' object has no attribute index_tree", raw="",
                            files=["executor.py"]))
        self.assertTrue(q.startswith("python AttributeError"), q)
        for bad in ("pk5.py", "executor.py"):
            self.assertNotIn(bad, q.split())

    def test_the_run8_examples(self):
        clean = helpsteps._clean_query
        self.assertEqual(clean("python AttributeError Engine index_tree pk5.py executor.py".split()), "python AttributeError Engine index_tree".split())
        self.assertEqual(clean("python TypeError bytes and int read scan3.py btree.py".split()), "python TypeError bytes and int read".split())
        self.assertEqual(clean("python ValueError invalid literal for int with main grade.py database.py".split()),
                         "python ValueError invalid literal for int with main".split())
        self.assertEqual(clean("python grade.py >=98% failing cases executor.py mismatches".split()), [])

    def test_a_scored_check_with_only_generic_words_makes_no_query(self):
        q = help_query(dict(cmd="python grade.py", err="grade.py stays at 91.2% (target 98%)", scored=True, classes="", label="grade.py",
                            files=["minisql/executor.py", "grade.py"]))
        self.assertEqual(q, "")

    def test_paths_are_dropped(self):
        self.assertEqual(helpsteps._clean_query(r"python ValueError bad src/a/b C:\x\y".split()), "python ValueError bad".split())


class OncePerRun(unittest.TestCase):
    def make(self):
        calls = []

        def run(name, args):
            calls.append(args["query"])
            return SimpleNamespace(status="ok", text="found one\nmore")

        agent = SimpleNamespace(executor=SimpleNamespace(toolbox=SimpleNamespace(specs={"web_search": 1}), run=run), provider=None,
                                _tracker=None, _err_text="", _audit_event=lambda *a, **k: None, wisdom_run=None)
        hs = HelpSteps(agent)
        hs.start("run-a")
        return hs, calls

    def test_a_repeated_query_is_not_searched_twice_and_the_rung_is_done(self):
        hs, calls = self.make()
        with mock.patch.object(helpsteps.helplog, "record"), mock.patch.object(hs, "_query", return_value="python AttributeError Engine"):
            first = hs.search("stuck")
            second = hs.search("stuck")
            with mock.patch.object(hs, "_query", return_value="Python  AttributeError Engine "):
                third = hs.search("stuck")
        self.assertEqual(calls, ["python AttributeError Engine"])
        self.assertTrue(first.text)
        self.assertFalse(second.text)
        self.assertTrue(second.reason)
        self.assertFalse(third.text)  # case and spacing do not make a new query

    def test_a_new_run_searches_again(self):
        hs, calls = self.make()
        with mock.patch.object(helpsteps.helplog, "record"), mock.patch.object(hs, "_query", return_value="python AttributeError Engine"):
            hs.search("stuck")
            hs.start("run-b")
            out = hs.search("stuck")
        self.assertEqual(len(calls), 2)
        self.assertTrue(out.text)


if __name__ == "__main__":
    unittest.main()


class ReviewFixes(unittest.TestCase):
    """Build 91 review: only paths and file names go; words like I/O, TCP/IP and Node.js are search words."""

    def test_error_words_with_a_slash_or_a_dot_stay(self):
        from trigami.helpsteps import _clean_query
        self.assertEqual(_clean_query("python OSError I/O error".split()), "python OSError I/O error".split())
        self.assertEqual(_clean_query("javascript Node.js TypeError fetch failed".split()), "javascript Node.js TypeError fetch failed".split())
        self.assertEqual(_clean_query("go net/http TLS handshake timeout".split()), "go net/http TLS handshake timeout".split())

    def test_paths_and_file_names_go(self):
        from trigami.helpsteps import _clean_query
        got = _clean_query(r"python FileNotFoundError C:\Users\x\db.sqlite ./data/rows.csv (run_sql.py) minisql/executor.py".split())
        self.assertEqual(got, ["python", "FileNotFoundError"])
