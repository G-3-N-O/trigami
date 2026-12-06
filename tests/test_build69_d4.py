"""Build 69 D4: fixes from the desktop-control security review."""
from __future__ import annotations


def test_phone_message_for_desktop_card_has_no_details():
    from trigami.ui.phone import build_message
    text, reviewable = build_message({"rule": "desktop.act", "tool": "ext-trigami-desktop__desktop", "timeout_s": 120,
                                      "args_text": "Window title: SECRET"}, "proj")
    assert "SECRET" not in text and "computer-control question is waiting at your PC" in text
    assert reviewable is False
