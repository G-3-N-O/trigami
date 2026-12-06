"""M2.5b: cache-stable prompts, quant health, stuck ladder. Stub server only; no real endpoint."""

import json
import unittest
from pathlib import Path

import httpx

from trigami.health import QuantHealth, static_warnings
from trigami.ladder import ESCALATION_LABEL, EscalationResult, Ladder, LadderConfig, NullEscalator
from trigami.providers import ollama as ollama_mod
from trigami.providers import openai_compat
from trigami.tools import Toolbox
from trigami.track import SUMMARY_LABEL
from trigami import textmode
from trigami.tuning import ProbeResult, build_tuning, probe_llamacpp
from trigami.registry import ModelEntry

from .stub_server import OPENAI_PATH, oa_text
from .test_track import ANCHOR_MARK, TrackBase, call

PKG = Path(__file__).resolve().parent.parent / "trigami"


def plan_set(mode, steps="one\ntwo"):
    return call(mode, 0, "plan", {"action": "set", "steps": steps})


def reads(mode, names, start=1):
    # build 57: files that exist earn orientation credit against the stall clock, so these reads are of files that are not there
    return [call(mode, i, "read_file", {"path": f"gone-{n}.txt"}) for i, n in enumerate(names, start)]


class RecordingEscalator:
    def __init__(self, text="try reading the config first"):
        self.text, self.requests = text, []

    def escalate(self, request):
        self.requests.append(request)
        return EscalationResult(self.text)


# ---- 1. cache-friendly prompts -----------------------------------------------------

class PrefixStabilityTests(TrackBase):
    def run_script(self, mode):
        self.stub.script.clear()
        self.stub.requests.clear()
        self.events.clear()
        self.stub.queue(OPENAI_PATH, plan_set(mode), *reads(mode, "bcdef"), oa_text("all done"))
        res = self.agent(mode).run("read some files")
        self.assertEqual(res.status, "done")
        return [r["body"] for r in self.stub.requests]

    def test_request_k_plus_1_starts_with_request_k_minus_its_last_message(self):
        for mode in ("native", "text"):
            with self.subTest(mode=mode):
                bodies = self.run_script(mode)
                self.assertGreaterEqual(len(bodies), 6)
                for a, b in zip(bodies, bodies[1:]):
                    ma, mb = a["messages"], b["messages"]
                    self.assertEqual(mb[:len(ma)], ma)  # build 43: the whole previous request, notes included
                    self.assertEqual(a.get("tools"), b.get("tools"))  # same list, same order, every time
                    self.assertEqual(ma[0], mb[0])  # the system prompt never changes

    def test_volatile_text_only_in_the_last_message(self):
        for mode in ("native", "text"):
            with self.subTest(mode=mode):
                for body in self.run_script(mode):
                    msgs = body["messages"]
                    # Build 43: a note once sent stays as it was (see the prefix test); the step counter is never in one.
                    for m in msgs:
                        self.assertNotIn("Model call 1 of", str(m.get("content")))
                    self.assertNotIn(ANCHOR_MARK, msgs[0]["content"])
                    self.assertNotIn("Model call", msgs[0]["content"])

    def test_tool_list_is_sorted_and_independent_of_registration_order(self):
        tb = Toolbox(self.root, trust_env=False)
        names = [s["function"]["name"] if "function" in s else s["name"] for s in tb.schemas()]
        self.assertEqual(names, sorted(names))
        before_native, before_text = json.dumps(tb.schemas()), textmode.system_prompt(tb)
        tb.specs = dict(reversed(list(tb.specs.items())))
        self.assertEqual(json.dumps(tb.schemas()), before_native)
        self.assertEqual(textmode.system_prompt(tb), before_text)

    def test_second_run_on_same_toolbox_sends_the_same_prefix(self):
        agent = self.agent("native")
        self.stub.queue(OPENAI_PATH, oa_text("a"), oa_text("b"))
        agent.run("x")
        agent.run("x")
        first, second = (r["body"] for r in self.stub.requests)
        self.assertEqual(first["tools"], second["tools"])
        self.assertEqual(first["messages"], second["messages"])

    def test_cache_event_native_reprocesses_nothing_text_mode_reprocesses_the_merged_message(self):
        native = self.run_script("native")
        k = self.kinds("cache")
        self.assertTrue(k and all(e["reprocessed_tokens_est"] == 0 and e["tools_stable"] for e in k))
        self.events.clear()
        self.run_script("text")
        k = self.kinds("cache")
        # Build 43: the notes are kept and sent again unchanged, so text mode reprocesses nothing either.
        self.assertTrue(all(e["reprocessed_tokens_est"] == 0 and e["diverged_at"] is None for e in k))
        self.assertTrue(all(e["prefix_messages"] >= 2 for e in k))
        self.assertGreater(len(native), 0)

    def test_cache_stats_accumulate_on_the_agent(self):
        agent = self.agent("text")
        self.stub.queue(OPENAI_PATH, *reads("text", "bcd"), oa_text("fin"))
        agent.run("x")
        st = agent.cache_stats
        self.assertEqual(st["calls"], 3)
        self.assertEqual(st["reprocessed_tokens"], 0)
        self.assertGreater(st["prefix_tokens"], 0)


class TimingTests(TrackBase):
    def test_llamacpp_timings_and_cached_tokens(self):
        data = {"choices": [{"message": {"role": "assistant", "content": "hi"}}],
                "usage": {"prompt_tokens": 900},
                "timings": {"prompt_n": 100, "prompt_ms": 250.0, "cache_n": 800,
                            "predicted_n": 20, "predicted_ms": 500.0}}
        turn = openai_compat._parse(data)
        self.assertEqual(turn.timings, {"prompt_tokens": 100.0, "prefill_ms": 250.0, "cached_tokens": 800.0,
                                        "completion_tokens": 20.0, "decode_ms": 500.0})

    def test_openai_cached_tokens_detail_and_nothing_reported(self):
        data = {"choices": [{"message": {"content": "x"}}],
                "usage": {"prompt_tokens": 50, "prompt_tokens_details": {"cached_tokens": 40}}}
        self.assertEqual(openai_compat._parse(data).timings, {"cached_tokens": 40.0})
        self.assertIsNone(openai_compat._parse({"choices": [{"message": {"content": "x"}}]}).timings)

    def test_ollama_durations_are_nanoseconds(self):
        data = {"message": {"content": "hi"}, "prompt_eval_count": 30, "prompt_eval_duration": 300_000_000,
                "eval_count": 10, "eval_duration": 1_000_000_000, "load_duration": 2_000_000}
        turn = ollama_mod._parse(data)
        self.assertEqual(turn.prompt_tokens, 30)
        self.assertEqual(turn.timings["prefill_ms"], 300.0)
        self.assertEqual(turn.timings["decode_ms"], 1000.0)
        self.assertEqual(turn.timings["load_ms"], 2.0)
        self.assertNotIn("cached_tokens", turn.timings)  # Ollama does not report it

    def test_agent_emits_timing_event(self):
        resp = oa_text("hi")
        resp["timings"] = {"prompt_n": 200, "prompt_ms": 100.0, "cache_n": 50, "predicted_n": 10, "predicted_ms": 200.0}
        self.stub.queue(OPENAI_PATH, resp)
        self.agent("native").run("x")
        t = self.kinds("timing")[0]
        self.assertEqual((t["prefill_tok_s"], t["decode_tok_s"], t["cached_tokens"]), (2000.0, 50.0, 50.0))


# ---- 2. quant health ------------------------------------------------------------------

class QuantHealthTests(unittest.TestCase):
    def make(self, **kw):
        self.events = []
        return QuantHealth(lambda k, d: self.events.append((k, d)), **kw)

    def warnings(self):
        return [d for k, d in self.events if k == "quant_health"]

    def test_no_warning_below_min_sample_even_at_100_percent_bad(self):
        h = self.make()
        for _ in range(h.min_sample - 1):
            h.record("unknown_tool")
            h.check()
        self.assertEqual(self.warnings(), [])
        h.record("unknown_tool")
        self.assertTrue(h.check())
        self.assertEqual(len(self.warnings()), 1)

    def test_thresholds_per_rate(self):
        for kind, bad, ok in (("unknown_tool", 3, 7), ("malformed", 3, 7)):
            with self.subTest(kind=kind):
                h = self.make()
                for _ in range(ok):
                    h.record("ok")
                for _ in range(bad - 1):
                    h.record(kind)
                self.assertFalse(h.check())  # 2 of 9 and short of the sample: quiet
                h.record(kind)
                self.assertTrue(h.check())  # 3 of 10 reaches the threshold
        h = self.make()
        for i in range(10):
            h.record("ok", repeat=i < 4)  # 40% repeats
        self.assertTrue(h.check())
        self.assertEqual(self.warnings()[0]["over"], ["repeat"])

    def test_healthy_rates_never_warn(self):
        h = self.make()
        for i in range(50):
            h.record("unknown_tool" if i == 0 else "ok")
            h.check()
        self.assertEqual(self.warnings(), [])

    def test_warns_once_per_session(self):
        h = self.make()
        for _ in range(40):
            h.record("malformed")
            h.check()
        self.assertEqual(len(self.warnings()), 1)
        self.assertEqual([k for k, _ in self.events].count("warning"), 1)

    def test_snapshot_event_every_check(self):
        h = self.make()
        h.record("ok")
        h.check()
        k, d = self.events[0]
        self.assertEqual((k, d["attempts"], d["warned"]), ("health", 1, False))

    def test_server_reports_low_bit_weights_and_q4_kv_cache(self):
        self.assertEqual(static_warnings("Q4_K_M", "q8_0"), [])
        self.assertEqual(static_warnings("", ""), [])  # nothing reported: nothing said
        self.assertEqual(static_warnings("F16", "f16"), [])
        self.assertEqual(len(static_warnings("Q2_K", "")), 1)
        self.assertEqual(len(static_warnings("IQ3_XS", "")), 1)
        self.assertEqual(len(static_warnings("", "q4_0")), 1)
        self.assertEqual(len(static_warnings("", "iq4_nl")), 1)
        self.assertEqual(len(static_warnings("Q3_K_S", "q4_1")), 2)
        h = self.make()
        self.assertEqual(len(h.report_static("Q2_K", "q4_0")), 2)
        self.assertEqual(h.report_static("Q2_K", "q4_0"), [])  # once per session
        self.assertTrue(all(d["kind"] == "server" for d in self.warnings()))

    def test_quant_and_kv_reported_by_probes(self):
        e = ModelEntry("m", "http://127.0.0.1:1/v1", model="m")
        t = build_tuning(e, ProbeResult(engine="ollama", quant="Q2_K"))
        self.assertEqual((t.quant, t.kv_cache), ("Q2_K", ""))
        self.assertEqual(build_tuning(e, None).quant, "")

    def test_llamacpp_props_quant_from_path_and_kv_only_when_stated(self):
        from .stub_server import StubServer
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        gen = {"n_ctx": 4096, "params": {"cache_type_k": "q4_0"}}
        stub.get_json["/props"] = {"default_generation_settings": gen, "model_path": "/m/Llama-IQ2_XS.gguf"}
        with httpx.Client() as c:
            r = probe_llamacpp(c, stub.url, {})
            self.assertEqual((r.quant, r.kv_cache), ("IQ2_XS", "q4_0"))
            stub.get_json["/props"] = {"default_generation_settings": {"n_ctx": 4096}, "model_path": "x.gguf"}
            r = probe_llamacpp(c, stub.url, {})
            self.assertEqual((r.quant, r.kv_cache), ("", ""))


class QuantHealthAgentTests(TrackBase):
    def test_unknown_tool_rate_warns_once_and_nothing_else_changes(self):
        for mode in ("native", "text"):
            with self.subTest(mode=mode):
                self.stub.script.clear()
                self.events.clear()
                bogus = [call(mode, i, f"nope_{i}", {}) for i in range(12)]
                self.stub.queue(OPENAI_PATH, *bogus, oa_text("giving up"))
                agent = self.agent(mode, max_parse_retries=50, max_steps=30)
                res = agent.run("x")
                self.assertEqual(res.status, "done")
                self.assertEqual(len(self.kinds("quant_health")), 1)
                self.assertEqual(self.kinds("quant_health")[0]["over"], ["unknown_tool"])
                self.assertEqual(agent.health.counts["unknown_tool"], 12)
                # still the same rules: a write is still gated afterward
                self.assertEqual(len(self.confirms), 0)

    def test_server_report_warns_at_first_run_only(self):
        self.stub.queue(OPENAI_PATH, oa_text("a"), oa_text("b"))
        agent = self.agent("native", server_quant="Q2_K", server_kv_cache="q4_0")
        agent.run("x")
        agent.run("x")
        self.assertEqual(len(self.kinds("quant_health")), 2)  # one per finding, not per run

    def test_health_is_per_session_not_per_run(self):
        agent = self.agent("native", max_parse_retries=50)
        self.stub.queue(OPENAI_PATH, *[call("native", i, f"nope_{i}", {}) for i in range(6)], oa_text("a"),
                        *[call("native", i, f"nada_{i}", {}) for i in range(6)], oa_text("b"))
        agent.run("x")
        self.assertEqual(self.kinds("quant_health"), [])  # 6 of 6 is under the minimum sample
        agent.run("y")
        self.assertEqual(len(self.kinds("quant_health")), 1)  # 12 attempts across the session

    def test_policy_modules_cannot_see_health_or_ladder(self):
        for name in ("policy.py", "executor.py", "guard.py"):
            src = (PKG / name).read_text(encoding="utf-8")
            self.assertNotIn("health", src.lower(), name)
            self.assertNotIn("ladder", src.lower(), name)


# ---- 3. stuck ladder ------------------------------------------------------------------

class LadderBase(TrackBase):
    def ladder_events(self, status=None):
        out = [d for k, d in self.events if k == "ladder"]
        return [d for d in out if status is None or d["status"] == status]

    def fired(self):
        return [d["rung"] for d in self.ladder_events("fired")]


class LadderTests(LadderBase):
    def test_rungs_fire_in_order_once_each_then_the_run_stops(self):
        """Build 86: the default is two full rounds (see the escalation test); this one pins one pass with LadderConfig(rounds=1), the old rule."""
        # steps: plan 1; stall from step 4: reanchor@4, split@7, switch@10 (each costs one step)
        self.stub.queue(
            OPENAI_PATH,
            plan_set("native"), *reads("native", "bcdefgh"),
            oa_text("Summary: read files b to i, nothing finished."),  # the summary call for the switch
            *reads("text", "jklmnopqrst"), oa_text("unused"),
        )
        agent = self.agent("native", stall_steps=3, max_steps=30, ladder=LadderConfig(rounds=1))
        res = agent.run("get it done")
        self.assertEqual(res.status, "stall")
        self.assertEqual(self.fired(), ["reanchor", "split", "switch_mode", "ask_user"])
        self.assertEqual([d["rung"] for d in self.ladder_events("skipped")], ["wisdom", "research", "escalate", "handback", "handoff"])
        self.assertEqual(len(self.fired()), len(set(self.fired())))
        loops = [e["action"] for e in self.kinds("loop")]
        self.assertEqual(loops, ["ladder", "ladder", "ladder", "ladder", "stop"])

    def test_ladder_nudges_carry_the_next_step_and_the_split_request(self):
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefgh"), oa_text("sum"),
                        *reads("text", "jkl"))
        self.agent("native", stall_steps=3, max_steps=30, ladder=LadderConfig()).run("g")
        bodies = [r["body"] for r in self.stub.requests]
        self.assertIn("next unfinished step is: one", bodies[4]["messages"][-1]["content"])
        self.assertIn("try a different approach", bodies[6]["messages"][-1]["content"])

    def test_budget_accounting_each_rung_costs_one_step(self):
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefghijklmnop"))
        res = self.agent("native", stall_steps=3, max_steps=8, ladder=LadderConfig(extend_budget=False)).run("g")
        # steps 1-4, rung (step 5 spent), 6-7, rung (step 8 spent): 6 model calls, the budget is gone
        self.assertEqual(res.status, "budget")
        self.assertEqual(len(self.stub.requests), 6)
        self.stub.requests.clear()
        self.stub.script.clear()
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefghijklmnop"))
        res = self.agent("native", stall_steps=50, max_steps=8).run("g")  # no ladder, no stall: 8 plain calls
        self.assertEqual((res.status, len(self.stub.requests)), ("budget", 8))

    def test_episode_resets_on_progress_and_rungs_start_over(self):
        mode = "native"
        self.stub.queue(
            OPENAI_PATH, plan_set(mode, "one\ntwo\nthree"), *reads(mode, "bcd"),  # reanchor @4
            call(mode, 9, "plan", {"action": "done", "step": 1}),  # progress @6 ends episode 1
            *reads(mode, "efg"),  # stall again: reanchor fires again, in episode 2
            oa_text("done"),
        )
        res = self.agent(mode, stall_steps=3, max_steps=30, ladder=LadderConfig()).run("g")
        self.assertEqual(res.status, "done")
        fired = self.ladder_events("fired")
        self.assertEqual([(d["rung"], d["episode"]) for d in fired], [("reanchor", 1), ("reanchor", 2)])

    def test_progress_mid_ladder_stops_it_climbing(self):
        mode = "native"
        self.stub.queue(
            OPENAI_PATH, plan_set(mode, "one\ntwo"), *reads(mode, "bcd"),  # reanchor @4
            call(mode, 9, "plan", {"action": "done", "step": 1}),
            call(mode, 10, "plan", {"action": "done", "step": 2}),
            oa_text("finished"),
        )
        res = self.agent(mode, stall_steps=3, max_steps=30, ladder=LadderConfig()).run("g")
        self.assertEqual(res.status, "done")
        self.assertEqual(self.fired(), ["reanchor"])

    def test_mode_switch_native_to_text_keeps_a_valid_text_history(self):
        """Build 86: one round (rounds=1) so the script covers one switch; the history rules it protects are unchanged."""
        confirm_call = call("text", 50, "write_file", {"path": ".hid/a.txt", "content": "changed"})
        self.stub.queue(
            OPENAI_PATH, plan_set("native"), *reads("native", "bcdefgh"),
            oa_text("Summary: read b to i."),
            confirm_call, *reads("text", "jkl"),
        )
        agent = self.agent("native", stall_steps=3, max_steps=30, ladder=LadderConfig(rounds=1))
        res = agent.run("get it done")
        bodies = [r["body"] for r in self.stub.requests]
        self.assertIn("tools", bodies[0])
        summary_req, after = bodies[8], bodies[9]
        self.assertNotIn("tools", summary_req)
        self.assertNotIn("tools", after)  # text mode sends no tools parameter
        msgs = after["messages"]
        self.assertEqual([m["role"] for m in msgs][:2], ["system", "user"])
        self.assertTrue(all(m["role"] in ("system", "user", "assistant") for m in msgs))  # no role:tool
        self.assertFalse(any(m.get("tool_calls") for m in msgs))
        self.assertIn("Available tools:", msgs[0]["content"])
        self.assertTrue(msgs[1]["content"].startswith("get it done"))
        self.assertIn(SUMMARY_LABEL, msgs[1]["content"])
        self.assertIn("Summary: read b to i.", msgs[1]["content"])
        self.assertIn("now uses text tool calls", msgs[-1]["content"])
        self.assertEqual(self.kinds("tool_mode")[0]["to"], "text")
        self.assertEqual(agent.tool_mode, "text")
        # same gate in the new mode: the write still needed a confirm and was declined
        self.assertEqual(len(self.confirms), 1)
        self.assertEqual((self.root / "a.txt").read_text(), "hello from a")
        # roles strictly alternate after the system message in every later request
        for b in bodies[9:]:
            roles = [m["role"] for m in b["messages"]][1:]
            self.assertEqual(roles[0], "user")
            self.assertTrue(all(x != y for x, y in zip(roles, roles[1:])))
        self.assertEqual(res.status, "stall")

    def test_mode_switch_text_to_native_keeps_a_valid_native_history(self):
        """Build 86: one round (rounds=1) so the script covers one switch; the history rules it protects are unchanged."""
        self.stub.queue(
            OPENAI_PATH, plan_set("text"), *reads("text", "bcdefgh"),
            oa_text("Summary: read b to i."),
            call("native", 50, "write_file", {"path": ".hid/a.txt", "content": "changed"}), *reads("native", "jkl"),
        )
        agent = self.agent("text", stall_steps=3, max_steps=30, ladder=LadderConfig(rounds=1))
        res = agent.run("get it done")
        bodies = [r["body"] for r in self.stub.requests]
        self.assertNotIn("tools", bodies[0])
        after = bodies[9]
        self.assertIn("tools", after)
        msgs = after["messages"]
        self.assertEqual(msgs[0]["role"], "system")
        self.assertNotIn("Available tools:", msgs[0]["content"])
        self.assertNotIn("<tool_result>", json.dumps(msgs[:-1]))  # no text-mode results carried over
        self.assertEqual(self.kinds("tool_mode")[0]["to"], "native")
        # native pairs hold after the switch: every tool_calls message has its results
        self.assert_paired(bodies[-1]["messages"])
        self.assertEqual(len(self.confirms), 1)
        self.assertEqual(res.status, "stall")

    def test_mode_switch_lasts_one_run(self):
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefgh"), oa_text("sum"),
                        *reads("text", "jkl"), oa_text("fine"))
        agent = self.agent("native", stall_steps=3, max_steps=30, ladder=LadderConfig())
        agent.run("g")
        self.assertEqual(agent.tool_mode, "text")
        agent.run("again")
        self.assertIn("tools", self.stub.requests[-1]["body"])  # back to native for the next run

    def test_switch_is_skipped_when_the_mode_was_pinned(self):
        """Build 86: two rounds now, so the pass repeats; the switch is skipped in both."""
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefghijklmnopqrstuvwxyz"))
        res = self.agent("native", stall_steps=3, max_steps=40,
                         ladder=LadderConfig(can_switch_mode=False)).run("g")
        self.assertEqual(res.status, "stall")
        self.assertEqual(self.fired(), ["reanchor", "split", "reanchor", "split", "ask_user"])
        self.assertNotIn("switch_mode", self.fired())
        self.assertEqual(self.kinds("tool_mode"), [])
        self.assertTrue(all("tools" in r["body"] for r in self.stub.requests))

    def test_escalation_off_by_default_even_with_an_escalator(self):
        esc = RecordingEscalator()
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefghijklmnop"))
        self.agent("native", stall_steps=3, max_steps=30, escalator=esc,
                   ladder=LadderConfig(can_switch_mode=False)).run("g")
        self.assertEqual(esc.requests, [])
        self.assertNotIn("escalate", self.fired())

    def test_default_escalator_is_a_no_op(self):
        self.assertIsNone(NullEscalator().escalate(None))
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefghijklmnop"))
        res = self.agent("native", stall_steps=3, max_steps=30,
                         ladder=LadderConfig(can_switch_mode=False, escalation=True)).run("g")
        self.assertEqual(res.status, "stall")
        self.assertNotIn("escalate", self.fired())

    def test_escalation_sends_only_the_sub_problem_and_hands_back_labeled(self):
        esc = RecordingEscalator("check the config file")
        self.stub.queue(OPENAI_PATH, plan_set("native", "fix the parser\nship it"),
                        *reads("native", "bcdefghijklmnopqrstuvwxyz"))
        res = self.agent("native", stall_steps=3, max_steps=40, escalator=esc,
                         ladder=LadderConfig(can_switch_mode=False, escalation=True)).run("fix everything")
        # Build 86: two rounds, each with its own hint (help is per round, not per run); only the sub-problem goes each time
        self.assertEqual(self.fired(), ["reanchor", "escalate", "handback", "split", "reanchor", "escalate", "handback", "split", "ask_user"])
        self.assertEqual(len(esc.requests), 2)
        req = esc.requests[0]
        self.assertEqual(req.sub_problem, "fix the parser")
        self.assertEqual(req.goal, "fix everything")
        self.assertEqual(res.status, "stall")
        advice_req = [r["body"]["messages"] for r in self.stub.requests if ESCALATION_LABEL in str(r["body"]["messages"][-1])]
        self.assertEqual(len(advice_req), 2)
        self.assertNotIn("check the config file", advice_req[0][0]["content"])  # never the system message
        self.assertIn("check the config file", advice_req[0][-1]["content"])
        self.assertEqual(self.confirms, [])

    def test_escalator_that_raises_is_skipped(self):
        class Boom:
            def escalate(self, r):
                raise RuntimeError("down")
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefghijklmnop"))
        res = self.agent("native", stall_steps=3, max_steps=30, escalator=Boom(),
                         ladder=LadderConfig(can_switch_mode=False, escalation=True)).run("g")
        self.assertEqual(res.status, "stall")
        self.assertNotIn("escalate", self.fired())

    def test_wait_between_rungs(self):
        lad = Ladder(LadderConfig(wait_steps=3))
        self.assertEqual(lad.on_stall(4, 3, "g", "s").kind, "act")
        self.assertEqual(lad.on_stall(5, 4, "g", "s").kind, "wait")
        self.assertEqual(lad.on_stall(6, 5, "g", "s").kind, "wait")
        self.assertEqual(lad.on_stall(7, 6, "g", "s").kind, "act")
        lad.reset()
        self.assertEqual(lad.on_stall(8, 3, "g", "s").rungs, ("reanchor",))


class NeverClimbOnRefusedRepeatTests(LadderBase):
    def setUp(self):
        super().setUp()
        self.esc = RecordingEscalator()

    def agent_with_ladder(self, mode="native", **kw):
        return self.agent(mode, stall_steps=3, max_steps=20, escalator=self.esc,
                          ladder=LadderConfig(escalation=True), **kw)

    def test_denied_repeat_ends_the_run_without_ladder_or_escalation(self):
        for mode in ("native", "text"):
            with self.subTest(mode=mode):
                self.stub.script.clear()
                self.stub.requests.clear()
                self.events.clear()
                bad = {"path": "../../etc/passwd"}
                self.stub.queue(OPENAI_PATH, plan_set(mode),
                                *[call(mode, i, "read_file", bad) for i in range(1, 12)])
                res = self.agent_with_ladder(mode).run("x")
                self.assertEqual(res.status, "loop")
                self.assertEqual(self.ladder_events("fired"), [])
                self.assertEqual(self.kinds("tool_mode"), [])
                self.assertEqual(self.esc.requests, [])
                self.assertEqual(len(self.stub.requests), 3)  # plan, denied, the denied repeat: stop

    def test_repeated_failing_write_gets_the_help_steps_before_the_run_stops(self):
        # Build 69 (A11): a call that fails the same way again and again is not a refusal. It gets the when-stuck steps
        # (including the fallback hint) first and only then ends the run. The file stays as it was.
        w = {"path": "a.txt", "content": "changed"}
        self.stub.queue(OPENAI_PATH, plan_set("native"), *[call("native", i, "write_file", w) for i in range(1, 40)])
        res = self.agent_with_ladder().run("x")
        self.assertIn(res.status, ("loop", "stall"))
        self.assertIn("reanchor", self.fired())
        self.assertEqual((self.root / "a.txt").read_text(), "hello from a")

    def test_the_repeat_itself_ends_the_run_at_once(self):
        bad = {"path": "../../etc/passwd"}
        self.stub.queue(OPENAI_PATH, plan_set("native"),
                        call("native", 1, "read_file", bad), call("native", 2, "read_file", bad),  # the repeat
                        *reads("native", "bcdefghijklmnop", 3))
        res = self.agent_with_ladder().run("x")
        self.assertEqual(res.status, "loop")  # ended at the repeat: no nudge, no more calls
        self.assertEqual(len(self.stub.requests), 3)
        self.assertEqual([e["action"] for e in self.kinds("loop")], ["stop"])
        self.assertEqual(self.ladder_events("fired"), [])
        self.assertEqual(self.esc.requests, [])
        self.assertTrue(any(d["status"] == "locked" for d in self.ladder_events()))

    def test_the_lock_is_per_run(self):
        # the lock is per run: a clean run after a refused one climbs normally again
        bad = {"path": "../../etc/passwd"}
        agent = self.agent_with_ladder()
        self.stub.queue(OPENAI_PATH, *[call("native", i, "read_file", bad) for i in range(6)])
        self.assertEqual(agent.run("x").status, "loop")
        self.stub.script.clear()
        self.stub.queue(OPENAI_PATH, plan_set("native"), *reads("native", "bcdefg"))
        agent.run("y")
        self.assertIn("reanchor", self.fired())

    def test_denied_calls_get_the_same_verdict_in_both_modes_and_after_a_switch(self):
        w = {"path": ".hid/a.txt", "content": "x"}
        for mode in ("native", "text"):
            self.stub.script.clear()
            self.stub.queue(OPENAI_PATH, call(mode, 1, "write_file", w), oa_text("ok"))
            self.agent(mode).run("x")
        self.assertEqual(len(self.confirms), 2)  # identical gate for either mode; health/ladder absent


if __name__ == "__main__":
    unittest.main()
