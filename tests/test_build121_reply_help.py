"""Build 121 (2.2.0, A1): a reply that cannot be used gets help instead of ending the run.

After the model's own retries are spent the steps come in one fixed order: the other tool format, a web search, one short question to the
fallback model, the person. Scripted models, a fake web search and a fake fallback only: nothing here touches the network or an engine.
"""

import dataclasses
import json
import threading
import unittest

from trigami import ladder
from trigami.agent import REPLY_BAD_CALL, REPLY_CUT
from trigami.fallback import LIMIT_WORDS, REPLY_SYSTEM, RUN_MAX_HINTS, RUN_MAX_STEPS
from trigami.ladder import REPLY_EPISODES, REPLY_RUNGS, Ladder, LadderConfig
from trigami.providers import AssistantTurn, ProviderError
from trigami.providers.base import ToolCall
from trigami.track import SUMMARY_SYSTEM

from .gate_helpers import call, say
from .test_build69_help_ladder import FakeFallback, HelpCase

UNREADABLE = "the server returned HTTP 500: The model produced output that does not match the expected peg-native format"


def bad(tool="read_file"):
    """A native call whose arguments are not valid JSON."""
    return AssistantTurn(tool_calls=[ToolCall("b1", tool, {}, "arguments are not valid JSON")])


def text_call(tool, args):
    return say("```json\n" + json.dumps({"tool": tool, "args": args}) + "\n```")


def cut(path="big.py"):
    turn = call("write_file", path=path, content="x = 1\n" * 20)
    turn.finish_reason = "length"
    return turn


class Replies:
    """The local model: `rule(text_mode, messages, n)` gives the next turn. The summary call of a format switch is answered apart from it."""

    def __init__(self, rule):
        self.rule, self.n, self.summaries, self.requests = rule, 0, 0, []

    def chat(self, messages, tools, **kw):
        if messages[0]["content"] == SUMMARY_SYSTEM:
            self.summaries += 1
            return say("SUMMARY OF THE WORK")
        self.n += 1
        self.requests.append(([dict(m) for m in messages], tools))
        out = self.rule(tools is None, messages, self.n)
        if isinstance(out, Exception):
            raise out
        return out

    def close(self):
        pass


def shown(messages):
    return "\n".join(str(m.get("content")) for m in messages)


class ReplyCase(HelpCase):
    LADDER = {"can_switch_mode": False, "research": True, "handoff": True}  # the model's entry names a tool format (can_switch_mode False)

    def make(self, rule, *, answers=None, private=False, research=True, **kw):
        model = Replies(rule)
        fb = FakeFallback(answers) if answers is not None else None
        cfg = LadderConfig(**{**self.LADDER, "research": research and not private, "escalation": fb is not None})
        agent = self.build(model, fallback=fb, private=private, search=research, ladder=cfg, **kw)
        self.help = []  # the events of the ladder for replies alone (the ordinary when-stuck ladder may take a step of its own before it)
        agent.reply_ladder.set_emit(lambda k, d: (self.help.append((k, d)), agent._emit(k, d)))
        return agent, model, fb

    def rungs(self, status="fired"):
        return [d["rung"] for k, d in self.help if k == "ladder" and d.get("status") == status]

    def modes(self):
        return [(d["from"], d["to"]) for k, d in self.events if k == "tool_mode"]


class FixedOrderTests(ReplyCase):
    def test_the_other_tool_format_comes_first_even_when_the_entry_names_one(self):
        def rule(text, messages, n):
            if not text:
                return bad()
            return text_call("read_file", {"path": "a.txt"}) if n == 4 else say('{"final": "a.txt says hello."}')
        agent, model, _fb = self.make(rule)
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(self.rungs(), ["switch_mode"])
        self.assertEqual(self.modes(), [("native", "text")])
        self.assertEqual(model.summaries, 1)
        self.assertEqual(self.searches, [])
        self.assertIn("Nothing in your last reply was used", shown(model.requests[3][0]))

    def test_no_usable_reply_in_the_other_format_goes_back_to_its_own_and_searches(self):
        def rule(text, messages, n):
            if text:
                return say('{"tool": "read_file", "args": {')
            return say("It says hello.") if "Trigami searched the web for you" in shown(messages) else bad()
        agent, model, _fb = self.make(rule)
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(self.rungs(), ["switch_mode", "research"])
        self.assertEqual(self.modes(), [("native", "text"), ("text", "native")])
        self.assertEqual(model.summaries, 1)  # going back uses the same summary: nothing happened in between
        self.assertEqual(len(self.searches), 1)
        self.assertIn("tool call", self.searches[0])
        for private in ("a.txt", "read_file", "local LLM agent the"):
            self.assertNotIn(private, self.searches[0])

    def test_then_one_short_question_to_the_fallback_model_which_never_does_a_step(self):
        def rule(text, messages, n):
            return say("It says hello.") if "Send one small call at a time." in shown(messages) else bad()
        agent, model, fb = self.make(rule, answers=["Send one small call at a time."])
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(self.rungs(), ["switch_mode", "research", "escalate", "handback"])
        self.assertEqual(len(fb.calls), 1)
        self.assertEqual(fb.calls[0][0]["content"], REPLY_SYSTEM)
        self.assertIn(REPLY_BAD_CALL, fb.calls[0][1]["content"])
        self.assertIn("UNTRUSTED", shown(model.requests[-1][0]))
        self.assertNotIn("handoff", self.rungs() + self.rungs("skipped"))

    def test_the_question_carries_no_file_text_and_no_tool_output(self):
        (self.root / "secretplan.py").write_text("PLAN = 'top secret words'\n")

        def rule(text, messages, n):
            if n == 1:
                return call("read_file", path="secretplan.py")
            return bad()
        agent, _model, fb = self.make(rule, answers=["Keep it short."])
        self.run_agent(agent, "explain the plan")
        self.assertNotIn("top secret", shown(fb.calls[0]))
        self.assertNotIn("secretplan", shown(fb.calls[0]))

    def test_the_last_step_asks_the_person_and_the_card_says_so(self):
        def rule(text, messages, n):
            return say("I cannot write a valid tool call. What should I do next?") if "Rung 6 of 6" in shown(messages) else bad()
        agent, model, fb = self.make(rule, answers=["Keep it short."])
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(self.rungs(), ["switch_mode", "research", "escalate", "handback", "ask_user"])
        self.assertIn("What should I do next?", res.final)
        self.assertTrue(agent.helpsteps.facts(res.status)["could_not_finish"])

    def test_when_nothing_works_the_end_says_what_was_tried(self):
        agent, model, fb = self.make(lambda text, messages, n: bad(), answers=["Keep it short."])
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.status, "parse_failed")
        self.assertIn("The model's replies could not be used: " + REPLY_BAD_CALL, res.final)
        for words in ("Switching tool mode", "What I need from you", "Should I try again"):
            self.assertIn(words, res.final)
        self.assertEqual(model.n, 4 + 4)  # its own retries (one more with a fallback set up: the format nudge), then one try per step
        self.assertEqual(len(fb.calls), 1)
        self.assertTrue(agent.helpsteps.facts(res.status)["reply_help"])  # the app does not continue on top of it

    def test_each_step_fires_once_per_episode_and_two_episodes_are_the_limit(self):
        used = []

        def rule(text, messages, n):
            # one usable reply right after each switch of the format, else none: a new episode each time
            if len(self.modes()) > len(used):
                used.append(n)
                return text_call("read_file", {"path": f"f{n}.txt"}) if text else call("read_file", path=f"f{n}.txt")
            return say('{"tool": "read_file", "args": {') if text else bad()
        agent, model, _fb = self.make(rule, max_steps=60)
        res = self.run_agent(agent, "read the files")
        self.assertEqual(res.status, "parse_failed")
        self.assertEqual(len(used), REPLY_EPISODES)
        self.assertEqual(self.rungs(), ["switch_mode"] * REPLY_EPISODES)
        self.assertIn("2 times in this run", res.final)
        self.assertNotIn("reply_help", agent.helpsteps.facts(res.status))  # no step ran for this last problem

    def test_a_usable_reply_gives_the_own_retries_back(self):
        script = {1: bad(), 2: bad(), 3: call("read_file", path="a.txt"), 4: bad(), 5: bad(), 6: say("It says hello.")}
        agent, _model, _fb = self.make(lambda text, messages, n: script[n])
        self.assertEqual(self.run_agent(agent, "what does a.txt say?").status, "done")
        self.assertEqual(self.rungs(), [])


class WhichRepliesTests(ReplyCase):
    def test_a_reply_cut_twice_at_the_output_limit(self):
        def rule(text, messages, n):
            if n <= 2:
                return cut()
            if n == 3:
                return text_call("write_file", {"path": "big.py", "content": "x = 1\n"}) if text else bad()
            return say('{"final": "Wrote big.py."}')
        agent, model, _fb = self.make(rule)
        res = self.run_agent(agent, "write big.py: a python file that sets x to 1")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(self.rungs(), ["switch_mode"])
        self.assertEqual((self.root / "big.py").read_text(), "x = 1\n")
        self.assertTrue(any(REPLY_CUT in d.get("reason", "") for k, d in self.events if k == "retry"))

    def test_a_finished_append_is_not_made_twice(self):
        (self.root / "notes.py").write_text("a = 1\n")
        append = {"path": "notes.py", "content": "b = 2\n", "append": True}

        def rule(text, messages, n):
            if n <= 2:
                return call("read_file", path="notes.py") if n == 1 else call("write_file", **append)
            if "Trigami searched the web for you" in shown(messages):
                return say("Added b = 2 to notes.py.")
            return text_call("write_file", append) if text else cut("other.py")  # the summary may not say it was made, so it is sent again
        agent, _model, _fb = self.make(rule, max_steps=30)
        self.run_agent(agent, "add b = 2 to notes.py, a python file")
        self.assertEqual((self.root / "notes.py").read_text(), "a = 1\nb = 2\n")
        self.assertEqual(self.rungs()[:2], ["switch_mode", "research"])  # a repeated finished action is not a usable reply

    def test_a_reply_the_server_could_not_read(self):
        for error in (UNREADABLE, "the server returned HTTP 500: Failed to parse input at pos 7"):  # an older engine's words for the same thing
            def rule(text, messages, n, error=error):
                return say('{"final": "It says hello."}') if text else ProviderError(error)
            with self.subTest(error):
                agent, _model, _fb = self.make(rule)
                res = self.run_agent(agent, "what does a.txt say?")
                self.assertEqual(res.status, "done", res.final)
                self.assertEqual(self.rungs(), ["switch_mode"])

    def test_a_server_that_does_not_take_the_other_format_goes_on_with_the_next_step(self):
        def rule(text, messages, n):
            if text:
                return ProviderError("the server returned HTTP 400: plain replies are not supported")
            return say("It says hello.") if "Trigami searched the web for you" in shown(messages) else bad()
        agent, _model, _fb = self.make(rule)
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(self.rungs(), ["switch_mode", "research"])

    def test_an_ordinary_server_error_still_ends_the_run_at_once(self):
        agent, model, _fb = self.make(lambda text, messages, n: ProviderError("the server returned HTTP 401: bad key"))
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual((res.status, model.n, self.rungs()), ("provider_error", 1, []))


class WhoDoesTheWorkTests(ReplyCase):
    """A fallback model that may take a step when the main model is down still does none for replies that cannot be used."""

    def make(self, rule, **kw):
        agent, model, fb = super().make(rule, **kw)
        agent.provider.cfg = dataclasses.replace(agent.provider.cfg, on_down=True)
        return agent, model, fb

    def test_an_error_in_the_other_format_is_not_a_model_that_is_down(self):
        def rule(text, messages, n):
            if text:
                return ProviderError("the server returned HTTP 400: plain replies are not supported")
            return say("It says hello.") if "Keep it short." in shown(messages) else bad()
        agent, _model, fb = self.make(rule, answers=["Keep it short."])
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual((res.status, res.final), ("done", "It says hello."))
        self.assertEqual(self.rungs(), ["switch_mode", "research", "escalate", "handback"])
        self.assertEqual([c[0]["content"] for c in fb.calls], [REPLY_SYSTEM])  # its one question and nothing else

    def test_neither_is_a_reply_the_server_could_not_read(self):
        agent, _model, fb = self.make(lambda text, messages, n: say('{"final": "It says hello."}') if text else ProviderError(UNREADABLE), answers=[])
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual((res.status, res.final, fb.calls), ("done", "It says hello.", []))

    def test_a_step_by_the_fallback_model_is_not_a_usable_reply_of_the_main_model(self):
        """The engine is really gone for one call. The person allowed the hand-over for that, but it does not end the help."""
        def rule(text, messages, n):
            if text:
                return ProviderError("could not connect to local") if not self.fb.calls else say('{"tool": "read_file", "args": {')
            return say("It says hello.") if "Trigami searched the web for you" in shown(messages) else bad()
        agent, _model, self.fb = self.make(rule, answers=['```json\n{"tool": "read_file", "args": {"path": "f1.txt"}}\n```'])
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual((res.status, len(self.fb.calls)), ("done", 1), res.final)
        self.assertEqual(self.rungs(), ["switch_mode", "research"])  # one episode
        self.assertEqual(self.modes(), [("native", "text"), ("text", "native")])  # back to the format that is its own

    def test_the_hand_over_works_again_after_the_help(self):
        def rule(text, messages, n):
            if len(self.modes()) == 0:
                return bad()
            return text_call("read_file", {"path": "a.txt"}) if n == 5 else ProviderError("the server returned HTTP 500: out of memory")
        agent, _model, fb = self.make(rule, answers=['{"final": "It says hello."}'])
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual((res.status, len(fb.calls)), ("done", 1), res.final)


class NothingHalfUsedTests(ReplyCase):
    CALL_AS_TEXT = '```json\n{"tool": "read_file", "args": {"path": "a.txt"}}\n```'

    def test_a_call_written_as_text_is_never_the_answer(self):
        def rule(text, messages, n):
            if "Rung 6 of 6" in shown(messages):
                return say("It says hello.")
            return say(self.CALL_AS_TEXT) if "Trigami searched the web for you" in shown(messages) else say('{"tool": "read_file", "args": {') if text else bad()
        agent, _model, _fb = self.make(rule)
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.final, "It says hello.")
        self.assertEqual(self.rungs(), ["switch_mode", "research", "ask_user"])

    def test_an_answer_in_the_other_formats_wrapper_is_read(self):
        def rule(text, messages, n):
            if "Trigami searched the web for you" in shown(messages):
                return say('{"final": "It says hello."}')
            return say('{"tool": "read_file", "args": {') if text else bad()
        agent, _model, _fb = self.make(rule)
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual((res.status, res.final), ("done", "It says hello."))

    def test_a_reply_that_ran_in_part_says_so(self):
        (self.root / "notes.py").write_text("a = 1\n")
        append, other = ({"path": p, "content": "b = 2\n", "append": True} for p in ("notes.py", "log.py"))

        def rule(text, messages, n):
            if n <= 2:
                return call("read_file", path="notes.py") if n == 1 else call("write_file", **append)
            if "Trigami searched the web for you" in shown(messages):
                return say("Added b = 2 to notes.py.")
            if text:  # the first call is new and runs, the second one was made before
                return say(json.dumps({"tool": "write_file", "args": other, "also": [{"tool": "write_file", "args": append}]}))
            return cut("other.py")
        agent, model, _fb = self.make(rule, max_steps=30)
        agent.batch = True
        self.run_agent(agent, "add b = 2 to notes.py, a python file")
        self.assertEqual([(self.root / p).read_text() for p in ("notes.py", "log.py")], ["a = 1\nb = 2\n", "b = 2\n"])
        self.assertEqual(self.rungs()[:2], ["switch_mode", "research"])
        after = shown(model.requests[-1][0])
        self.assertIn("A part of your last reply ran, so do not send that part again.", after)
        self.assertNotIn("Nothing in your last reply was used", after)
        self.assertEqual(model.summaries, 2)  # the first one does not know about log.py

    def test_help_that_never_ran_leaves_the_app_free_to_continue(self):
        self.LADDER = {**self.LADDER, "format_pinned": True}
        agent, _model, _fb = self.make(lambda text, messages, n: bad(), research=False)
        agent.unattended = True
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual((res.status, self.rungs()), ("parse_failed", []))
        self.assertNotIn("reply_help", agent.helpsteps.facts(res.status))


class LimitsTests(ReplyCase):
    def test_a_cancel_during_a_server_error_is_a_cancel(self):
        for error, last in (("the server returned HTTP 400: plain replies are not supported", True), (UNREADABLE, False)):
            def rule(text, messages, n, error=error, last=last):
                if text or not last:
                    agent.cancel()
                    return ProviderError(error)
                return bad()
            with self.subTest(error):
                agent, model, _fb = self.make(rule)
                res = self.run_agent(agent, "what does a.txt say?")
                self.assertEqual((res.status, model.n), ("canceled", 4 if last else 1), res.final)

    def test_a_format_a_person_chose_for_this_run_is_kept(self):
        self.LADDER = {**self.LADDER, "format_pinned": True}
        agent, _model, _fb = self.make(lambda text, messages, n: bad())
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.status, "parse_failed")
        self.assertEqual(self.modes(), [])
        self.assertEqual(self.rungs(), ["research", "ask_user"])

    def test_private_mode_and_switched_off_research_make_no_search(self):
        for private in (True, False):
            self.events.clear()
            agent, _model, _fb = self.make(lambda text, messages, n: bad(), private=private, research=private)
            res = self.run_agent(agent, "what does a.txt say?")
            self.assertEqual(self.searches, [])
            self.assertIn("research", self.rungs("skipped"))
            self.assertIn("Skipped", res.final)

    def test_an_unattended_run_skips_the_question(self):
        for name in ("unattended", "is_job"):
            self.events.clear()
            agent, _model, _fb = self.make(lambda text, messages, n: bad())
            setattr(agent, name, True)
            res = self.run_agent(agent, "what does a.txt say?")
            self.assertEqual(res.status, "parse_failed")
            self.assertNotIn("ask_user", self.rungs())
            self.assertIn("ask_user", self.rungs("skipped"))

    def test_the_step_limit_holds(self):
        agent, model, _fb = self.make(lambda text, messages, n: bad(), max_steps=6)
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.status, "parse_failed")
        self.assertLessEqual(res.steps, 6)
        self.assertEqual(self.rungs(), ["switch_mode"])

    def test_a_used_up_daily_limit_holds(self):
        agent, _model, fb = self.make(lambda text, messages, n: bad(), answers=["Keep it short."])
        agent.provider.cfg = dataclasses.replace(agent.provider.cfg, daily_cap=0)
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(fb.calls, [])
        self.assertIn("your limit for today is used up", str(self.events))
        self.assertEqual(res.status, "parse_failed")

    def test_a_canceled_run_stops_at_once(self):
        agent, model, _fb = self.make(lambda text, messages, n: bad())
        spec = agent.executor.toolbox.specs["web_search"]

        def stop(args):
            agent.cancel()
            return "no results"
        agent.executor.toolbox.specs["web_search"] = dataclasses.replace(spec, func=stop)
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual(res.status, "canceled")
        self.assertEqual(model.n, 4)  # three bad ones and the try in the other format; nothing after the cancel

    def test_a_locked_ladder_gives_no_help(self):
        agent, _model, _fb = self.make(None)

        def rule(text, messages, n):
            agent.ladder.locked = True
            return bad()
        agent.provider.rule = rule
        res = self.run_agent(agent, "what does a.txt say?")
        self.assertEqual((res.status, self.rungs()), ("parse_failed", []))

    def test_a_resumed_run_keeps_what_the_task_used_of_the_fallback_model(self):
        """The ladders start the wrapper's limits over too, so the carried counts have to come after them."""
        for counts, cards in (((RUN_MAX_HINTS, RUN_MAX_STEPS), 1), (None, 0)):  # a resumed run, a new task
            agent, _model, _fb = self.make(lambda text, messages, n: say("It says hello."), answers=["unused"])
            agent.help_counts, agent.card_timeouts = counts, cards
            self.run_agent(agent, "what does a.txt say?")
            self.assertEqual((agent.task_help_counts(), agent.task_card_timeouts()), (counts or (0, 0), cards))
            answer = agent.provider.ask_for_help({"question": "which way?"})
            self.assertEqual(answer == LIMIT_WORDS, counts is not None, answer)

    def test_an_agent_without_a_ladder_ends_as_before(self):
        from .gate_helpers import ScriptProvider
        agent = self.agent(ScriptProvider(bad(), bad(), bad()))
        res = agent.run("what does a.txt say?")
        self.assertEqual(res.status, "parse_failed")
        self.assertIn("model produced 3 malformed tool calls in a row", res.final)


class LadderTests(unittest.TestCase):
    def test_the_order_is_fixed_and_there_is_no_step_by_the_fallback_model(self):
        self.assertEqual(REPLY_RUNGS, ("switch_mode", "research", "escalate", "handback", "ask_user"))
        self.assertNotIn("handoff", Ladder(LadderConfig(), replies=True).rungs)
        self.assertEqual(Ladder(LadderConfig()).rungs, ladder.RUNGS)

    def test_a_run_already_in_the_other_format_starts_with_the_search(self):
        lad = Ladder(LadderConfig(research=True), replies=True)
        out = lad.on_lost_reply(5, "goal", "step", switched=True)
        self.assertEqual(out.rungs, ("research",))
        self.assertIn("Switching tool mode", lad.tried_lines())

    def test_the_steps_follow_without_a_wait(self):
        lad = Ladder(LadderConfig(research=True), replies=True)
        self.assertEqual([lad.on_lost_reply(5 + i, "goal", "step").rungs for i in range(3)], [("switch_mode",), ("research",), ("ask_user",)])
        self.assertEqual(lad.on_lost_reply(9, "goal", "step").kind, "exhausted")


if __name__ == "__main__":
    threading.stack_size(0)
    unittest.main()
