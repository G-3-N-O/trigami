"""Build 98: the end holds of the earlier runs must not change. These tests were written on the build 97 code (HEAD b363de12) before any
harness change of build 98 and record, for each run replayed through the real Agent loop, the `final_held` and `hold_skipped` rows, the step
count and whether the final text carries the end note. They must pass before and after the build 98 fixes (plan sync, probe scripts, advice
wait): a .scratch script is a probe for the stall and the hold-on-failing-check rules, never for the end holds and stale checks.

The runs: MiniJSON 2, LibraryDesk 1, LogSift 1, PocketLedger 2, 3, 4 and LinkShort 1. PocketLedger 4 (tests/fixtures_build98_runs.json, made from
its audit: the recorded write, edit and shell rows in order; outputs synthesized like build 97's) is new here; the others come from
tests/fixtures_build96_runs.json and tests/fixtures_build97_runs.json through the build 97 replay helpers.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import io
import unittest

from .gate_helpers import say
from .test_build74_finish_check import FcCase, FcModel
from .test_build96_end_holds import RowsMixin, TASK, turns
from . import test_build97_end_room as b97  # the module, not its classes: pytest must not collect them a second time here
from .test_build97_end_room import end_note, realistic

FX98 = json.loads(Path(__file__).with_name("fixtures_build98_runs.json").read_text(encoding="utf-8"))
PL4 = FX98["pocketledger4"]


class PocketLedger4Replay(RowsMixin, FcCase):
    """PocketLedger 4 (build 97, 1.21.12): one `final_held` `stale_check` on the gradle rerun, then `hold_skipped` "already held"."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch("trigami.finishcheck.FinishCheck.skip_reason", return_value="off in these tests"))

    def replay(self):
        script = turns(PL4["pre"], "pre") + [say("Done: first.")] + turns(PL4["post"], "post") + [say("Done: second.")]
        agent = self.build(FcModel(script, []), shell=lambda cmd: realistic(cmd), max_steps=3000, stall_steps=5000)
        self.agent = agent
        return agent.run(TASK)

    def test_the_fixture_has_the_shape_of_the_real_run(self):
        self.assertEqual((len(PL4["pre"]), len(PL4["post"])), (74, 6))
        self.assertEqual(PL4["held_command"], PL4["skip_command"])
        self.assertNotIn("quant", json.dumps(PL4).lower())

    def test_one_stale_check_hold_then_already_held(self):
        res = self.replay()
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        held, skip = self.held_rows(), self.skip_rows()
        # the audit row cuts the command at a fixed length; the real path had "quant" in it where the fixture has "you", so compare the start
        self.assertEqual([(h[0], h[1][:120]) for h in held], [("stale_check", PL4["held_command"][:120])])
        self.assertEqual([(h[0], h[1][:120]) for h in skip], [("already held", PL4["held_command"][:120])])
        self.assertEqual(held[0][1], skip[0][1], "the same command in the hold and the skip row")
        self.assertTrue(res.final.startswith("Done: second."), res.final[:200])
        self.assertEqual(res.steps, 74 + 1 + 6 + 1)
        self.assertIsNone(end_note(res.final), "REPORT.md was written after the last test run")


# ---- the rows of every earlier run, as the build 97 code gives them (command texts cut at 60 characters) -------------------------------------
EXPECTED = {
 "pocketledger3:test_a_model_that_reruns_the_script_writes_the_report_and_answers_is_accepted_with_no_note": [
  [
   [
    "stale_check",
    "powershell -NoProfile -ExecutionPolicy Bypass -File \"C:\\User"
   ]
  ],
  [
   [
    "already held",
    "powershell -NoProfile -ExecutionPolicy Bypass -File \"C:\\User"
   ]
  ],
  132
 ],
 "pocketledger3:test_the_end_hold_fires_at_the_cap_and_the_run_ends_three_steps_later_with_a_report_note": [
  [
   [
    "stale_check",
    "powershell -NoProfile -ExecutionPolicy Bypass -File \"C:\\User"
   ]
  ],
  [
   [
    "already held",
    "powershell -NoProfile -ExecutionPolicy Bypass -File \"C:\\User"
   ]
  ],
  132
 ],
 "pocketledger3:test_a_model_that_writes_the_report_and_answers_after_the_hold_is_accepted_with_no_note": [
  [
   [
    "stale_report",
    ".\\gradlew.bat assembleDebug testDebugUnitTest"
   ]
  ],
  [
   [
    "already held",
    ""
   ]
  ],
  117
 ],
 "pocketledger3:test_a_stale_report_is_held_at_the_cap_and_the_run_ends_three_steps_later_with_a_report_note": [
  [
   [
    "stale_report",
    ".\\gradlew.bat assembleDebug testDebugUnitTest"
   ]
  ],
  [
   [
    "already held",
    ""
   ]
  ],
  118
 ],
 "madeup:test_a_round_that_runs_to_the_cap_gets_exactly_three_more_steps_for_the_stale_check": [
  [
   [
    "stale_check",
    "python -m pytest -q"
   ]
  ],
  [
   [
    "already held",
    "python -m pytest -q"
   ]
  ],
  23
 ],
 "madeup:test_the_model_reruns_the_check_in_those_steps_and_answers": [
  [
   [
    "stale_check",
    "python -m pytest -q"
   ]
  ],
  [
   [
    "already held",
    "python -m pytest -q"
   ]
  ],
  22
 ],
 "linkshort1:test_linkshort1_never_answers_the_final_text_names_the_report_and_the_count_91": [
  [
   [
    "stale_check",
    "node --test dist/test/cli.test.js 2>&1 | Select-Object -Last"
   ]
  ],
  [
   [
    "already held",
    "node --test dist/test/cli.test.js 2>&1 | Select-Object -Last"
   ]
  ],
  116
 ],
 "linkshort1:test_linkshort1_the_cap_ending_is_held_once_on_the_stale_node_run": [
  [
   [
    "stale_check",
    "node --test dist/test/cli.test.js 2>&1 | Select-Object -Last"
   ],
   [
    "stale_build",
    ""
   ]
  ],
  [
   [
    "already held",
    "node --test dist/test/cli.test.js 2>&1 | Select-Object -Last"
   ]
  ],
  117
 ],
 "pocketledger2:test_pocketledger2_never_answers_the_final_text_names_the_report_and_no_count": [
  [
   [
    "stale_check",
    ".\\gradlew.bat testDebugUnitTest --console=plain 2>&1 | Selec"
   ]
  ],
  [
   [
    "already held",
    ".\\gradlew.bat testDebugUnitTest --console=plain 2>&1 | Selec"
   ]
  ],
  100
 ],
 "pocketledger2:test_pocketledger2_the_cap_ending_is_held_once_on_the_stale_gradle_run": [
  [
   [
    "stale_check",
    ".\\gradlew.bat testDebugUnitTest --console=plain 2>&1 | Selec"
   ]
  ],
  [
   [
    "already held",
    ".\\gradlew.bat testDebugUnitTest --console=plain 2>&1 | Selec"
   ]
  ],
  98
 ],
 "librarydesk1:test_librarydesk1_no_report": [
  [
   [
    "stale_check",
    "cmd /c \"python -m unittest tests.test_docs_and_contract -v >"
   ]
  ],
  [
   [
    "already held",
    "cmd /c \"python -m unittest tests.test_docs_and_contract -v >"
   ]
  ],
  47
 ],
 "logsift1:test_logsift1_no_report": [
  [
   [
    "stale_check",
    "go version; go build ./...; go vet ./...; go test ./..."
   ]
  ],
  [
   [
    "already held",
    "go version; go build ./...; go vet ./...; go test ./..."
   ]
  ],
  29
 ],
 "minijson2:test_minijson2_report_written_after_the_last_test_run": [
  [
   [
    "stale_check",
    "$env:PYTHONIOENCODING='utf-8'; python grade.py 2>&1 | Select"
   ]
  ],
  [
   [
    "already held",
    "$env:PYTHONIOENCODING='utf-8'; python grade.py 2>&1 | Select"
   ]
  ],
  157
 ]
}


class EarlierRunsKeepTheirEndRows(unittest.TestCase):
    """Runs the build 97 replay tests of PocketLedger 2 and 3, LinkShort 1, MiniJSON 2, LibraryDesk 1, LogSift 1 and the made-up cap case in this
    process and compares each run's `final_held` rows, `hold_skipped` rows and step count with the table above."""

    def test_the_rows_are_exactly_the_build_97_rows(self):
        seen: dict[str, list] = {}

        def capture(name, held, skipped, steps, final):
            seen[name] = [[[a, (b or "")[:60]] for a, b in held], [[a, (b or "")[:60]] for a, b in skipped], steps]
        suite = unittest.TestSuite()
        for cls in (b97.PocketLedger3Tests, b97.PocketLedger3ReportOnlyTests, b97.MadeUpCapTests, b97.CapReplays, b97.NoReportNoteReplays):
            suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(cls))
        buf = io.StringIO()
        with mock.patch.object(b97, "_dump97", capture):
            result = unittest.TextTestRunner(stream=buf, verbosity=0).run(suite)
        self.assertTrue(result.wasSuccessful(), buf.getvalue()[-2000:])
        self.assertEqual(seen, EXPECTED)
