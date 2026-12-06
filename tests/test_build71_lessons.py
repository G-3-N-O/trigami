"""Build 71 (item C): a lesson's "wrong" side is never Trigami's own stop message or an error text cut off mid-sentence."""
import pytest

from trigami import wisdom as W
from trigami.tools import Toolbox
from trigami.wisdom import Wisdom, WisdomRun

NOW = 1_800_000_000.0
QUANT_WRONG = "python failed with: error command stopped after minutes it printed nothing new for that long so the"


def stop_text(why: str) -> str:
    box = Toolbox.__new__(Toolbox)
    box.cycle_seconds = 75.0
    return Toolbox._stopped_text(box, why, 120.0, 130.0, "", None)


def timeout_text() -> str:
    box = Toolbox.__new__(Toolbox)
    box.shell_timeout, box.long_shell_timeout = 120, 1800
    return Toolbox._timeout_text(box, 120.0, "", 300.0)


def make_run(tmp_path, mode="all", failure="ERROR: nope", command="python -c print(1)"):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    w.set_setting("auto_approve", mode)
    run = WisdomRun(w, "proj-key", set(), origin="ui")
    run.run_id = "b71run000001"
    run.note_call("shell", {"command": command}, False, failure)
    return w, run


def fix(run, command="python -u -c print(1)"):
    run.note_call("shell", {"command": command}, True, "exit code 0")


class TestSaveTool:
    def test_the_exact_quant_text_is_refused(self, tmp_path):
        w, run = make_run(tmp_path, failure=stop_text("quiet"))
        fix(run)
        got = run.save(QUANT_WRONG, "use python -u -c")
        assert got.startswith("error: not saved:") and "own words" in got
        assert w._bank_view() == []

    @pytest.mark.parametrize("why", ["quiet", "cycle", "repeat"])
    def test_stop_messages_are_refused(self, tmp_path, why):
        w, run = make_run(tmp_path)
        fix(run)
        head = stop_text(why).splitlines()[0]
        assert run.save(head, "run it in smaller steps").startswith("error: not saved:")
        assert run.save(f"python failed with: {W.signature_of(head) or head}", "use python -u").startswith("error: not saved:")

    def test_time_limit_and_other_harness_wording_is_refused(self, tmp_path):
        w, run = make_run(tmp_path)
        fix(run)
        for text in (timeout_text().splitlines()[0], "Harness note: the plan changed", "not run: the harness stopped the run before this call",
                     "Blocked by the sandbox: the command has no network", "Stopped after 2 minutes: it was still running at its time limit."):
            assert run.save(text, "run it in the background").startswith("error: not saved:"), text
        assert w._bank_view() == []

    def test_a_cut_off_text_is_refused(self, tmp_path):
        w, run = make_run(tmp_path)
        fix(run)
        for text in ("pip failed with: error could not install packages so the", "the build failed because of the missing file and",
                     "the tool printed an error that was too long to..."):
            assert run.save(text, "install the package first").startswith("error: not saved:"), text

    def test_good_lessons_still_save(self, tmp_path):
        w, run = make_run(tmp_path)
        fix(run)
        assert run.save("pip install failed because the package name is python-docx, not docx", "pip install python-docx").startswith("Saved")

    def test_a_second_good_lesson(self, tmp_path):
        w, run = make_run(tmp_path)
        fix(run)
        got = run.save("PowerShell does not accept cmd flags like dir /b", "use Get-ChildItem -Name")
        assert got.startswith("Saved"), got

    def test_the_output_was_buffered_description_saves(self, tmp_path):
        w, run = make_run(tmp_path)
        fix(run)
        assert run.save("the output was buffered, so nothing new appeared for minutes", "python -u turns buffering off").startswith("Saved")


class TestSaveFromHelp:
    SIGERR = "ModuleNotFoundError: No module named 'docx'"

    def helped(self, tmp_path, failure, command="python -u -c print(1)"):
        w, run = make_run(tmp_path, failure=failure, command="pip install docx" if command.startswith("pip") else "python -c print(1)")
        run.note_help("web")
        fix(run, command)
        return w, run

    def lessons(self, w):
        return [x for x in w._bank_view() if (x.get("trigger") or {}).get("help")]

    def test_a_real_error_signature_still_saves(self, tmp_path):
        w, run = self.helped(tmp_path, self.SIGERR, "pip install python-docx")
        assert run.save_from_help() in ("saved", "waiting")
        got = self.lessons(w)
        assert got and "modulenotfounderror no module named" in got[0]["wrong"]

    @pytest.mark.parametrize("why", ["quiet", "cycle", "repeat"])
    def test_a_stop_message_never_becomes_a_lesson(self, tmp_path, why):
        w, run = self.helped(tmp_path, stop_text(why))
        assert run.save_from_help() == ""
        assert self.lessons(w) == []

    def test_the_quant_failure_is_not_saved(self, tmp_path):
        w, run = self.helped(tmp_path, stop_text("quiet"))
        assert run.save_from_help() == "" and self.lessons(w) == []

    def test_a_stop_head_with_a_real_error_later_uses_the_real_error(self, tmp_path):
        text = stop_text("quiet") + "\nLast output before it was ended:\nModuleNotFoundError: No module named 'docx'"
        w, run = self.helped(tmp_path, text, "pip install python-docx")
        assert run.save_from_help() in ("saved", "waiting")
        assert "modulenotfounderror no module named" in self.lessons(w)[0]["wrong"]

    def test_a_long_real_error_cut_at_the_cap_still_saves(self, tmp_path):
        failure = "error: the remote host replied with a refusal to talk to the client at all so the program quit"
        w, run = self.helped(tmp_path, failure, "pip install python-docx")
        assert run.save_from_help() in ("saved", "waiting")


class TestReviewFixes:
    @pytest.mark.parametrize("wrong", ["unexpected token 'in'", "SyntaxError near 'for'", "expected 'then'", "use of reserved word 'is'"])
    def test_text_ending_in_punctuation_is_not_cut_off(self, tmp_path, wrong):  # M3
        assert not W.cut_off(wrong)
        # (the save tool's own secret check refuses the word "token" for unrelated reasons, so the gate is asked directly)
        assert W.lesson_refusal(wrong, "quote the word or rename it") == ""
        assert W.lesson_refusal("unexpected token (", "close the bracket") == ""
        assert W.lesson_refusal("pip failed with: error could not install packages so the", "x") != ""  # a real cut-off still counts

    @pytest.mark.parametrize("wrong, works", [
        ("pytest was blocked by the sandbox because it writes to the home folder", "set the cache folder inside the project"),
        ("command timed out after 30 seconds waiting on a lock file", "close the other editor first"),
        ("Tests not run: missing dependency pytest-xdist", "pip install pytest-xdist"),
    ])
    def test_real_lessons_that_mention_a_block_or_a_timeout_save(self, tmp_path, wrong, works):  # L4
        w, run = make_run(tmp_path)
        fix(run)
        assert not run.save(wrong, works).startswith("error: not saved:"), wrong

    def test_the_two_lists(self):
        assert not W.harness_wording("pytest was blocked by the sandbox because it writes to the home folder")
        assert W.harness_wording("pytest was blocked by the sandbox because it writes to the home folder", True)
        assert W.harness_wording(QUANT_WRONG) and W.harness_wording(QUANT_WRONG, True)
        assert W.harness_wording("python failed with: not run: nothing") is False  # "not run:" only at the start of a text or line
        assert W.harness_wording("Not run yet. a note") and W.harness_wording("x\nnot run: why")
        assert W.harness_wording(timeout_text().splitlines()[0])
        assert W.signature_of("command timed out after 30 seconds waiting on a lock file\nlock file busy error") == "lock file busy error"

    def test_the_real_heads_are_refused_in_raw_and_flat_form(self):
        for why in ("quiet", "cycle", "repeat"):
            head = stop_text(why).splitlines()[0]
            assert W.harness_wording(head) and W.harness_wording(W._flat(head))
        t = timeout_text().splitlines()[0]
        assert W.harness_wording(t) and W.harness_wording(W._flat(t))


class TestSignatureOf:
    def test_a_stop_head_is_skipped_for_the_real_error(self):
        text = stop_text("quiet") + "\nLast output before it was ended:\nRuntimeError: database is locked"
        assert W.signature_of(text) == "runtimeerror database is locked"

    def test_only_a_stop_head_gives_no_signature(self):
        for why in ("quiet", "cycle", "repeat"):
            assert W.signature_of(stop_text(why).splitlines()[0]) == ""
        assert W.signature_of(timeout_text().splitlines()[0]) == ""

    def test_a_plain_error_is_unchanged(self):
        assert W.signature_of("Traceback...\nValueError: bad value 12") == "valueerror bad value"
