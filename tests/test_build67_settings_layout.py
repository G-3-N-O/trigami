"""Build 67 (1.12.2), U1: the seven Settings tabs (UI review proposals 1 and 3).

Static checks on the page code: every settings key and API the eleven old tabs used (list derived from app.js, notifyui.js,
wisdom.js, skillsui.js, adminhelper.js and usage.js at 5f59bfb plus the build 67 additions of d641f55) still has a control in the
new layout, the old tab ids are aliases, and Ctrl K finds each setting by its own name and by the old tab names.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).parent.parent / "trigami" / "ui" / "static"


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


ALL_JS = "\n".join(read(n) for n in ("app.js", "notifyui.js", "wisdom.js", "skillsui.js", "adminhelper.js", "usage.js"))
APP = read("app.js")

NEW_TABS = [("general", "General"), ("safety", "Safety"), ("phone", "Phone and alerts"), ("connections", "Connections"),
            ("memory", "Wisdom and memory"), ("advanced", "Advanced"), ("about", "About")]

# old tab id -> the tab it lands on now
ALIASES = {"browser": "connections", "extensions": "connections", "notifications": "phone", "license": "about"}

# (old tab, setting key) for every data-setting anchor the old tabs had
OLD_KEYS = [
    ("general", "general.theme"), ("general", "general.text_size"), ("general", "general.startup"),
    ("general", "general.autostart"),  # build 121: general.reasoning is gone, the picker by the message box is the only place
    ("safety", "safety.profile"), ("safety", "safety.ask_on_folder_change"), ("safety", "safety.auto_allow"), ("safety", "safety.bot_bypass"),
    ("safety", "safety.braveheart"), ("safety", "safety.browse"), ("safety", "safety.browse_engine"), ("safety", "safety.browse_level"),
    ("safety", "safety.job_checkin_minutes"), ("safety", "safety.job_checkins"), ("safety", "safety.local_network"),
    ("safety", "safety.private_mode"), ("safety", "safety.remote_allow_auto"), ("safety", "safety.risky"), ("safety", "safety.sandbox"),
    ("safety", "safety.sandbox_card"), ("safety", "safety.sandbox_network_status"), ("safety", "safety.web_card"), ("safety", "safety.home_trust"),
    ("safety", "safety.tool_folders"),
    ("connections", "connections.servers"), ("connections", "connections.worker"), ("connections", "connections.worker.approval"),
    ("connections", "connections.worker.browse"), ("connections", "connections.worker.browse_extension"),
    ("connections", "connections.worker.browse_extension_sites"), ("connections", "connections.worker.cloud"),
    ("connections", "connections.worker.enabled"), ("connections", "connections.worker.wait"),
    ("extensions", "extensions.confinement"), ("extensions", "extensions.list"),
    ("browser", "browser.enabled"), ("browser", "browser.extension"),
    ("phone", "phone.console"), ("phone", "phone.console.notify"), ("phone", "phone.telegram"), ("phone", "phone.telegram.enabled"),
    ("notifications", "notifications.approval_waiting"), ("notifications", "notifications.email"), ("notifications", "notifications.ntfy"),
    ("notifications", "notifications.webpush"), ("notifications", "notifications.inapp"),
    ("license", "license.status"),
    ("advanced", "advanced.full_logs"), ("advanced", "advanced.install_scope"), ("advanced", "advanced.job_planner"),
    ("advanced", "advanced.probe_recall"), ("advanced", "advanced.max_steps"), ("advanced", "advanced.compact_at"),
    ("advanced", "advanced.confirm_timeout_s"),
    ("memory", "memory.notes"), ("memory", "memory.pictures"), ("memory", "memory.lessons"), ("memory", "memory.lessons.remote_approve"),
]

# (old tab, API path fragment) for every call the old tabs made
OLD_APIS = [
    ("general", "/api/autostart"), ("general", "/api/safety/home_trust"),
    ("safety", "/api/braveheart"), ("safety", "/api/policy"), ("safety", "/api/sandbox/network"),
    ("connections", "/api/mcp"), ("connections", "/api/mcp/allow"), ("connections", "/api/worker"), ("extensions", "/api/extensions"),
    ("extensions", "/api/extensions/theme"),
    ("phone", "/api/phone"), ("phone", "/api/phone/console"), ("phone", "/api/phone/console/pair"), ("phone", "/api/phone/pair"),
    ("phone", "/api/phone/pair/confirm"), ("phone", "/api/phone/test"), ("phone", "/api/phone/token"),
    ("browser", "/api/browsers"), ("browser", "/api/browsers/pair"), ("browser", "/api/browsers/save-extension"),
    ("browser", "/api/browsers/status"), ("browser", "/api/browsers/stop"),
    ("notifications", "/api/notify/devices"), ("notifications", "/api/notify/settings"), ("notifications", "/api/notify/test/"),
    ("notifications", "/api/notify/vapid"),
    ("license", "/api/license"), ("license", "/api/license/activate"), ("license", "/api/license/check"), ("license", "/api/license/deactivate"),
    ("license", "/api/license/trial"),
    ("advanced", "/api/advanced"), ("advanced", "/api/full-log"), ("advanced", "/api/adminhelper"), ("advanced", "/api/usage/prices"),
    ("about", "/api/about"),
    ("memory", "/api/memory"), ("memory", "/api/memory/camera/add"), ("memory", "/api/memory/camera/remove"), ("memory", "/api/memory/fact"),
    ("memory", "/api/memory/forget-chats"), ("memory", "/api/memory/forget-everything"), ("memory", "/api/memory/pictures"),
    ("memory", "/api/memory/pictures/forget-name"), ("memory", "/api/memory/picture/"),
    ("memory", "/api/wisdom"), ("memory", "/api/wisdom/settings"), ("memory", "/api/wisdom/remote-approve"), ("memory", "/api/wisdom/enable"),
    ("memory", "/api/skills/settings"), ("memory", "/api/skills?archived=0"),
]

# every labeled control of the build 67 layout the user can read (label text must be in the page code)
LABELS = ["Theme", "Text size", "Reasoning level", "Always show live work", "Launch when I sign in",
          "Open on your phone", "Alert me on this device when an approval is waiting", "In Trigami", "Web push (phone or browser)",
          "ntfy (a free notification app)", "Send email", "Lessons or skills wait for my OK", "Telegram", "Send approval questions to my phone",
          "Use my own browser", "Allow Trigami to use my browsers", "Tool servers", "Allow other AI tools to use Trigami",
          "Use Wisdom", "Let Trigami approve its own lessons", "Lessons to keep", "Allow approving lessons from other devices",
          "Draft skills", "Edit all notes as plain text", "Trusted cameras", "Add a note",
          "Runs", "Installing tools and logs", "Usage prices and tuning details", "Most steps per run", "Keep full logs",
          "Open help", "License"]


def render_settings_body() -> str:
    i = APP.index("function renderSettings(opts)")
    j = APP.index("function flashSetting(anchor, late)")
    return APP[i:j]


def test_seven_tabs_with_fixed_ids_and_full_names():
    i = APP.index("var TABS = [")
    block = APP[i:APP.index("];", i)]
    got = re.findall(r'\{ id: "(\w+)", title: "([^"]+)" \}', block)
    assert got == NEW_TABS
    assert "short:" not in block


@pytest.mark.parametrize("old,new", sorted(ALIASES.items()))
def test_old_tab_ids_are_aliases(old, new):
    m = re.search(r"var TAB_ALIAS = \{([^}]*)\}", APP)
    assert m, "TAB_ALIAS missing"
    pairs = dict(re.findall(r'(\w+): "(\w+)"', m.group(1)))
    assert pairs.get(old) == new
    assert "if (TAB_ALIAS[section]) section = TAB_ALIAS[section];" in APP   # openSettings resolves it before it picks the tab


def test_every_tab_has_a_branch_and_the_old_ones_do_not():
    body = render_settings_body()
    for tid, _title in NEW_TABS[:2]:
        assert 'tab === "%s"' % tid in body
    for tid in ("phone", "connections", "memory", "advanced"):
        assert 'tab === "%s"' % tid in body
    for old in ALIASES:
        assert 'tab === "%s"' % old not in body


def test_tab_contents_are_the_merged_pages():
    body = render_settings_body()
    phone = body[body.index('tab === "phone"'):body.index('tab === "connections"')]
    assert "secPhoneConsole(body)" in phone and "TrigamiNotifyUI.settings(nbox)" in phone
    assert "secPhone(body)" not in phone   # Telegram is ONE panel, drawn inside the alerts through the telegram helper
    nui = read("notifyui.js")
    assert "C.telegram(tgHost)" in nui and "telegram: secPhone" in APP
    assert "Open Phone settings" not in nui   # the second Telegram panel is gone
    conn = body[body.index('tab === "connections"'):body.index('tab === "memory"')]
    for fn in ("secBrowser(body)", "secConnections(body)", "secWorker(body)", "secExtensions(body)"):
        assert fn in conn
    mem = APP[APP.index("function secMemory(outer)"):APP.index("/* ================= settings (a screen with tabs)")]
    assert mem.index("settingsSection(") < mem.index("memoryNotes(m, draw)") < mem.index("memoryPictures(draw)")   # Wisdom, then notes, then pictures
    assert 'text: "Edit all notes as plain text"' in mem and "Saved memories" not in mem
    assert "Trusted cameras" in APP[APP.index("function memoryPictures"):APP.index("function secMemory")]
    assert 'h("details"' in APP[APP.index("var cbox = "):APP.index("var cbox = ") + 80]   # closed row inside Pictures
    about = body[body.index("} else {\n      var abox"):]
    assert "secAbout(abox)" in about and "secLicense(body)" in about
    adv = APP[APP.index("function secAdvanced(box)"):APP.index("function secLicense")]
    for fold in ("Runs", "Installing tools and logs", "Usage prices and tuning details"):
        assert 'moreFold("%s", false)' % fold in adv


def test_the_two_plain_text_notes_boxes_keep_their_anchors():
    assert '"data-setting": "memory." + v.scope' in APP   # memory.project and memory.global, now under "Edit all notes as plain text"


def test_wisdom_group_in_settings_has_every_setting():
    w = read("wisdom.js")
    sec = w[w.index("function settingsSection(ctx)"):w.index('var wantTab = ""')]
    # after the merge the settings rows are drawn by the shared lessonSettings() (one code for this group and the Wisdom page)
    shared = w[w.index("function lessonSettings("):w.index("function settingsSection(ctx)")]
    for s in ("Use Wisdom", "Lessons to keep", "/api/wisdom/enable", "size_cap", "autoField", "remoteRow"):
        assert s in shared
    for s in ("lessonSettings(ctx", "ls.node", "draftSetting"):
        assert s in sec
    order = ["sec.appendChild(ls.node)", "dsHost.appendChild(window.TrigamiSkills.draftSetting"]
    assert [sec.index(o) for o in order] == sorted(sec.index(o) for o in order)


@pytest.mark.parametrize("tab,key", OLD_KEYS)
def test_every_old_setting_key_still_has_a_control(tab, key):
    assert ('"%s"' % key) in ALL_JS, "%s (was on the %s tab) has no control now" % (key, tab)


@pytest.mark.parametrize("tab,path", OLD_APIS)
def test_every_old_api_is_still_called(tab, path):
    assert ('"%s' % path) in ALL_JS, "%s (used by the %s tab) is no longer called" % (path, tab)


@pytest.mark.parametrize("label", LABELS)
def test_every_labeled_control_is_in_the_page(label):
    assert label in ALL_JS


def test_no_alert_toggle_was_dropped():
    # "Alert me on this device..." is the browser's own notification when the tab is in the background; "In Trigami" is the pop-up
    # message inside the page. They are different settings, so both stay.
    assert "phone.console.notify" in APP and "notifications.inapp" in read("notifyui.js")


def test_old_aliases_keep_the_setting_highlight():
    # openSettings(section, anchor) maps the section first and still passes the anchor to flashSetting
    i = APP.index("function openSettings(section, anchor)")
    block = APP[i:APP.index("\n  }", i)]
    # The overview has no section to translate. Explicit section links must still resolve aliases first.
    assert 'section === "overview"' in block
    assert block.index("TAB_ALIAS") < block.index('showScreen("settings", { tab: known') < block.rindex("anchor: anchor")


def test_trusted_address_note_is_not_an_error():
    nui = read("notifyui.js")
    assert "No trusted address needed" in nui and 'calm ? "hint nt-note" : "warnbox"' in nui
    assert 'input[type="email"]' in read("app.css")


def palette_block() -> str:
    i = APP.index("function paletteItems()")
    return APP[i:APP.index("function paletteMatch")].lower()


@pytest.mark.parametrize("word", ["lesson", "lessons", "approve", "approval", "wisdom", "skills", "trust", "home network", "launch", "sign in",
                                  "startup", "phone", "pair my phone", "alerts", "notifications", "add-ons", "extensions", "browser", "license"])
def test_ctrl_k_has_the_search_word(word):
    assert word in palette_block()


@pytest.mark.parametrize("label", ["Pair my phone", "Always show live work", "Use Wisdom", "Lessons to keep", "Memory notes",
                                   "Edit all notes as plain text", "Pictures and trusted cameras", "Telegram", "Launch when I sign in",
                                   "Let Trigami approve its own lessons", "Allow approving lessons from other devices",
                                   "Trust devices on my home network", "Alerts", "Notifications", "Add-ons", "Browser", "License"])
def test_ctrl_k_entry_exists_by_its_own_name(label):
    assert ('"%s"' % label) in APP[APP.index("function paletteItems()"):APP.index("function paletteMatch")]


def test_pair_finds_the_phone_first():
    block = APP[APP.index("function paletteItems()"):APP.index("function paletteMatch")]
    assert 'add("Settings", "Pair my phone"' in block
    # paletteMatch ranks a label that starts with the query first, so "Pair my phone" beats "Use a model on another computer"
    assert "label.indexOf(q) === 0 ? 0" in APP


def test_palette_hints_use_the_new_tab_names():
    block = APP[APP.index("function paletteItems()"):APP.index("function paletteMatch")]
    assert "tabTitle(x[1])" in block
