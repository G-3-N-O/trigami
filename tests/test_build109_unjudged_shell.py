"""Build 109: a shell call that never reaches the clean-run check keeps the run's lessons on this computer."""
from types import SimpleNamespace

from trigami.agent import Agent


def _fake(unjudged):
    wr = SimpleNamespace(tools_used=set(), evidence_incomplete=False)
    me = SimpleNamespace(wisdom_run=wr)
    Agent._note_shell_attempt(me, unjudged=unjudged)
    return wr


def test_a_malformed_shell_call_marks_the_export_evidence_incomplete():
    wr = _fake(True)
    assert "shell" in wr.tools_used and wr.evidence_incomplete is True


def test_a_judged_shell_call_only_records_the_tool():
    wr = _fake(False)
    assert "shell" in wr.tools_used and wr.evidence_incomplete is False


def test_no_wisdom_run_is_fine():
    Agent._note_shell_attempt(SimpleNamespace(wisdom_run=None), unjudged=True)
