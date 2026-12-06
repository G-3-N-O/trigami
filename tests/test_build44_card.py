"""Build 44: the run card (trigami/runcard.py), its wiring in the agent, the text-mode parser, history and the chat rows."""

import json
import tempfile
import unittest
from pathlib import Path

from trigami import history, runcard, textmode
from trigami.agent import Agent, NATIVE_SYSTEM
from trigami.audit import AuditLog
from trigami.executor import Executor
from trigami.policy import Policy
from trigami.tools import Toolbox

from .gate_helpers import GateCase, call, say
from .test_build43_append_only import Recorder

BLOCK = '```trigami-card\n{"next_steps": ["Run: python bot.py --login", "Add your phone number"], "not_verified": ["Only mock data"]}\n```'


class SplitFinalTests(unittest.TestCase):
    def test_no_block_changes_nothing(self):
        self.assertEqual(runcard.split_final("All done."), ("All done.", {}))
        self.assertEqual(runcard.split_final(""), ("", {}))
        self.assertEqual(runcard.split_final(None), ("", {}))

    def test_block_is_removed_and_read(self):
        text, card = runcard.split_final("Built the bot.\n\n" + BLOCK)
        self.assertEqual(text, "Built the bot.")
        self.assertEqual(card["next_steps"], ["Run: python bot.py --login", "Add your phone number"])
        self.assertEqual(card["not_verified"], ["Only mock data"])

    def test_block_in_the_middle_is_removed(self):
        text, card = runcard.split_final("Before.\n" + BLOCK + "\nTidied up: moved 2 files.")
        self.assertNotIn("trigami-card", text)
        self.assertIn("Before.", text)
        self.assertIn("Tidied up", text)
        self.assertTrue(card["next_steps"])

    def test_bad_json_is_dropped_but_still_hidden(self):
        text, card = runcard.split_final("Done.\n```trigami-card\n{not json\n```")
        self.assertEqual(card, {})
        self.assertEqual(text, "Done.")

    def test_wrong_shapes_are_ignored(self):
        self.assertEqual(runcard.split_final('x\n```trigami-card\n["a"]\n```')[1], {})
        self.assertEqual(runcard.split_final('x\n```trigami-card\n{"next_steps": "run it"}\n```')[1], {})
        self.assertEqual(runcard.split_final('x\n```trigami-card\n{"next_steps": [1, null, {}, "ok"]}\n```')[1], {"next_steps": ["ok"]})

    def test_huge_lists_and_long_lines_are_limited(self):
        body = json.dumps({"next_steps": [f"step {i} " + "x" * 300 for i in range(10)], "not_verified": ["a"] * 20})
        _text, card = runcard.split_final("ok\n```trigami-card\n" + body + "\n```")
        self.assertEqual(len(card["next_steps"]), runcard.MAX_STEPS)
        self.assertTrue(all(len(s) <= runcard.MAX_STEP_CHARS for s in card["next_steps"]))
        self.assertEqual(card["not_verified"], ["a"])

    def test_oversized_block_is_dropped(self):
        body = json.dumps({"next_steps": ["x" * 100] * 100})
        text, card = runcard.split_final("ok\n```trigami-card\n" + body + "\n```")
        self.assertEqual((text, card), ("ok", {}))

    def test_control_characters_are_cleaned(self):
        _t, card = runcard.split_final('ok\n```trigami-card\n{"next_steps": ["a\\u0007b\\nc"]}\n```')
        self.assertEqual(card["next_steps"], ["a b c"])

    def test_other_fences_are_left_alone(self):
        text = "Use:\n```python\nprint(1)\n```"
        self.assertEqual(runcard.split_final(text), (text, {}))

    def test_block_inside_a_text_mode_final_string(self):
        reply = json.dumps({"final": "Done.\n\n" + BLOCK})
        inner = textmode._final_object(reply)
        text, card = runcard.split_final(inner)
        self.assertEqual(text, "Done.")
        self.assertEqual(len(card["next_steps"]), 2)


class BuildCardTests(unittest.TestCase):
    def test_done_without_steps_is_finished(self):
        c = runcard.build_card("done", 5, 12.34)
        self.assertEqual((c["state"], c["label"], c["seconds"]), ("finished", "Finished", 12.3))

    def test_done_with_steps_needs_you(self):
        c = runcard.build_card("done", 5, 3, {"next_steps": ["Log in"]})
        self.assertEqual((c["state"], c["label"], c["next_steps"]), ("needs_you", "Finished, needs you", ["Log in"]))

    def test_stopped_statuses(self):
        for st in ("budget", "no_work", "stall", "loop", "canceled", "interrupted"):
            self.assertEqual(runcard.build_card(st, 1, 1)["state"], st and "stopped", st)

    def test_failed_statuses(self):
        for st in ("tests_failed", "tests_weakened", "provider_error", "parse_failed", "context_overflow", "error"):
            self.assertEqual(runcard.build_card(st, 1, 1)["state"], "failed", st)

    def test_model_verified_claims_are_ignored(self):
        c = runcard.build_card("done", 1, 1, {"verified": ["Everything works"], "next_steps": []})
        self.assertEqual(c["verified"], [])

    def test_verified_comes_from_facts(self):
        c = runcard.build_card("done", 1, 1, {}, {"tests": "passed", "live": [{"state": "done", "services": ["api.example.com"]}]})
        self.assertEqual(len(c["verified"]), 2)
        self.assertIn("Verified: live (api.example.com)", c["verified"])
        self.assertEqual(c["not_verified"], [])

    def test_live_check_states(self):
        for state in ("skipped", "not_possible"):
            c = runcard.build_card("done", 1, 1, {}, {"live": [{"state": state, "services": ["x.com"]}]})
            self.assertEqual(c["not_verified"], ["Not verified live (x.com)"])
            self.assertEqual(c["verified"], [])
        c = runcard.build_card("done", 1, 1, {}, {"live": [{"state": "failed", "services": []}]})
        self.assertEqual(c["not_verified"], ["Live check failed"])

    def test_mocked_and_model_not_verified(self):
        c = runcard.build_card("done", 1, 1, {"not_verified": ["Never ran on Mac"]}, {"mocked": True})
        self.assertEqual(c["not_verified"], ["Never ran on Mac", "External services were only mocked"])

    def test_bad_inputs_do_not_raise(self):
        c = runcard.build_card(None, "x", "y", "nope", [1])
        self.assertEqual(c["state"], "stopped")
        self.assertEqual(c["seconds"], 0.0)

    def test_clean_card_and_lines(self):
        self.assertIsNone(runcard.clean_card({"state": "weird"}))
        self.assertIsNone(runcard.clean_card("x"))
        c = runcard.build_card("done", 1, 75, {"next_steps": ["Log in"]}, {"tests": "passed"})
        self.assertEqual(runcard.clean_card(c), c)
        text = runcard.card_text(c)
        self.assertIn("Finished, needs you in 1 min 15 s", text)
        self.assertIn("1. Log in", text)
        self.assertEqual(runcard.card_text(None), "")


class TextModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.box = Toolbox(Path(tmp.name).resolve(), trust_env=False)

    def test_card_fence_in_a_plain_answer_is_prose(self):
        p = textmode.parse("All set.\n\n" + BLOCK, self.box)
        self.assertFalse(p.is_call)
        self.assertEqual(p.error, "")
        self.assertEqual(p.final, "")

    def test_card_fence_with_a_real_call_does_not_hide_the_call(self):
        reply = BLOCK + '\n```json\n{"tool": "read_file", "args": {"path": "a.txt"}}\n```'
        p = textmode.parse(reply, self.box)
        self.assertTrue(p.is_call)
        self.assertEqual(p.tool, "read_file")

    def test_constrained_final_object_carries_the_block(self):
        reply = json.dumps({"final": "Done.\n\n" + BLOCK})
        p = textmode.parse(reply, self.box, constrained=True)
        self.assertEqual(p.error, "")
        self.assertIn("trigami-card", p.final)
        self.assertEqual(runcard.split_final(p.final)[0], "Done.")

    def test_fenced_final_object_with_block(self):
        reply = "```json\n" + json.dumps({"final": "Done.\n\n" + BLOCK}) + "\n```"
        p = textmode.parse(reply, self.box)
        self.assertEqual(runcard.split_final(p.final)[1]["not_verified"], ["Only mock data"])

    def test_envelope_info_keeps_the_card_fence_in_prose(self):
        prose, kind = textmode.envelope_info("Done.\n" + BLOCK, self.box)
        self.assertEqual(kind, "")
        self.assertIn("trigami-card", prose)

    def test_both_system_prompts_mention_the_card(self):
        self.assertIn("trigami-card", NATIVE_SYSTEM)
        self.assertIn("trigami-card", textmode.system_prompt(self.box))
        self.assertIn("trigami-card", textmode.FORMAT_HELP)
        self.assertIn("trigami-card", textmode.CONSTRAINED_HELP)


class AgentCardTests(GateCase):
    def test_native_final_is_stripped_and_the_kept_reply_is_verbatim(self):
        reply = "Built it.\n\n" + BLOCK
        # a first reply is sent back once by the no-work nudge only for work tasks; a question task ends at once
        prov = Recorder(say(reply))
        res = self.agent(prov, max_steps=10).run("What does a calculator module do?")
        self.assertEqual(res.status, "done")
        self.assertEqual(res.final, "Built it.")
        self.assertEqual(res.card["next_steps"][0], "Run: python bot.py --login")

    def test_a_reply_sent_back_stays_verbatim_in_the_next_request(self):
        reply = "I will write a calculator.\n\n" + BLOCK
        prov = Recorder(say(reply), call("write_file", path="calc.txt", content="x = 1\n"), say("Done.\n\n" + BLOCK))
        res = self.agent(prov, max_steps=10).run("Build a small calculator module with tests")
        self.assertEqual(res.status, "done")
        self.assertEqual(res.final, "Done.")
        sent = [json.loads(m) for m in prov.sent[1]]
        self.assertIn(reply, [m["content"] for m in sent if m["role"] == "assistant"])  # kept after the nudge, unedited

    def test_a_held_reply_stays_verbatim_in_the_next_request(self):
        from trigami.agent import QUIET_END_NUDGE  # noqa: F401  (the nudge path keeps replies as they were)
        reply = "Nothing was changed.\n\n" + BLOCK
        prov = Recorder(say(""), say(reply))
        res = self.agent(prov, max_steps=10).run("What does a calculator module do?")
        self.assertEqual(res.final, "Nothing was changed.")
        self.assertEqual(len(prov.sent), 2)

    def test_no_block_no_card(self):
        res = self.agent(Recorder(say("It adds numbers.")), max_steps=10).run("What does a calculator module do?")
        self.assertEqual((res.final, res.card), ("It adds numbers.", {}))

    def test_live_check_facts(self):
        agent = self.agent(Recorder(say("Fine.")), max_steps=10)
        agent.note_live_check("done", ["api.example.com"])
        agent.note_live_check("bogus", ["x"])
        res = agent.run("What does a calculator module do?")
        # a run starts over: facts of an earlier run never leak into the next one
        self.assertEqual(res.facts["live"], [])
        orig = agent._run

        def run_with_note(task, context=""):
            agent.note_live_check("skipped", ["api.example.com"])
            return orig(task, context)
        agent._run = run_with_note
        agent.provider = Recorder(say("Fine."))
        res = agent.run("What does a calculator module do?")
        self.assertEqual(res.facts["live"], [{"state": "skipped", "services": ["api.example.com"]}])
        card = runcard.build_card(res.status, res.steps, 1, res.card, res.facts)
        self.assertEqual(card["not_verified"], ["Not verified live (api.example.com)"])

    def test_text_mode_run_with_the_block_in_a_plain_answer(self):
        executor = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: True, audit=AuditLog(self.audit_path))
        prov = Recorder(say("Explained.\n\n" + BLOCK))
        agent = Agent(prov, executor, tool_mode="text", max_steps=10)
        res = agent.run("What does a calculator module do?")
        self.assertEqual(res.status, "done")
        self.assertEqual(res.final, "Explained.")
        self.assertEqual(len(res.card["next_steps"]), 2)

    def test_text_mode_run_with_a_final_object(self):
        executor = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: True, audit=AuditLog(self.audit_path))
        prov = Recorder(say(json.dumps({"final": "Explained.\n\n" + BLOCK})))
        agent = Agent(prov, executor, tool_mode="text", max_steps=10)
        res = agent.run("What does a calculator module do?")
        self.assertEqual((res.status, res.final), ("done", "Explained."))
        self.assertEqual(res.card["not_verified"], ["Only mock data"])


class HistoryAndChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = history.HistoryStore(Path(tmp.name).resolve())

    def test_the_card_round_trips_through_a_saved_chat(self):
        rec = history.new_record("m", "w")
        card = runcard.build_card("done", 3, 9, {"next_steps": ["Log in"]}, {"tests": "passed"})
        history.add_turn(rec, "t", "f", "done", 3, [], None, card)
        history.add_turn(rec, "t2", "f2", "done", 1, [])
        self.store.save(rec)
        got = self.store.load(rec["id"])
        self.assertEqual(got["turns"][0]["card"], card)
        self.assertNotIn("card", got["turns"][1])

    def test_a_planted_card_is_validated_and_limited(self):
        rec = history.new_record("m", "w")
        history.add_turn(rec, "t", "f", "done", 1, [])
        rec["turns"][0]["card"] = {"state": "needs_you", "seconds": "9e99", "next_steps": [f"{i}" + "x" * 5000 for i in range(50)],
                                   "verified": "no", "evil": "<script>"}
        got = history.clean_record(json.loads(json.dumps(rec)))
        card = got["turns"][0]["card"]
        self.assertEqual(len(card["next_steps"]), runcard.MAX_STEPS)
        self.assertLessEqual(len(card["next_steps"][0]), runcard.MAX_STEP_CHARS)
        self.assertEqual(card["verified"], [])
        self.assertNotIn("evil", card)
        rec["turns"][0]["card"] = {"state": "hacked"}
        self.assertNotIn("card", history.clean_record(rec)["turns"][0])

    def test_unread_flag_round_trips(self):
        rec = history.new_record("m", "w")
        history.add_turn(rec, "t", "f", "done", 1, [])
        self.assertFalse(history.clean_record(rec)["unread"])
        rec["unread"] = True
        self.store.save(rec)
        self.assertTrue(self.store.load(rec["id"])["unread"])
        rec["unread"] = "yes"
        self.assertFalse(history.clean_record(rec)["unread"])

    def test_chat_row_needs_you_follows_the_latest_turn(self):
        from trigami.ui import chats
        rec = history.new_record("m", "w")
        history.add_turn(rec, "t", "f", "done", 1, [], None, runcard.build_card("done", 1, 1, {"next_steps": ["Log in"]}))
        row = chats.summary_row(rec)
        self.assertTrue(row["needs_you"])
        self.assertFalse(row["unread"])
        history.add_turn(rec, "t2", "f", "done", 1, [], None, runcard.build_card("done", 1, 1))
        self.assertFalse(chats.summary_row(rec)["needs_you"])
        history.add_turn(rec, "t3", "f", "done", 1, [])
        self.assertFalse(chats.summary_row(rec)["needs_you"])
        rec["unread"] = True
        self.assertTrue(chats.summary_row(rec)["unread"])


if __name__ == "__main__":
    unittest.main()
