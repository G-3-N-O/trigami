"""Build 69, package A9: the scope-A screens wired in app.js, app.css and index.html (source checks; the behavior is in tests/js/build69_a9.test.js)."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "trigami" / "ui" / "static"
APP = (STATIC / "app.js").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")


def test_new_project_buttons_sit_beside_new_chat():
    assert 'id="btn-newproject"' in HTML and 'id="btn-newproject-phone"' in HTML
    assert '"/api/projects/new"' in APP and '"/api/projects/nudge"' in APP and '"/api/projects/check-path"' in APP
    assert "use_existing" in APP and "Start a new project" in APP and "Keep it here" in APP
    assert "Paste a folder path" in APP and '"Opening..."' in APP


def test_cancel_uses_status_and_force_routes():
    assert '"/api/cancel/status"' in APP and '"/api/cancel/force"' in APP
    assert "Force stop" in APP


def test_model_confirm_and_fallback_group():
    assert "confirm: true" in APP and "needs_confirm" in APP
    assert "Make it the main model" in APP and 'data-group": "fallback"' in APP
    assert "testableModel(st.models)" in APP
    assert "(st.models || [])[0]" not in APP


def test_run_card_gets_wisdom_line_and_offers_get_send():
    assert "wisdomCardLine(n, c)" in APP
    assert "{ api: api, h: h, toast: toast, send: send }" in APP


def test_braveheart_notice_has_a_close_button_and_stays_red_label():
    assert "notice-x" in APP and "Close this notice" in APP
    assert ".notice .bh-short { display: block; }" in CSS
    assert 'text: "BRAVEHEART: allow all"' in APP


def test_wording_fixes():
    assert "including adding tools that run programs. A few things still need this computer's own screen" in APP  # build 73 wording
    assert "change the Wisdom settings" not in APP
    assert "Paused while Braveheart is on. Turn Braveheart off to change this." in APP
    assert APP.count('"Braveheart (no rules at all) "') == 0


def test_phone_toast_is_off_the_top_and_text_wraps():
    # build 69 (C1): on a phone the toast sits above the bottom tabs, so it never covers the header row (or the Chats button)
    assert re.search(r"\.toast \{ top: auto; bottom: calc\(72px \+ env\(safe-area-inset-bottom\)\); \}", CSS)
    assert ".toast { top: 6px" not in CSS
    # the clean layout's phone rule must not move it back over the header row: any top it sets has to stay below the row (56px or more)
    for m in re.finditer(r'body\[data-layout="clean"\] \.toast \{ top: (\d+)px', CSS):
        assert int(m.group(1)) >= 56
    assert ".plan-compact li { white-space: normal" in CSS and "overflow-wrap: anywhere" in CSS


def test_a9b_pin_and_run_confirm_costly_models():
    assert "withCostlyConfirm(function (conf)" in APP
    assert "{ scope: scope, model: model, confirm: true }" in APP
    assert "Object.assign({}, body, { confirm: true })" in APP


def test_a9b_presets_help_and_wisdom():
    assert "x.kind === \"api\"" in APP and "data-preset-notice" in APP
    assert "\"/api/help/settings\"" in APP
    assert "Search the web by myself when stuck" in APP
    assert "Second look by the fallback model before I say done" in APP
    assert "no fallback model is set up" in APP
    assert "What Wisdom did in this run" in APP and "/api/wisdom?run=" in APP
    assert ".rc-wisdom-run" in CSS
