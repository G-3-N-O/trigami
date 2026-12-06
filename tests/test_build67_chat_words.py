"""Build 67 (1.12.2), U4 chat words: Activity and tool lines in plain words (one lookup table), the approval card's wording, and the failed run
that says why once. Source-level checks plus the lookup functions run in node (skipped without node). The page itself is checked by
docs/screenshots/ui-1.12.2/pagecheck67_u4.py (not part of the suite). Wording and styling only: the answers the card sends are pinned here."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
APP = (STATIC / "app.js").read_text(encoding="utf-8")
ACT = (STATIC / "activity.js").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
NODE = shutil.which("node")


def table_keys(src: str, var: str) -> set[str]:
    m = re.search(r"var " + var + r" = \{(.*?)\n  \};", src, re.S)
    assert m, var
    return set(re.findall(r'"([a-z_]+)":\s*(?:"|\[)', m.group(1)))


def block(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def known_tool_names() -> set[str]:
    pol = (ROOT / "trigami" / "policy.py").read_text(encoding="utf-8")
    names = set(re.findall(r'"([a-z_]+)"', re.search(r"_KNOWN_TOOLS = frozenset\(\{(.*?)\}\)", pol, re.S).group(1)))
    gate = (ROOT / "trigami" / "remote" / "gate.py").read_text(encoding="utf-8")
    names |= set(re.findall(r'^TOOL_[A-Z_]+ = "([a-z_]+)"', gate, re.M))
    names |= {"look", "view_page", "browse", "fetch_url", "ask_for_help", "install_tools", "model_fallback"}
    return names


def node_eval(expr: str):
    code = ("const A = require(" + json.dumps(str(STATIC / "activity.js")) + "); process.stdout.write(JSON.stringify(" + expr + "));")
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


class LookupTable(unittest.TestCase):
    def test_every_tool_name_has_a_plain_label(self):
        missing = known_tool_names() - table_keys(ACT, "TOOL_WORDS")
        self.assertFalse(missing, f"no plain label for: {sorted(missing)}")

    def test_every_remote_and_gate_decision_is_covered(self):
        gate_py = (ROOT / "trigami" / "gate.py").read_text(encoding="utf-8")
        agent_py = (ROOT / "trigami" / "agent.py").read_text(encoding="utf-8")
        used = set(re.findall(r'self\.note\("([a-z_]+)"', gate_py)) | set(re.findall(r'gate\.note\("([a-z_]+)"', agent_py))
        used |= set(re.findall(r'_note_goldfish\("([a-z_]+)"', agent_py))
        used.discard("end_")   # the testguard status is appended to "end_"
        used |= {"end_tests_weakened", "end_test_changes"}
        missing = used - table_keys(ACT, "GATE_WORDS")
        self.assertFalse(missing, f"gate decisions without a plain verdict: {sorted(missing)}")

    def test_the_words_the_review_asked_for(self):
        for want in ("Ran a command", "Changed a file", "Read a file", "Saved a note to Memory", "Checked the finished work",
                     "Answer held back", "Passed"):
            self.assertIn('"' + want + '"', ACT)
        for want in ("You said yes", "Allowed by your rules", "Blocked"):
            self.assertIn('"' + want + '"', ACT)

    def test_the_raw_name_stays_in_title_attributes_and_the_detailed_view(self):
        self.assertIn('title: name }', APP)                                 # the chat tool line's tooltip is the raw name
        self.assertIn('h("span", { cls: "raw-name", text: name })', APP)    # and it shows in the Detailed view
        self.assertIn('title: raw }', APP)                                  # the Activity tool cell
        self.assertIn('title: row.rawVerdict', APP)                         # the Activity verdict chip
        self.assertIn('body[data-live="detailed"] .raw-name', CSS)
        self.assertRegex(CSS, r"\.rule-detail, \.raw-name \{ display: none; \}")
        # the Detailed activity pane still draws the raw tool name
        self.assertIn('h("summary", null, rec.cdot, h("strong", { text: name })', APP)

    def test_no_raw_verdict_words_are_printed_any_more(self):
        self.assertNotIn('" (you said yes)"', APP)
        self.assertNotIn('" (automatic)"', APP)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_lookup_results(self):
        r = node_eval("""({
          shell: A.plainTool('shell'), memory: A.plainTool('remember'), unknown: A.plainTool('github__list_repos'),
          held: A.plainRow({tool: 'gate', verdict: 'final_held'}), passed: A.plainRow({tool: 'gate', verdict: 'review_pass'}),
          yes: A.plainRow({tool: 'shell', verdict: 'confirm', confirmed: true}), auto: A.plainRow({tool: 'plan', verdict: 'allow', auto_allowed: true}),
          deny: A.plainRow({tool: 'shell', verdict: 'deny'}), no: A.plainRow({tool: 'write_file', verdict: 'confirm', confirmed: false})
        })""")
        self.assertEqual(r["shell"], "Ran a command")
        self.assertEqual(r["memory"], "Saved a note to Memory")
        self.assertEqual(r["unknown"], "Github list repos")      # a tool server's own name, spaced out
        self.assertEqual((r["held"]["label"], r["held"]["verdict"]), ("Checked the finished work", "Answer held back"))
        self.assertEqual((r["passed"]["label"], r["passed"]["verdict"]), ("Checked the finished work", "Passed"))
        self.assertEqual(r["held"]["rawTool"], "gate")
        self.assertEqual(r["held"]["rawVerdict"], "final_held")
        self.assertEqual(r["yes"]["verdict"], "You said yes")
        self.assertEqual(r["auto"]["verdict"], "Allowed by your rules")
        self.assertEqual((r["deny"]["verdict"], r["deny"]["label"]), ("Blocked", "Wanted to run a command"))
        self.assertEqual((r["no"]["verdict"], r["no"]["label"]), ("You said no", "Wanted to change a file"))


class ApprovalCard(unittest.TestCase):
    def card(self) -> str:
        return block(APP, "  function buildConfirmCard(", "  function answerChoice(")

    def test_the_new_sentences(self):
        c = self.card()
        for s in ('"Stop asking in this chat"', 'AW.title', 'AW.yes', 'AW.no'):
            self.assertIn(s, c)
        self.assertIn('"Run this command?", "Run it", "Don\'t run"', ACT)
        self.assertIn("Asking because \" + prog + \" is not on your list of commands that run without asking.", ACT)
        self.assertIn("Don't ask again about commands like this in this chat", ACT)
        self.assertIn("Don't ask again about this kind of action in this chat", ACT)

    def test_every_tool_kind_with_an_approval_has_its_own_title(self):
        keys = table_keys(ACT, "APPROVAL_WORDS")
        for name in ("shell", "write_file", "read_file", "fetch_url", "web_search", "browse", "remember", "forget", "remote_run", "remote_write_file"):
            self.assertIn(name, keys)

    def test_the_old_jargon_is_gone_from_the_card(self):
        c = self.card()
        for old in ('"Allow " + (c.tool', "Don't ask again for this rule", '"Allow all for this chat", on', "allowlist"):
            self.assertNotIn(old, c)
        self.assertNotIn("btn small deny", c)     # the stop-asking button is neutral now

    def test_the_rule_name_moves_to_the_detailed_view(self):
        c = self.card()
        self.assertIn('cls: "rule-detail"', c)
        self.assertIn('body[data-live="detailed"] .rule-detail', CSS)

    def test_same_choices_same_keys_same_answers(self):
        c = self.card()
        # the answers sent to the server are unchanged
        self.assertIn("answer(q, true, allow, deny, extra2)", c)
        self.assertIn("extra2.remember_rule = true", c)
        self.assertIn("{ allow_all_run: true }", c)
        self.assertIn('(active ? " (Y)" : "")', c)
        self.assertIn('AW.no + " (N)"', c)
        self.assertIn("answer(q, false, allow, deny)", c)
        # the permissive choice still asks once more
        self.assertIn("askConfirm({ title: \"Allow everything for the rest of this chat?\"", c)
        self.assertIn("card._deny = deny; card._allow = allow;", c)
        # the private-question and sandbox cards keep their own words
        for keep in ('"Approve"', '"Hand it over"', '"Allow once"', "Run this command without the sandbox?"):
            self.assertIn(keep, c)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_approval_helpers(self):
        r = node_eval("""({
          shell: A.approvalWords({tool: 'shell'}), file: A.approvalWords({tool: 'write_file'}), server: A.approvalWords({tool: 'gh__x', server: 'gh'}),
          other: A.approvalWords({tool: 'zzz'}),
          cmd: A.commandOf('{"command": "python invoice.py"}'), cmd2: A.commandOf('{"command": "ls", "cwd": "C:/x", "timeout": 5}'), notcmd: A.commandOf('{"path": "a"}'), bad: A.commandOf('{"command": "unfinished'),
          why: A.approvalReason('shell.not_allowlisted', "'python' is not on the allowlist", 'python invoice.py'),
          why2: A.approvalReason('shell.not_allowlisted', 'whatever', 'node app.js'),
          other_rule: A.approvalReason('file.sensitive', "'.env' looks like a secret file", ''),
          none: A.approvalReason('', '', ''),
          rem: A.rememberWords('shell.not_allowlisted'), rem2: A.rememberWords('file.overwrite')
        })""")
        self.assertEqual(r["shell"], {"title": "Run this command?", "yes": "Run it", "no": "Don't run"})
        self.assertEqual(r["file"]["title"], "Change this file?")
        self.assertEqual(r["server"]["title"], "Use this tool?")
        self.assertEqual(r["other"], {"title": "Allow this action?", "yes": "Allow", "no": "Don't allow"})
        self.assertEqual(r["cmd"], {"command": "python invoice.py", "rest": [], "hidden": False})
        self.assertEqual(r["cmd2"]["rest"], ["cwd: C:/x", "timeout: 5"])     # nothing the person decides on is hidden
        self.assertIsNone(r["notcmd"])
        self.assertIsNone(r["bad"])
        self.assertEqual(r["why"], "Asking because python is not on your list of commands that run without asking.")
        self.assertEqual(r["why2"], "Asking because node is not on your list of commands that run without asking.")
        self.assertEqual(r["other_rule"], "'.env' looks like a secret file")     # other rules keep the server's own sentence
        self.assertEqual(r["none"], "This action needs your approval.")
        self.assertEqual(r["rem"], "Don't ask again about commands like this in this chat")
        self.assertEqual(r["rem2"], "Don't ask again about this kind of action in this chat")


class FailedRun(unittest.TestCase):
    def test_the_summary_carries_the_sentence_and_both_buttons(self):
        b = block(APP, "  function decorateFailedCard(", "  /* build 44: the person is looking at this chat")
        self.assertIn('text: "Try again"', b)
        self.assertIn('"Show the error"', b)
        self.assertIn("send(task)", b)
        self.assertIn("failedSentence", b)
        self.assertIn('cls: "rc-why"', b)

    def test_try_again_goes_through_the_normal_send_path(self):
        s = block(APP, "  function send(again) {", "  function autosize")
        self.assertIn('withCostlyConfirm(function (conf) { return api("POST", "/api/run", conf ? Object.assign({}, body, { confirm: true }) : body); }', s)
        self.assertIn("var retry = typeof again === \"string\"", s)
        self.assertIn("if (!retry) { box.value", s)          # the draft in the box is left alone
        self.assertIn("addEventListener(\"submit\", function (e) { e.preventDefault(); send(); }", APP)

    def test_the_error_is_shown_once(self):
        e = block(APP, '      case "run_end": {', '      case "queue":')
        self.assertIn("failedRun && errIsFinal", e)                        # no assistant-styled copy of the error
        self.assertIn("er.node.parentNode.removeChild(er.node)", e)        # the red line goes
        self.assertIn("if (!failedRun) addMsg(\"system\"", e)               # nor the "Stopped: ..." line
        self.assertLess(e.index("addRunCard(p.card"), e.index("if (failedRun && !noModel && !unreachable) addFeedbackBar"))   # the feedback buttons sit under the summary
        self.assertIn("raw: rawErr.join", e)                                # and the raw text stays available

    def test_the_transcript_replay_matches(self):
        t = block(APP, "  function renderTranscript(", "  /* build 64: the toolkit")
        self.assertIn("tFailed && tErrFinal", t)
        self.assertLess(t.index("addRunCard(t.card"), t.index("if (tFailed && !tNoModel && !tUnreach) addFeedbackBar"))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_sentences(self):
        r = node_eval("""({
          p: A.failedSentence('provider_error', 'basalt'), p2: A.failedSentence('provider_error', ''), parse: A.failedSentence('parse_failed', 'basalt'),
          ctx: A.failedSentence('context_overflow', 'x'), t: A.failedSentence('tests_failed', ''), w: A.failedSentence('tests_weakened', ''),
          e: A.failedSentence('error', ''), odd: A.failedSentence('something_new', '')
        })""")
        self.assertEqual(r["p"], "Stopped because the model (basalt) did not answer.")
        self.assertEqual(r["p2"], "Stopped because the model did not answer.")
        self.assertIn("could not read", r["parse"])
        self.assertIn("no longer fits", r["ctx"])
        self.assertIn("tests do not pass", r["t"])
        self.assertIn("weakened", r["w"])
        self.assertEqual(r["e"], "Stopped because something went wrong.")
        self.assertEqual(r["odd"], "Stopped before the task was finished (something new).")


class JargonPass(unittest.TestCase):
    def test_pair_becomes_link_and_connect_on_screen(self):
        for old in ('"Show pairing code"', '"Pair and test"', '"Paired browsers"', 'text: "Paired devices"', "Copy this pairing link", "Waiting for the browser to pair."):
            self.assertNotIn(old, APP)
        for new in ('"Show a connection code"', '"Connect and test"', '"Linked browsers"', "Copy this link, click"):
            self.assertIn(new, APP)


if __name__ == "__main__":
    unittest.main()
