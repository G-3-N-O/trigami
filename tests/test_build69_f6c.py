"""Build 69 F6 item 3: trailing punctuation does not split words; program extensions do not drop a program from a command shape."""

from __future__ import annotations

from trigami import wisdom


def test_norm_strips_trailing_dots_colons_and_slashes():
    assert wisdom._norm("Run pip. Then dir/ or error: failed.") == "run pip then dir or error failed"
    assert wisdom._norm("version 1.2.3 of a.b") == "version 1.2.3 of a.b"  # inside a word they stay


def test_command_shape_keeps_dotted_program_names():
    assert wisdom.command_shape("pip.exe install requests") == "pip install requests"
    assert wisdom.command_shape("build.cmd --clean all") == "build --clean all"
    assert wisdom.command_shape("tool.ps1 run fast") == "tool run fast"
    assert wisdom.command_shape("pip install requests") == "pip install requests"
