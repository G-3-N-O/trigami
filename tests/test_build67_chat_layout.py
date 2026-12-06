"""Build 67 (1.12.2), worker U5: chat layout (UI review proposals 12, 13, 14) and the plan-from-another-chat bug.
Source-level checks like the other UI tests; the page itself is checked by docs/screenshots/ui-1.12.2/pagecheck_u5.py (headless Edge)."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


APP, CSS, HTML = read("app.js"), read("app.css"), read("index.html")
STATE = (ROOT / "trigami" / "ui" / "state.py").read_text(encoding="utf-8")
RUNNER = (ROOT / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")


def fn(name: str) -> str:
    """The text of one function in app.js, from its header to the next two-space-indented `function`."""
    i = APP.index("function " + name + "(")
    m = re.search(r"\n  function \w+\(", APP[i + 10:])
    return APP[i:i + 10 + m.start()] if m else APP[i:]


class Toasts(unittest.TestCase):
    def test_toasts_sit_at_the_top_on_desktop_and_phone(self):
        base = re.search(r"\n\.toast \{([^}]*)\}", CSS).group(1)
        self.assertIn("top: 66px", base)
        self.assertIn("bottom: auto", base)
        self.assertNotIn("bottom: 76px", CSS)
        self.assertNotIn("bottom: 90px", CSS)
        # build 69 (C1): on a phone the toast sits above the bottom tabs (Classic) or under the one header row (Clean), never over the header or Chats
        self.assertRegex(CSS, r"@media \(max-width: 720px\) \{[^@]*?\.toast \{ top: auto; bottom: calc\(72px")

    def test_no_needs_your_ok_toast_for_the_chat_in_front(self):
        b = fn("onNotice")
        self.assertIn('p.kind === "approval"', b)
        self.assertIn('S.screen === "chat"', b)
        self.assertIn("chat === S.chatId", b)
        # the skip comes before any toast is made
        self.assertLess(b.index('p.kind === "approval"'), b.index("toastLink("))

    def test_the_toast_goes_when_the_question_is_answered_or_the_run_ends(self):
        self.assertIn("function trimApprovalToasts(keep)", APP)
        self.assertIn("APPROVAL_TOASTS.push(", fn("onNotice"))
        h = APP[APP.index("function handle(type, p)"):]
        res = h[h.index('case "confirm_resolved"'):h.index('case "run_end"')]
        self.assertIn("trimApprovalToasts(S.confirms.length)", res)
        end = h[h.index('case "run_end"'):h.index('case "queue"')]
        self.assertIn("trimApprovalToasts(S.confirms.length)", end)
        # a state refresh (another device answered while this page was away) drops them too
        self.assertIn("trimApprovalToasts(S.confirms.length)", fn("applyState"))

    def test_toast_link_returns_its_node(self):
        b = fn("toastLink")
        self.assertIn("return n;", b)


class PhoneHeader(unittest.TestCase):
    def phone(self) -> str:
        i = CSS.index("build 67 (UI review 13 and 14)")
        return CSS[i:i + 2600]

    def test_show_live_work_folder_path_tuning_and_title_row_are_hidden_on_a_phone(self):
        b = self.phone()
        for sel in ("#adv-toggle", ".chat-head .workspace-label", ".chat-head .tuning", ".chat-titlebar"):
            self.assertIn(sel, b)
        self.assertIn("display: none !important", b)

    def test_the_switch_is_always_shown_and_always_reachable(self):
        b = self.phone()
        self.assertIn("#chat-seg { display: flex; }", b)
        # the chat column keeps only the switch on the Live work tab, so there is always a way back
        self.assertIn('body[data-chat-tab="live"] .chat-col > :not(#chat-seg) { display: none !important; }', b)
        self.assertNotRegex(CSS, r'data-chat-tab="live"\] \.chat-col \{ display: none; \}')

    def test_model_picker_attach_and_send_stay_on_one_line(self):
        b = self.phone()
        self.assertIn(".composer-row { flex-wrap: nowrap; }", b)
        self.assertIn(".composer-row .model-pick { flex: 1 1 auto; min-width: 0; }", b)
        self.assertIn(".composer-row .grow { display: none; }", b)
        # while a run goes (Cancel, hint) the row may wrap again
        self.assertIn("#btn-cancel:not([hidden])", b)

    def test_rename_and_delete_are_in_the_chats_list(self):
        b = fn("chatRow")
        self.assertIn('"ra-rename"', b)
        self.assertIn('"ra-delete"', b)
        self.assertIn('id="btn-chats-phone"', HTML)

    def test_desktop_keeps_show_live_work_and_the_title_bar(self):
        self.assertIn('id="adv-toggle"', HTML)
        self.assertIn('id="chat-titlebar"', HTML)
        # every one of the phone-only hiding rules is inside a max-width: 720px query
        i = CSS.index("build 67 (UI review 13 and 14)")
        j = CSS.index("#adv-toggle, .chat-head .workspace-label")
        self.assertGreater(CSS.rfind("@media (max-width: 720px)", i, j), 0)


class Polish(unittest.TestCase):
    def test_settings_is_a_gear_not_a_sun(self):
        i = HTML.index('id="btn-settings"')
        b = HTML[i:HTML.index("</button>", i)]
        self.assertIn("M19.4 15a1.7 1.7", b)          # the gear outline
        self.assertNotIn("M12 2.8v3M12 18.2v3", b)    # the old rays
        self.assertEqual(b.count("<circle"), 1)

    def test_the_two_sidebar_buttons_are_labeled_on_a_desktop_only(self):
        for bid, word in (("btn-settings", "Settings"), ("btn-help", "Help")):
            i = HTML.index(f'id="{bid}"')
            b = HTML[i:HTML.index("</button>", i)]
            self.assertIn(f'<span class="foot-label">{word}</span>', b)
            self.assertIn(f'aria-label="{word}"', b)
        self.assertRegex(CSS, r"@media \(min-width: 721px\) and \(max-width: 1000px\) \{ \.foot-label \{ display: none; \} \}")
        self.assertRegex(CSS, r"@media \(max-width: 720px\) \{\n  \.foot-label \{ display: none; \}")

    def test_the_closed_model_box_shows_the_name_only_on_a_phone(self):
        b = fn("modelNameOnly")
        self.assertIn("(max-width: 720px)", b)
        self.assertIn("o.value", b)
        self.assertIn("data-full", b)
        self.assertIn("modelNameOnly(sel);", fn("renderModelSelect"))
        # the open list shows the full lines
        init = fn("initModelPicker")
        self.assertIn('"data-open", "1"', init)
        self.assertIn('removeAttribute("data-open")', init)


class PlanBelongsToItsChat(unittest.TestCase):
    def test_the_server_says_which_chat_the_plan_is_for(self):
        self.assertIn('self.plan_chat = str(rec["id"]) if rec else ""', STATE)
        self.assertIn('"plan_chat": getattr(self, "plan_chat", "")', STATE)
        self.assertIn('"chat": str(getattr(app, "plan_chat", "") or "")', RUNNER)

    def test_state_refresh_shows_the_plan_only_in_its_own_chat(self):
        b = fn("applyState")
        self.assertNotIn("setPlan(st.plan);", b)
        self.assertIn("planHere(st.plan_chat", b)
        self.assertIn("S.plans[st.plan_chat] = st.plan", b)

    def test_opening_a_chat_clears_the_old_plan_and_shows_its_own(self):
        b = fn("renderTranscript")
        self.assertIn("setPlan(S.plans[rec.id] || null)", b)
        self.assertIn("setPlan(null)", fn("resetChatView"))

    def test_a_plan_event_of_another_chat_run_is_kept_not_shown(self):
        h = APP[APP.index("function agentEvent(p)"):]
        b = h[h.index('case "plan"'):h.index('case "context_pct"')]
        self.assertIn("S.plans[pc] = d", b)
        self.assertIn("planHere(S.runChat, S.running)", b)
        self.assertNotIn("setPlan(d); break;", b)

    def test_run_start_only_clears_the_plan_of_the_chat_in_front(self):
        h = APP[APP.index("function handle(type, p)"):]
        b = h[h.index('case "run_start"'):h.index('case "agent"')]
        self.assertIn("S.runChat = String(p.chat", b)
        self.assertIn("if (planHere(S.runChat, true)) setPlan(null)", b)

    def test_a_new_chat_does_not_inherit_a_running_chats_plan(self):
        self.assertIn("S.leftChat = S.running ? S.runChat : \"\"", fn("newChat"))
        self.assertIn("chat !== S.leftChat", fn("planHere"))


if __name__ == "__main__":
    unittest.main()
