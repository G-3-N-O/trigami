"""Build 105: junk lessons from the post-task review (source "review") are never saved.

The six rows are real junk that got through and was auto-verified on one PC: the model wrapped its answer in the agent's
{"final": ...} JSON (its literal backslash-n escapes turned into stray tags) or echoed the prompt's own example line.
Uses the helpers of test_build64_learn.py; no test calls a model."""
import json

import pytest

from trigami import wisdom as W
from trigami import wisdom_learn as L
from trigami.wisdom import Wisdom

from .test_build64_learn import NOW, Fake, _empty_queue, failed_run, learned, run_of  # noqa: F401

# (problem, fix, tags) exactly as stored
JUNK = [
    ('{"final": "edit_file failed because the old text did not match the current file',
     "read the file again and copy the exact current text before editing", "edit_file exact-match nassumed file contents when patching tests"),
    ('{"final": "A Python docstring contains a Windows path and triggers an invalid escape warning',
     "use a raw string or forward slashes in the docstring", "python docstring windows-path na test run looks successful"),
    ("problem", "fix", "word"),
    ('{"final": "Using Unix shell syntax in PowerShell causes parse errors',
     "use PowerShell-native commands and separators", "powershell shell syntax nassuming project python module exists"),
    ('{"final": "heading level outside allowed range', "use only levels 1 to 4", "document headings"),
    ('{"final": "using a command-line chain that the shell does not support',
     "use the shell's native syntax or run commands separately", "shell powershell nediting an existing file before reading"),
]

GOOD = ("running the test module by name before the test file was importable",
        "run test discovery or the test file directly after fixing imports", "pytest discovery import")


@pytest.fixture
def w(tmp_path):
    return Wisdom(tmp_path, clock=lambda: NOW)


@pytest.mark.parametrize("problem,fix,tags", JUNK)
def test_the_real_junk_rows_are_not_saved(w, problem, fix, tags):
    r = failed_run(w)
    msg = r.save_review(problem, fix, tags)
    assert msg.startswith("error: not saved")
    assert not learned(w)


@pytest.mark.parametrize("problem,fix,tags", [
    ("", "use the shell's native syntax first", "shell"),
    ("the shell rejected the chained command line", "", "shell"),
    ("problem", "use the shell's native syntax first", "shell"),
    ("the shell rejected the chained command line", "fix", "shell"),
    ("Fix.", "use the shell's native syntax first", ""),
    ("too short", "use the shell's native syntax first", ""),  # problem under 20 characters
    ("the shell rejected the chained command line", "retry it", ""),  # fix under 12 characters
    ('the model said {"tool": "shell", "args": {}} and nothing ran', "use the shell's native syntax first", ""),
    ("the shell rejected the chained command line", 'call <tool_call> with the exact command text', ""),
    ("[1, 2] was printed instead of the explanation", "use the shell's native syntax first", ""),
    ('the answer came back as "final": text only', "use the shell's native syntax first", ""),
    ("the shell rejected the chained command line", "use the shell's native syntax first", "shell " + chr(92) + "nassuming"),
    ("the shell rejected" + chr(92) + "nthe chained command line", "use the shell's native syntax first", ""),
    ("the shell rejected the chained command line", "use native syntax" + chr(92) + "tfirst", ""),
])
def test_other_junk_shapes_are_refused(w, problem, fix, tags):
    r = failed_run(w)
    assert r.save_review(problem, fix, tags).startswith("error: not saved")
    assert not learned(w)


def test_review_junk_helper_reasons():
    assert W.review_junk("problem", "fix") and W.review_junk("", "x")
    assert W.review_junk(*GOOD[:2], GOOD[2]) == ""
    assert W.review_junk(GOOD[0], GOOD[1], ["a", "b"]) == ""


def test_a_clean_review_lesson_still_saves(w):
    r = failed_run(w)
    msg = r.save_review(*GOOD)
    assert not msg.startswith("error")
    x = [x for x in learned(w) if x["source"] == "review"][0]
    assert x["status"] == "pending" and x["problem"].startswith("running the test module")


def test_the_model_saving_its_own_lesson_is_unchanged(w):
    """Only source "review" gets the junk filter: save_lesson keeps its own rules (a short fix is fine there)."""
    r = run_of(w)
    from .test_build64_learn import fix_by_retry
    fix_by_retry(r)
    assert not r.save("the copy stopped on a locked file", "use a wait").startswith("error")


# ---- parse_review ------------------------------------------------------------------------------------------------------------
def test_parse_review_unwraps_a_final_answer_with_literal_escapes():
    inner = "the copy stopped on a locked file -> retry the copy after a short wait | tags: robocopy locked" + chr(92) + "n" + \
            "the shell rejected a chained command line -> run one command per call | tags: powershell chain"
    wrapped = json.dumps({"final": inner.replace(chr(92) + "n", "\n")})  # real JSON: the newline becomes a backslash-n escape
    assert chr(92) + "n" in wrapped
    out = L.parse_review(wrapped)
    assert out == [("the copy stopped on a locked file", "retry the copy after a short wait", "robocopy locked"),
                   ("the shell rejected a chained command line", "run one command per call", "powershell chain")]


def test_parse_review_unwraps_a_cut_off_wrapper():
    cut = '{"final": "the copy stopped on a locked file -> retry the copy after a short wait | tags: robocopy locked' + chr(92) + \
          'nthe shell rejected a chained command line -> run one command per call | tags: powershell chain'
    out = L.parse_review(cut)
    assert [o[0] for o in out] == ["the copy stopped on a locked file", "the shell rejected a chained command line"]
    assert out[1][2] == "powershell chain"  # no "nthe", no stray tag


def test_parse_review_without_a_wrapper_turns_literal_breaks_into_lines():
    text = "a locked file stopped the copy -> retry after a short wait | tags: copy" + chr(92) + "nthe chain failed -> use one command per call"
    assert len(L.parse_review(text)) == 2


def test_parse_review_skips_the_prompt_example_and_keeps_the_rest():
    text = L.REVIEW_EXAMPLE + "\nthe copy stopped on a locked file -> retry the copy after a short wait | tags: robocopy"
    assert L.parse_review(text) == [("the copy stopped on a locked file", "retry the copy after a short wait", "robocopy")]
    assert L.parse_review(L.REVIEW_EXAMPLE) == []
    assert L.parse_review('{"final": "NONE"}') == []
    assert L.parse_review('{"final": 5}') == []  # a wrapper that is not a string is left alone and does not parse


def test_parse_review_plain_answers_are_unchanged():
    assert L.parse_review("NONE") == []
    assert L.parse_review("a -> b | tags: c") == [("a", "b", "c")]


# ---- through run_review / idle_work ------------------------------------------------------------------------------------------------
def test_a_wrapped_answer_with_junk_saves_nothing(w):
    r = failed_run(w)
    answer = '{"final": "edit_file failed because the old text did not match the current file -> read the file again and copy the ' \
             'exact current text before editing | tags: edit_file exact-match' + chr(92) + 'nassumed file contents when patching tests"}'
    ask = Fake(answer)
    assert L.queue_review(r, task="patch the tests", status="done")
    out = L.idle_work(w.home, is_idle=lambda: True, ask=ask)
    assert out["reviews"] == 1
    for x in learned(w):  # whatever was saved is clean: real tags, no stray words from an escape
        assert "{" not in x["problem"] and "nassumed" not in x["tags"]


def test_the_echoed_example_saves_nothing(w):
    r = failed_run(w)
    ask = Fake(L.REVIEW_EXAMPLE)
    assert L.queue_review(r, task="patch the tests", status="done")
    out = L.idle_work(w.home, is_idle=lambda: True, ask=ask)
    assert out["saved"] == 0 and not learned(w)


def test_a_wrapped_answer_with_a_good_lesson_is_saved_with_correct_tags(w):
    """One lesson: a second one in the same run reads "already saved" (the retry shortcut of is_repeat), which is older behavior.
    The two-line unwrap is covered by the parse_review tests above."""
    r = failed_run(w)
    inner = "the copy stopped on a locked file -> retry the copy after a short wait | tags: robocopy locked"
    ask = Fake(json.dumps({"final": inner}))
    assert L.queue_review(r, task="copy the files", status="done")
    out = L.idle_work(w.home, is_idle=lambda: True, ask=ask)
    assert out["reviews"] == 1
    rows = sorted([x for x in learned(w) if x["source"] == "review"], key=lambda x: x["problem"])
    assert [x["problem"] for x in rows] == ["the copy stopped on a locked file"]
    assert "robocopy" in rows[0]["tags"] and "locked" in rows[0]["tags"]
    for x in rows:
        assert chr(92) not in x["problem"] + x["fix"] + x["tags"] and "{" not in x["problem"]
        assert not any(t.startswith("n") and t[1:] in ("the", "assumed") for t in x["tags"].split())
