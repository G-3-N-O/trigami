"""The job package (build 27 piece 3): packet, planner, git checkpoints and the milestone loop.

Fake `run_once` and `run_test` functions stand in for the agent; the git repository is a real temporary one (these
tests skip with a reason when git is not installed). Nothing here talks to a model or the network."""

import contextlib
import json
import tempfile
import unittest
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami.job import gitops
from trigami.job import packet as pk
from trigami.job import planner as pl
from trigami.job.headless import EventTally, apply_base, pack_base
from trigami.job.loop import JobLoop, judge_shell, plan_counts
from trigami.registry import ModelEntry

GIT = gitops.find_git()
needs_git = unittest.skipUnless(GIT, "git is not installed on this computer")


def done_summary(steps=3, base=None, review="pass", final="All done.", plan=None):
    return {"status": "done", "final": final, "steps": steps, "review": review, "base": base,
            "plan": plan if plan is not None else [{"text": "build it", "done": True}]}


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.ws = self.dir / "ws"
        self.ws.mkdir()


# ---- packet ----------------------------------------------------------------------------------------------------
class PacketTests(Tmp):
    def test_round_trip_and_clamps(self):
        p = pk.Packet(goal="build a thing", model="stub", caps=pk.clean_caps({"tries": 99, "max_milestones": "x", "bogus": 1}))
        p.milestones = [pk.new_milestone("One", "do one", "echo hi")]
        p.planner = {"entry": "e", "model": "m", "local": True, "kind": "local"}
        pk.save(self.ws, p)
        q = pk.load(self.ws)
        self.assertEqual(pk.Packet.from_dict({"goal": "  padded  "}).goal, "padded")
        self.assertEqual(q.caps["tries"], 10)  # clamped
        self.assertEqual(q.caps["max_milestones"], 12)  # not a number: the default
        self.assertNotIn("bogus", q.caps)
        self.assertEqual(q.milestones[0]["title"], "One")
        self.assertEqual(q.to_dict(), p.to_dict())
        self.assertFalse(list((self.ws / ".trigami").glob(".job-*")), "no temp file is left behind")

    def test_missing_and_damaged_files(self):
        self.assertIsNone(pk.load(self.ws))
        (self.ws / ".trigami").mkdir()
        (self.ws / ".trigami" / "JOB.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(pk.PacketError):
            pk.load(self.ws)
        (self.ws / ".trigami" / "JOB.json").write_text(json.dumps({"goal": ""}), encoding="utf-8")
        with self.assertRaises(pk.PacketError):
            pk.load(self.ws)

    def test_unknown_values_are_repaired_not_trusted(self):
        raw = {"goal": "g", "state": "weird", "milestones": [{"title": "t", "state": "nope", "tries": -4}, "junk", {"title": ""}],
               "spent": {"steps": -1, "minutes": "x"}}
        p = pk.Packet.from_dict(raw)
        self.assertEqual(p.state, "stopped")
        self.assertEqual(len(p.milestones), 1)
        self.assertEqual((p.milestones[0]["state"], p.milestones[0]["tries"]), ("pending", 0))
        self.assertEqual(p.spent["steps"], 0)

    def test_a_stop_set_by_another_process_survives_a_save(self):
        p = pk.Packet(goal="g", state="running")
        pk.save(self.ws, p)
        self.assertTrue(pk.request_stop(self.ws))
        p.state = "running"
        pk.save(self.ws, p)  # the loop saves its own copy, which does not know about the flag
        self.assertTrue(pk.load(self.ws).stop_requested)
        p.stop_requested = False
        pk.save(self.ws, p, keep_stop=False)
        self.assertFalse(pk.load(self.ws).stop_requested)

    def test_request_stop_needs_a_live_job(self):
        self.assertFalse(pk.request_stop(self.ws))
        pk.save(self.ws, pk.Packet(goal="g", state="done"))
        self.assertFalse(pk.request_stop(self.ws))

    def test_current_and_snapshot(self):
        p = pk.Packet(goal="g")
        p.milestones = [pk.new_milestone("A", "a"), pk.new_milestone("B", "b")]
        p.milestones[0]["state"] = "passed"
        p.milestones[0]["commit"] = "abcdef1234567890"
        self.assertEqual(p.current(), 1)
        snap = p.snapshot()
        self.assertEqual(snap["current"], 1)
        self.assertEqual(snap["milestones"][0], {"title": "A", "state": "passed", "tries": 0, "commit": "abcdef123456"})
        self.assertNotIn("task", snap["milestones"][0])


# ---- planner -------------------------------------------------------------------------------------------------------
def entry(name="claude-api", model="claude-sonnet-5-5", hosted=True, key_env="ANTHROPIC_API_KEY", url="https://api.anthropic.com"):
    return ModelEntry(name=name, base_url=url, protocol="anthropic", model=model, api_key_env=key_env, hosted=hosted)


LOCAL = ModelEntry(name="local", base_url="http://127.0.0.1:11434/v1", model="qwen")


def signin_entry(terms_ok=True):
    """The `claude-code` preset: the user's own `claude` program."""
    return ModelEntry(name="claude-code", base_url="", protocol="claude-cli", model="default", terms_ok=terms_ok, timeout=300.0)


@contextlib.contextmanager
def signin_ready(program=("claude",), depth=0):
    """The world in which the sign-in gates pass: the `claude` program is on PATH and Trigami is not nested."""
    from trigami import nested
    with mock.patch("trigami.providers.cli.find_program", return_value=list(program) if program else None), \
            mock.patch.dict("os.environ", {nested.NESTED_ENV: str(depth)}):
        yield


def good(n=2):
    return json.dumps({"milestones": [{"title": f"M{i}", "task": f"do {i}", "test": f"python t{i}.py"} for i in range(1, n + 1)]})


class FakeProvider:
    def __init__(self, replies, tokens_in=1000, tokens_out=500):
        self.replies, self.calls, self.closed = list(replies), [], False
        self.tokens = (tokens_in, tokens_out)

    def chat(self, messages, tools):
        self.calls.append((messages, tools))
        text = self.replies.pop(0) if self.replies else ""
        if isinstance(text, Exception):
            raise text
        return SimpleNamespace(text=text, prompt_tokens=self.tokens[0], timings={"completion_tokens": self.tokens[1]})

    def close(self):
        self.closed = True


def planner_with(provider, e=None, caps=None, spent=None, notes=None):
    e = e or LOCAL
    choice = pl.Choice(e, pl.is_local(e), "why")
    made = []
    p = pl.Planner(choice, LOCAL, caps, spent, note=(notes.append if notes is not None else None),
                   make=lambda ent, trust_env=True: (made.append(ent), provider)[1])
    return p, made


class PlannerChoiceTests(unittest.TestCase):
    def test_hosted_planner_gets_the_configured_model_id(self):
        reg = {"claude-api": entry()}
        with mock.patch.object(ModelEntry, "api_key", return_value="k"):
            c = pl.choose(reg, LOCAL, {"job_planner": "api", "planner_model": "claude-api", "planner_model_id": "claude-haiku-5-5"},
                          private=False, cloud_allowed=True)
        self.assertFalse(c.local)
        self.assertEqual(c.kind, "api")
        self.assertEqual(c.entry.model, "claude-haiku-5-5")
        self.assertEqual(reg["claude-api"].model, "claude-sonnet-5-5", "the registry entry itself is not changed")
        self.assertIn("claude-haiku-5-5", c.why)

    def test_each_reason_falls_back_to_the_job_model(self):
        reg = {"claude-api": entry()}
        adv = {"job_planner": "api", "planner_model": "claude-api", "planner_model_id": "claude-haiku-5-5"}
        with mock.patch.object(ModelEntry, "api_key", return_value="k"):
            self.assertTrue(pl.choose(reg, LOCAL, adv, private=True, cloud_allowed=True).local)  # private mode
            c = pl.choose(reg, LOCAL, adv, private=False, cloud_allowed=False)  # worker without allow_cloud_models
            self.assertTrue(c.local)
            self.assertIn("not allowed", c.why)
        self.assertIn("no model named", pl.choose({}, LOCAL, adv, private=False, cloud_allowed=True).why)  # entry missing
        with mock.patch.object(ModelEntry, "api_key", return_value=""):
            c = pl.choose(reg, LOCAL, adv, private=False, cloud_allowed=True)  # key not set
            self.assertTrue(c.local)
            self.assertIn("not set", c.why)
        self.assertIs(c.entry, LOCAL)
        self.assertIn("local", c.why)

    def test_a_local_planner_entry_needs_no_key_and_no_permission(self):
        reg = {"claude-api": LOCAL}
        c = pl.choose(reg, entry(name="job"), {"job_planner": "api", "planner_model": "claude-api"}, private=False, cloud_allowed=False)
        self.assertTrue(c.local)

    def test_prices(self):
        self.assertEqual(pl.price_for(entry(model="claude-haiku-5-5")), (0.10, 0.50))
        self.assertEqual(pl.price_for(entry(model="claude-opus-9")), (4.0, 20.0), "the usage price table has an Opus row")
        self.assertEqual(pl.price_for(entry(model="mystery-9")), (2.0, 10.0), "a model no row names counts at the Sonnet price")
        self.assertEqual(pl.price_for(LOCAL), (0.0, 0.0))
        self.assertEqual(pl.price_for(signin_entry()), (0.0, 0.0), "a sign-in is not charged the other-hosted price")

    def test_default_settings_come_from_gui_json_or_the_defaults(self):
        from trigami.job.settings import planner_settings
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(planner_settings(d), {"job_planner": "local", "planner_model": "claude-api", "planner_model_id": "claude-haiku-5-5"})
            Path(d, "gui.json").write_text(json.dumps({"advanced": {"planner_model": "mine", "planner_model_id": "big-one"}}), encoding="utf-8")
            self.assertEqual(planner_settings(d), {"job_planner": "local", "planner_model": "mine", "planner_model_id": "big-one"},
                             "an old gui.json with only planner_model means local")
            Path(d, "gui.json").write_text(json.dumps({"advanced": {"job_planner": "signin"}}), encoding="utf-8")
            self.assertEqual(planner_settings(d)["job_planner"], "signin")
            Path(d, "gui.json").write_text("{broken", encoding="utf-8")
            self.assertEqual(planner_settings(d)["planner_model"], "claude-api")
            self.assertEqual(planner_settings(d)["job_planner"], "local")

    def test_local_is_the_default_and_never_looks_at_the_registry(self):
        reg = {"claude-api": entry(), "claude-code": signin_entry()}
        with mock.patch.object(ModelEntry, "api_key", return_value="k"):
            for adv in ({}, {"planner_model": "claude-api"}, {"job_planner": "local"}, {"job_planner": "bogus"}):
                c = pl.choose(reg, LOCAL, adv, private=False, cloud_allowed=True)
                self.assertEqual((c.kind, c.local, c.entry), ("local", True, LOCAL), adv)
        self.assertEqual(pl.Choice(LOCAL, True, "w").kind, "local")
        self.assertEqual(pl.Choice(entry(), False, "w").kind, "api")
        self.assertEqual(pl.Choice(signin_entry(), False, "w").kind, "signin")

    def test_signin_is_chosen_when_every_gate_passes(self):
        reg = {"claude-code": signin_entry(), "claude-api": entry()}
        with mock.patch.object(ModelEntry, "api_key", return_value=""), signin_ready():  # a sign-in needs no key
            c = pl.choose(reg, LOCAL, {"job_planner": "signin", "planner_model_id": "claude-haiku-5-5"}, private=False, cloud_allowed=True)
        self.assertEqual((c.kind, c.local, c.entry.name), ("signin", False, "claude-code"))
        self.assertEqual(c.entry.model, "default", "planner_model_id is not applied to the sign-in")
        self.assertIn("sign-in", c.why)
        self.assertEqual(pl.Planner(c, LOCAL).describe(), {"entry": "claude-code", "model": "default", "local": False, "kind": "signin"})

    def test_each_signin_gate_falls_back_to_the_job_model_with_its_reason(self):
        adv = {"job_planner": "signin"}
        good = {"claude-code": signin_entry()}
        cases = [
            ("private mode", good, dict(private=True, cloud_allowed=True), {}),
            ("not allowed", good, dict(private=False, cloud_allowed=False), {}),
            ("no Claude sign-in model named 'claude-code'", {}, dict(private=False, cloud_allowed=True), {}),
            ("no Claude sign-in model named", {"claude-code": entry(name="claude-code")}, dict(private=False, cloud_allowed=True), {}),
            ("accept the notice in Settings > Models first", {"claude-code": signin_entry(terms_ok=False)}, dict(private=False, cloud_allowed=True), {}),
            ("claude program was not found", good, dict(private=False, cloud_allowed=True), {"program": None}),
            ("started by Claude or Codex", good, dict(private=False, cloud_allowed=True), {"depth": 1}),
        ]
        for reason, reg, gates, env in cases:
            with signin_ready(**env):
                c = pl.choose(reg, LOCAL, adv, **gates)
            self.assertEqual((c.kind, c.local, c.entry), ("local", True, LOCAL), reason)
            self.assertIn(reason, c.why)

    def test_the_override_beats_the_setting(self):
        reg = {"claude-code": signin_entry(), "claude-api": entry()}
        with mock.patch.object(ModelEntry, "api_key", return_value="k"), signin_ready():
            gates = dict(private=False, cloud_allowed=True)
            self.assertEqual(pl.choose(reg, LOCAL, {"job_planner": "local"}, override="signin", **gates).kind, "signin")
            self.assertEqual(pl.choose(reg, LOCAL, {"job_planner": "signin"}, override="api", **gates).kind, "api")
            self.assertEqual(pl.choose(reg, LOCAL, {"job_planner": "api"}, override="local", **gates).kind, "local")
            self.assertEqual(pl.choose(reg, LOCAL, {"job_planner": "api"}, override=None, **gates).kind, "api")
            self.assertEqual(pl.choose(reg, LOCAL, {"job_planner": "api"}, override="junk", **gates).kind, "api")
            # the gates still apply to an override
            self.assertEqual(pl.choose(reg, LOCAL, {}, override="signin", private=True, cloud_allowed=True).kind, "local")
            self.assertEqual(pl.choose(reg, LOCAL, {}, override="api", private=False, cloud_allowed=False).kind, "local")


class PlannerReplyTests(unittest.TestCase):
    def test_a_think_block_before_the_json_is_ignored(self):
        for text in ("<think>maybe {\"x\": 1} or not</think>\n" + good(3), "<think>still thinking {"):
            p, _ = planner_with(FakeProvider([text, good(3)]))
            self.assertEqual([m["title"] for m in p.plan("a goal")], ["M1", "M2", "M3"])

    def test_a_local_planner_asks_for_low_reasoning_and_a_hosted_one_does_not(self):
        class Reasoning(FakeProvider):
            level = None

            def set_reasoning(self, level):
                self.level = level
        local = Reasoning([good(2)])
        p, _ = planner_with(local)
        p.plan("a goal")
        self.assertEqual(local.level, "low")
        hosted = Reasoning([good(2)])
        p, _ = planner_with(hosted, e=entry())
        p.plan("a goal")
        self.assertIsNone(hosted.level)

    def test_valid_plan_and_fenced_plan(self):
        for text in (good(3), "Here you go:\n```json\n" + good(3) + "\n```"):
            p, _ = planner_with(FakeProvider([text]))
            ms = p.plan("a goal")
            self.assertEqual([m["title"] for m in ms], ["M1", "M2", "M3"])
            self.assertTrue(all(m["state"] == "pending" and m["tries"] == 0 for m in ms))

    def test_validation_is_strict(self):
        def bad(**over):
            m = {"title": "T", "task": "t", "test": "echo hi"}
            m.update(over)
            return json.dumps({"milestones": [m, dict(m, title="U")]})
        cases = [bad(title="x" * 81), bad(task="x" * 1501), bad(test=""), bad(test="a\nb"), bad(test="x" * 301), bad(title=5),
                 json.dumps({"milestones": [{"title": "only one", "task": "t", "test": "x"}]}), "no json at all", '{"milestones": 4}']
        for text in cases:
            ms, problem = pl.parse_milestones(text, 2, 12)
            self.assertIsNone(ms, text[:60])
            self.assertTrue(problem)
        ms, _ = pl.parse_milestones(good(13), 2, 12)
        self.assertIsNone(ms, "more than the cap")

    def test_one_bad_reply_is_retried_with_the_problem_named(self):
        prov = FakeProvider(["nope", good(2)])
        p, _ = planner_with(prov)
        self.assertEqual(len(p.plan("g")), 2)
        self.assertIn("not usable", prov.calls[1][0][1]["content"])
        self.assertIsNone(prov.calls[0][1], "no tools are ever sent")

    def test_the_prompts_name_the_check_limit_and_the_way_past_it(self):
        for system in (pl.PLAN_SYSTEM, pl.REVISE_SYSTEM):
            self.assertIn(f"at most {pk.MAX_TEST} characters", system)
            self.assertIn(pl.LONG_CHECK, system)

    def test_a_test_that_is_too_long_is_asked_again_with_its_length(self):
        long = "python -c " + "x" * pk.MAX_TEST
        first = json.dumps({"milestones": [{"title": "a", "task": "t", "test": long}, {"title": "b", "task": "t", "test": "t"}]})
        prov = FakeProvider([first, good(2)])
        p, _ = planner_with(prov)
        self.assertEqual(len(p.plan("g")), 2)
        again = prov.calls[1][0][1]["content"]
        self.assertIn(f"milestone 1: the test is {len(long)} characters and may be at most {pk.MAX_TEST}.", again)
        self.assertIn(pl.LONG_CHECK.rstrip("."), again)
        self.assertNotIn("..", again.split("not usable:")[1])

    def test_three_bad_replies_raise_plan_failed_for_every_kind(self):
        for e in (LOCAL, entry(), signin_entry()):
            prov = FakeProvider(["nope", "still nope", "no", "never asked"])
            p, _ = planner_with(prov, e=e)
            with self.assertRaises(pl.PlanFailed) as cm:
                p.plan("build the whole thing")
            self.assertEqual(len(prov.calls), 3, "three tries and no more")
            model = e.model if e.model != "default" else e.name
            self.assertEqual(str(cm.exception), f"The planner ({model}) did not produce a milestone list after three tries, so the "
                             "job stopped before any work. Try again, make the goal shorter or clearer, or plan with your "
                             "Claude sign-in or an API key (Settings > Advanced > Plan long jobs with).")

    def test_the_tries_are_counted_across_a_hand_over(self):
        e = entry()
        calls = []

        def make(ent, trust_env=True):
            calls.append(ent)
            return FakeProvider([OSError("down")] if ent is e else ["junk", "more junk", "never asked"])
        p = pl.Planner(pl.Choice(e, False, "why"), LOCAL, make=make)
        with self.assertRaises(pl.PlanFailed):
            p.plan("g")
        self.assertEqual(calls, [e, LOCAL])
        self.assertTrue(p.local)

    def test_revise_unchanged_invalid_and_new(self):
        remaining = [pk.new_milestone("B", "do b", "t")]
        for reply in ('{"unchanged": true}', "garbage", json.dumps({"milestones": remaining[:1]}), '{"milestones": []}'):
            p, _ = planner_with(FakeProvider([reply]))
            self.assertIsNone(p.revise("g", ["d1"], remaining, "", 5), reply)
        new = json.dumps({"milestones": [{"title": "B2", "task": "do b2", "test": "t2"}, {"title": "C", "task": "c", "test": "t3"}]})
        prov = FakeProvider([new])
        p, _ = planner_with(prov)
        got = p.revise("g", ["d1"], remaining, "use tabs", 5)
        self.assertEqual([m["title"] for m in got], ["B2", "C"])
        self.assertIn("use tabs", prov.calls[0][0][1]["content"])
        self.assertIsNone(p.revise("g", ["d1"], remaining, "", 1), "more than the room left")
        self.assertIsNone(p.revise("g", ["d1"], [], "", 5))

    def test_provider_is_made_directly_and_closed(self):
        prov = FakeProvider([good(2)])
        p, made = planner_with(prov)
        p.plan("g")
        self.assertEqual(len(made), 1)
        p.close()
        self.assertTrue(prov.closed)


class PlannerCostTests(unittest.TestCase):
    def test_cost_is_counted_from_reported_usage(self):
        e = entry(model="claude-haiku-5-5")
        spent = dict(pk.DEFAULT_SPENT)
        p, _ = planner_with(FakeProvider([good(2)], tokens_in=1_000_000, tokens_out=1_000_000), e=e, spent=spent)
        p.plan("g")
        self.assertAlmostEqual(spent["planner_dollars"], 0.60, places=4)
        self.assertEqual((spent["planner_tokens_in"], spent["planner_tokens_out"]), (1_000_000, 1_000_000))

    def test_local_models_cost_nothing(self):
        spent = dict(pk.DEFAULT_SPENT)
        p, _ = planner_with(FakeProvider([good(2)], 5000, 5000), e=LOCAL, spent=spent)
        p.plan("g")
        self.assertEqual(spent["planner_dollars"], 0.0)
        self.assertEqual(spent["planner_tokens_in"], 5000)

    def _claude_cli_json(self, text, usage=None):
        data = {"type": "result", "subtype": "success", "is_error": False, "result": text}
        if usage is not None:
            data["usage"] = usage
        return json.dumps(data)

    def test_a_signin_planner_counts_the_cli_tokens_when_it_reports_them_and_never_dollars(self):
        e = signin_entry()
        spent = dict(pk.DEFAULT_SPENT)
        reply = self._claude_cli_json(good(2), {"input_tokens": 700, "cache_read_input_tokens": 300, "output_tokens": 250})
        with mock.patch("trigami.providers.cli.find_program", return_value=["claude"]), \
                mock.patch("trigami.providers.cli.run_program", return_value=(0, reply, "")):
            p = pl.Planner(pl.Choice(e, False, "why"), LOCAL, spent=spent)
            self.assertEqual(len(p.plan("g")), 2)
        self.assertEqual((spent["planner_tokens_in"], spent["planner_tokens_out"]), (1000, 250))
        self.assertEqual(spent["planner_dollars"], 0.0)

    def test_a_signin_planner_without_usage_numbers_uses_the_estimate(self):
        e = signin_entry()
        spent = dict(pk.DEFAULT_SPENT)
        text = good(2)
        with mock.patch("trigami.providers.cli.find_program", return_value=["claude"]), \
                mock.patch("trigami.providers.cli.run_program", return_value=(0, self._claude_cli_json(text), "")):
            p = pl.Planner(pl.Choice(e, False, "why"), LOCAL, spent=spent)
            p.plan("g")
        self.assertGreater(spent["planner_tokens_in"], 0)
        self.assertEqual(spent["planner_tokens_out"], len(text) // pl.CHARS_PER_TOKEN + 1)
        self.assertEqual(spent["planner_dollars"], 0.0)

    def test_a_signin_planner_over_many_calls_never_trips_the_dollar_cap(self):
        spent = dict(pk.DEFAULT_SPENT)
        replies = [good(2)] + ['{"unchanged": true}'] * 40
        p, _ = planner_with(FakeProvider(replies, tokens_in=5_000_000, tokens_out=5_000_000), e=signin_entry(),
                            caps={"planner_dollars": 0.01}, spent=spent)
        p.plan("g")
        for _ in range(40):
            p.revise("g", ["d"], [pk.new_milestone("B", "b", "t")], "", 3)
        self.assertFalse(p.local, "still the sign-in: the cap never turned it local")
        self.assertEqual(spent["planner_dollars"], 0.0)
        self.assertEqual(spent["planner_tokens_in"], 41 * 5_000_000)

    def test_a_failed_signin_call_hands_over_to_the_job_model(self):
        s, notes, calls = signin_entry(), [], []

        def make(ent, trust_env=True):
            calls.append(ent)
            return FakeProvider([OSError("claude is not signed in")] if ent is s else [good(2)])
        p = pl.Planner(pl.Choice(s, False, "why"), LOCAL, note=notes.append, make=make)
        self.assertEqual(len(p.plan("g")), 2)
        self.assertEqual((p.choice.kind, calls), ("local", [s, LOCAL]))
        self.assertTrue(any("could not be reached" in n for n in notes))

    def test_over_the_dollar_cap_the_planner_turns_local(self):
        e = entry(model="claude-opus-9")  # 2 / 10 per million
        spent = dict(pk.DEFAULT_SPENT)
        notes = []
        prov = FakeProvider([good(2), good(2)], tokens_in=400_000, tokens_out=100_000)  # 0.8 + 1.0 = $1.80 in one call
        p, made = planner_with(prov, e=e, caps={"planner_dollars": 1.00}, spent=spent, notes=notes)
        self.assertFalse(p.local)
        p.plan("g")
        self.assertTrue(p.local, "the cap was crossed by that call")
        self.assertEqual(p.choice.entry, LOCAL)
        self.assertTrue(any("dollar cap" in n for n in notes))
        before = spent["planner_dollars"]
        p.revise("g", ["d"], [pk.new_milestone("B", "b", "t")], "", 3)
        self.assertEqual(spent["planner_dollars"], before, "later calls cost nothing")
        self.assertEqual(made[-1], LOCAL)

    def test_an_unreachable_hosted_planner_hands_over_to_the_job_model(self):
        e = entry()
        notes = []
        calls = []

        def make(ent, trust_env=True):
            calls.append(ent)
            return FakeProvider([OSError("down")] if ent is e else [good(2)])
        p = pl.Planner(pl.Choice(e, False, "why"), LOCAL, note=notes.append, make=make)
        self.assertEqual(len(p.plan("g")), 2)
        self.assertTrue(p.local)
        self.assertEqual(calls, [e, LOCAL])
        self.assertTrue(any("could not be reached" in n for n in notes))


# ---- git -------------------------------------------------------------------------------------------------------------
def sh(ws, *args):
    import subprocess
    return subprocess.run([GIT, *args], cwd=str(ws), capture_output=True, text=True, check=True).stdout


@needs_git
class GitTests(Tmp):
    def test_prepare_makes_a_repo_with_a_baseline_and_excludes_the_state_folder(self):
        (self.ws / "a.txt").write_text("hello", encoding="utf-8")
        g = gitops.Git(self.ws)
        sha, created = g.prepare()
        self.assertTrue(created)
        self.assertTrue(gitops.valid_sha(sha))
        self.assertEqual(sha, g.head())
        self.assertIn("a.txt", sh(self.ws, "ls-files"))
        self.assertIn(".trigami/", (self.ws / ".git" / "info" / "exclude").read_text())
        self.assertFalse(g.dirty())
        sha2, created2 = g.prepare()
        self.assertEqual((sha2, created2), (sha, False), "a second prepare changes nothing")
        self.assertEqual(sh(self.ws, "rev-list", "--count", "HEAD").strip(), "1")

    def test_uncommitted_work_is_committed_first_never_lost(self):
        sh(self.ws, "init", "-q")
        (self.ws / "mine.txt").write_text("keep me", encoding="utf-8")
        g = gitops.Git(self.ws)
        sha, created = g.prepare()
        self.assertFalse(created)
        (self.ws / "mine.txt").write_text("changed", encoding="utf-8")
        g.rollback(sha)
        self.assertEqual((self.ws / "mine.txt").read_text(), "keep me")

    def test_a_folder_inside_another_repo_gets_its_own(self):
        sh(self.ws, "init", "-q")
        inner = self.ws / "inner"
        inner.mkdir()
        (inner / "f.txt").write_text("x", encoding="utf-8")
        g = gitops.Git(inner)
        _sha, created = g.prepare()
        self.assertTrue(created)
        self.assertTrue((inner / ".git").exists())

    def test_rollback_removes_new_files_keeps_ignored_ones_and_the_state_folder(self):
        g = gitops.Git(self.ws)
        (self.ws / "a.txt").write_text("one", encoding="utf-8")
        (self.ws / ".gitignore").write_text("*.cache\n", encoding="utf-8")
        sha, _ = g.prepare()
        (self.ws / "a.txt").write_text("two", encoding="utf-8")
        (self.ws / "new.txt").write_text("new", encoding="utf-8")
        (self.ws / "newdir").mkdir()
        (self.ws / "newdir" / "x.txt").write_text("x", encoding="utf-8")
        (self.ws / "keep.cache").write_text("ignored", encoding="utf-8")
        pk.save(self.ws, pk.Packet(goal="g"))
        g.rollback(sha)
        self.assertEqual((self.ws / "a.txt").read_text(), "one")
        self.assertFalse((self.ws / "new.txt").exists())
        self.assertFalse((self.ws / "newdir").exists())
        self.assertTrue((self.ws / "keep.cache").exists(), "clean is never run with -x")
        self.assertIsNotNone(pk.load(self.ws), "JOB.json survives a rollback")

    def test_commit_all_and_nothing_to_commit(self):
        g = gitops.Git(self.ws)
        (self.ws / "a.txt").write_text("one", encoding="utf-8")
        base, _ = g.prepare()
        sha, made = g.commit_all("Nothing")
        self.assertEqual((sha, made), (base, False))
        (self.ws / "b.txt").write_text("b", encoding="utf-8")
        sha2, made2 = g.commit_all("Add b")
        self.assertTrue(made2)
        self.assertNotEqual(sha2, base)
        self.assertIn("Trigami", sh(self.ws, "log", "-1", "--format=%an <%ae>"))
        self.assertIn("b.txt", g.diff_stat(base, sha2))
        self.assertEqual(g.changed_files(base, sha2), ["b.txt"])

    def test_bad_shas_are_refused_before_git_runs(self):
        g = gitops.Git(self.ws)
        g.prepare()
        for bad in ("", "--hard", "HEAD~1; rm -rf", "zzzz"):
            with self.assertRaises(gitops.GitError):
                g.rollback(bad)
            self.assertEqual(g.diff_stat(bad), "")

    def test_every_call_leaves_an_audit_row(self):
        rows = []
        audit = SimpleNamespace(event=lambda kind, **f: rows.append((kind, f)))
        gitops.Git(self.ws, audit=audit).prepare()
        self.assertTrue(rows and all(k == "job_git" for k, _ in rows))
        self.assertTrue(any("init" in f["reason"] for _, f in rows))


class NoGitTests(Tmp):
    def test_no_git_is_a_plain_refusal(self):
        with mock.patch("trigami.job.gitops.find_git", return_value=None):
            with self.assertRaises(gitops.GitError) as cm:
                gitops.Git(self.ws)
        self.assertIn("Install Git", str(cm.exception))


# ---- judging shell results ---------------------------------------------------------------------------------------------------
class JudgeTests(unittest.TestCase):
    def test_exit_zero_passes_and_nonzero_fails(self):
        self.assertTrue(judge_shell("ok", "exit code 0\nall good")[0])
        ok, tail = judge_shell("ok", "exit code 2\nboom")
        self.assertFalse(ok)
        self.assertIn("boom", tail)

    def test_a_passing_summary_beats_a_nonzero_exit_and_a_failing_one_beats_zero(self):
        self.assertTrue(judge_shell("ok", "exit code 1\nRan 3 tests in 0.1s\n\nOK")[0])
        self.assertFalse(judge_shell("ok", "exit code 0\nRan 3 tests in 0.1s\n\nFAILED (failures=1)")[0])
        self.assertFalse(judge_shell("ok", "exit code 0\n2 failed, 5 passed in 1s")[0])

    def test_denied_declined_and_unparsed_results_fail(self):
        self.assertFalse(judge_shell("denied", "DENIED: no")[0])
        self.assertFalse(judge_shell("declined", "DECLINED")[0])
        self.assertFalse(judge_shell("ok", "no exit line here")[0])
        self.assertFalse(judge_shell("ok", "error: timed out")[0])

    def test_tail_is_the_last_twenty_lines(self):
        text = "exit code 1\n" + "\n".join(f"line {i}" for i in range(100))
        tail = judge_shell("ok", text)[1]
        self.assertEqual(len(tail.splitlines()), 20)
        self.assertTrue(tail.endswith("line 99"))

    def test_plan_counts(self):
        self.assertEqual(plan_counts([{"text": "a", "done": True}, {"text": "b"}, "junk"]), (1, 2))
        self.assertEqual(plan_counts(None), (0, 0))


class HeadlessHelperTests(unittest.TestCase):
    def test_event_tally_and_base_round_trip(self):
        t = EventTally([{"text": "old", "done": False}])
        t.see("plan", {"steps": [{"text": "a", "done": True}, {"text": "b", "done": False}]})
        t.see("gate", {"decision": "review_fail", "reason": "step 1: no"})
        self.assertEqual((t.review, t.reasons), ("fail", "step 1: no"))
        t.see("gate", {"decision": "review_pass"})
        self.assertEqual((t.review, t.reasons), ("pass", ""))
        t.see("gate", {"decision": "done_refused"})
        self.assertEqual(t.review, "pass")
        self.assertEqual(plan_counts(t.plan), (1, 2))
        agent = SimpleNamespace(base={"sha": "abc", "snap": {"f": (1, 2)}}, review_cycles=2)
        packed = pack_base(agent)
        self.assertEqual(packed["review_cycles"], 2)
        fresh = SimpleNamespace(base=None, review_cycles=0)
        apply_base(fresh, packed)
        self.assertEqual((fresh.review_cycles, fresh.base["sha"]), (2, "abc"))
        apply_base(fresh, None)  # nothing to apply
        self.assertEqual(fresh.review_cycles, 2)


# ---- the loop --------------------------------------------------------------------------------------------------------------------
class StubPlanner:
    """Stands in for `Planner`: fixed milestones, optional revisions; remembers what it was asked."""

    def __init__(self, milestones, revisions=None):
        self.milestones = milestones
        self.revisions = list(revisions or [])
        self.choice = SimpleNamespace(why="Planning with stub (test).", local=True, entry=SimpleNamespace(name="stub", model="m"))
        self.revise_calls = []
        self.closed = 0

    def bind(self, caps, spent):
        self.caps, self.spent = caps, spent

    def describe(self):
        return {"entry": "stub", "model": "m", "local": True}

    def plan(self, goal):
        return [dict(m) for m in self.milestones]

    def revise(self, goal, done_digests, remaining, note="", room=12):
        self.revise_calls.append({"done": list(done_digests), "remaining": [m["title"] for m in remaining], "note": note})
        return self.revisions.pop(0) if self.revisions else None

    def close(self):
        self.closed += 1


def ms(*titles, test="check"):
    return [pk.new_milestone(t, f"build {t}", test) for t in titles]


@needs_git
class LoopTests(Tmp):
    def setUp(self):
        super().setUp()
        (self.ws / "readme.txt").write_text("start", encoding="utf-8")
        self.events, self.tasks, self.tests = [], [], []

    def loop(self, run_once, milestones, *, test_results=None, checkin=None, revisions=None, clock=None, planner=None):
        results = list(test_results or [])

        def run_test(cmd):
            self.tests.append(cmd)
            return results.pop(0) if results else (True, "ok output")

        def counted(task, context, plan, base):
            self.tasks.append(task)
            return run_once(task, context, plan, base)

        self.planner = planner or StubPlanner(milestones, revisions)
        kw = {"clock": clock} if clock else {}
        return JobLoop(self.ws, counted, self.planner, lambda k, d: self.events.append((k, d)), None, checkin,
                       run_test=run_test, **kw)

    def writer(self, *names):
        """A run_once that writes the next file in `names` each time it is called and reports a clean finish."""
        it = iter(names)

        def run(task, context, plan, base):
            name = next(it)
            (self.ws / name).write_text(f"made by run {name}", encoding="utf-8")
            return done_summary(base=base)
        return run

    def notes(self):
        return [d["message"] for k, d in self.events if k == "note"]

    def test_a_quoted_program_path_gets_the_powershell_call_operator(self):
        from trigami.job import loop as loop_mod
        with mock.patch.object(loop_mod.sys, "platform", "win32"):
            self.assertEqual(loop_mod.shell_ready('"C:\\Py\\python.exe" -m unittest'), '& "C:\\Py\\python.exe" -m unittest')
            self.assertEqual(loop_mod.shell_ready("python -m unittest"), "python -m unittest")
            self.assertEqual(loop_mod.shell_ready('& "x.exe"'), '& "x.exe"')
        with mock.patch.object(loop_mod.sys, "platform", "linux"):
            self.assertEqual(loop_mod.shell_ready('"/usr/bin/python3" -m unittest'), '"/usr/bin/python3" -m unittest')
        lp = self.loop(self.writer("a.txt"), ms("Only", test='"C:\\Py\\python.exe" -m unittest'))
        with mock.patch.object(loop_mod.sys, "platform", "win32"):
            lp.start("one", "stub")
        self.assertEqual(self.tests, ['& "C:\\Py\\python.exe" -m unittest'])

    def test_a_planner_that_cannot_plan_fails_the_job_on_disk_and_runs_nothing(self):
        planner, _ = planner_with(FakeProvider(["junk", "more junk"]))
        runs = []
        lp = self.loop(lambda *a: runs.append(a) or done_summary(), [], planner=planner)
        p = lp.start("a goal the planner cannot cut", "stub")
        self.assertEqual(p.state, "failed")
        self.assertIn("did not produce a milestone list after three tries, so the job stopped before any work", p.reason)
        on_disk = pk.load(self.ws)
        self.assertEqual((on_disk.state, on_disk.reason, on_disk.milestones), ("failed", p.reason, []))
        self.assertEqual((runs, self.tests, self.tasks), ([], [], []))
        self.assertTrue(any("The job failed: The planner (qwen)" in n for n in self.notes()), self.notes())
        self.assertEqual(on_disk.planner["kind"], "local")
        # resume plans again (there are no milestones) and fails the same way
        again = self.loop(lambda *a: done_summary(), [], planner=planner_with(FakeProvider(["junk", "junk"]))[0]).resume()
        self.assertEqual(again.state, "failed")

    def test_a_server_error_continues_the_attempt_without_a_rollback(self):
        from trigami.job import loop as loop_mod
        calls = []

        def run(task, context, plan, base):
            calls.append(task)
            if len(calls) == 1:  # the work is half done when the model server drops the run
                (self.ws / "half.txt").write_text("kept", encoding="utf-8")
                return {"status": "provider_error", "final": "the model could not be reached", "steps": 4, "base": base,
                        "plan": [{"text": "build it", "done": False}]}
            self.assertTrue((self.ws / "half.txt").exists())  # not rolled back
            return done_summary(base=base)
        with mock.patch.object(loop_mod, "PROVIDER_WAIT_S", 0.0):
            p = self.loop(run, ms("Only")).start("one thing", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(p.milestones[0]["tries"], 0)  # no failed try was spent
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].startswith("Continue:"))

    def test_every_milestone_passes_and_is_committed(self):
        lp = self.loop(self.writer("a.txt", "b.txt"), ms("First", "Second"))
        p = lp.start("two files", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual([m["state"] for m in p.milestones], ["passed", "passed"])
        log = sh(self.ws, "log", "--format=%s").split("\n")
        self.assertEqual([x for x in log if x], ["Second", "First", "Trigami job baseline"])
        self.assertEqual(p.last_good, sh(self.ws, "rev-parse", "HEAD").strip())
        self.assertEqual(p.milestones[0]["commit"], sh(self.ws, "rev-parse", "HEAD~1").strip())
        self.assertIn("a.txt", p.milestones[0]["digest"])
        self.assertIn("Acceptance `check` passed", p.milestones[0]["digest"])
        self.assertEqual(self.tests, ["check", "check"])
        self.assertEqual(pk.load(self.ws).state, "done")
        self.assertEqual(p.spent["steps"], 6)
        self.assertNotIn(".trigami", sh(self.ws, "ls-files"), "state files are never committed")
        kinds = [k for k, _ in self.events]
        self.assertIn("job", kinds)
        self.assertTrue(any(n.startswith("Planning with stub") for n in self.notes()))
        self.assertGreaterEqual(self.planner.closed, 1)
        self.assertEqual(self.planner.revise_calls[0]["remaining"], ["Second"])

    def test_a_folder_that_was_not_a_repo_is_explained(self):
        self.loop(self.writer("a.txt"), ms("Only")).start("g", "stub")
        self.assertTrue(any("not a git repository" in n for n in self.notes()))

    def test_job_events_carry_the_milestone_table(self):
        self.loop(self.writer("a.txt", "b.txt"), ms("First", "Second")).start("g", "stub")
        jobs = [d for k, d in self.events if k == "job"]
        self.assertEqual(jobs[-1]["state"], "done")
        self.assertEqual([m["state"] for m in jobs[-1]["milestones"]], ["passed", "passed"])
        self.assertTrue(any(d["state"] == "planning" for d in jobs))
        self.assertTrue(any(d["milestones"] and d["milestones"][0]["state"] == "running" for d in jobs))
        for key in ("current", "spent", "caps", "id", "goal"):
            self.assertIn(key, jobs[-1])

    def test_a_failed_attempt_is_reset_and_retried_with_the_failure_note(self):
        calls = []

        def run(task, context, plan, base):
            calls.append(task)
            if len(calls) == 1:
                (self.ws / "junk.txt").write_text("from the failed attempt", encoding="utf-8")
                (self.ws / "readme.txt").write_text("damaged", encoding="utf-8")
            else:
                self.assertFalse((self.ws / "junk.txt").exists(), "the failed attempt's file is gone")
                self.assertEqual((self.ws / "readme.txt").read_text(), "start")
                self.assertTrue((self.ws / ".trigami" / "JOB.json").exists())
                (self.ws / "good.txt").write_text("good", encoding="utf-8")
            return done_summary(base=base)
        lp = self.loop(run, ms("Only"), test_results=[(False, "AssertionError: expected 3\nline two"), (True, "fine")])
        p = lp.start("g", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(p.milestones[0]["tries"], 1)
        self.assertNotIn("rolled back", calls[0])
        self.assertIn("failed and was rolled back", calls[1])
        self.assertIn("AssertionError: expected 3", calls[1])
        self.assertTrue(any("Rolled back" in n for n in self.notes()))
        self.assertTrue((self.ws / "good.txt").exists())
        self.assertEqual(pk.load(self.ws).milestones[0]["state"], "passed")

    def test_three_failures_stop_the_job_failed_and_leave_the_last_good_tree(self):
        def run(task, context, plan, base):
            (self.ws / "bad.txt").write_text("x", encoding="utf-8")
            return done_summary(base=base)
        lp = self.loop(run, ms("Only"), test_results=[(False, "nope")] * 5)
        p = lp.start("g", "stub")
        self.assertEqual(p.state, "failed")
        self.assertEqual(p.milestones[0]["state"], "failed")
        self.assertEqual(p.milestones[0]["tries"], 3)
        self.assertEqual(len(self.tasks), 3)
        self.assertFalse((self.ws / "bad.txt").exists())
        self.assertIn("acceptance command", p.reason)
        self.assertTrue(any("failed 3 times" in n for n in self.notes()))

    def test_a_run_that_did_not_finish_fails_the_attempt_without_asking_the_test(self):
        def run(task, context, plan, base):
            return {"status": "stall", "final": "", "steps": 5, "plan": [{"text": "a", "done": False}], "base": base}
        lp = self.loop(run, ms("Only"))
        p = lp.start("g", "stub")
        self.assertEqual(p.state, "failed")
        self.assertIn("status stall", p.reason)
        self.assertIn("plan steps are still open", p.reason)

    def test_a_review_that_still_fails_fails_the_attempt(self):
        def run(task, context, plan, base):
            s = done_summary(base=base, review="fail")
            s["review_reasons"] = "step 1: not tested"
            return s
        lp = self.loop(run, ms("Only"))
        p = lp.start("g", "stub")
        self.assertEqual(p.state, "failed")
        self.assertIn("review", p.reason)
        self.assertIn("not tested", p.reason)

    def test_an_empty_acceptance_test_means_the_gate_and_review_decide(self):
        lp = self.loop(self.writer("a.txt"), ms("Only", test=""))
        p = lp.start("g", "stub")
        self.assertEqual(p.state, "done")
        self.assertEqual(self.tests, [])

    def test_progress_runs_continue_the_attempt_and_carry_the_base(self):
        seen = []

        def run(task, context, plan, base):
            seen.append((task, plan, base))
            if len(seen) == 1:
                (self.ws / "a.txt").write_text("a", encoding="utf-8")
                return {"status": "budget", "final": "", "steps": 40, "base": {"sha": "s", "snap": None, "review_cycles": 1},
                        "plan": [{"text": "a", "done": True}, {"text": "b", "done": False}]}
            (self.ws / "b.txt").write_text("b", encoding="utf-8")
            return done_summary(base=base, plan=[{"text": "a", "done": True}, {"text": "b", "done": True}])
        p = self.loop(run, ms("Only")).start("g", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(len(seen), 2)
        self.assertTrue(seen[1][0].startswith("Continue: 1 of 2 plan steps are still open"))
        self.assertEqual(seen[1][1], [{"text": "a", "done": True}, {"text": "b", "done": False}])
        self.assertEqual(seen[1][2]["review_cycles"], 1, "the review count rides along")
        self.assertEqual(p.spent["steps"], 43)

    def test_no_progress_twice_ends_the_attempt(self):
        def run(task, context, plan, base):
            return {"status": "budget", "final": "", "steps": 40, "base": base, "plan": [{"text": "a", "done": False}]}
        lp = self.loop(run, ms("Only"))
        lp.start("g", "stub", caps={"tries": 1, "runs_per_attempt": 4})
        self.assertEqual(len(self.tasks), 3, "first run, then two continues without a finished plan step")

    def test_runs_per_attempt_is_a_cap(self):
        n = []

        def run(task, context, plan, base):
            n.append(1)
            return {"status": "budget", "final": "", "steps": 1, "base": base,
                    "plan": [{"text": "a", "done": len(n) > 0 and False}] + [{"text": f"s{i}", "done": True} for i in range(len(n))]}
        self.loop(run, ms("Only")).start("g", "stub", caps={"tries": 1, "runs_per_attempt": 2})
        self.assertEqual(len(n), 2)

    def test_the_step_cap_stops_the_job_between_milestones(self):
        def run(task, context, plan, base):
            return done_summary(steps=4, base=base)
        lp = self.loop(run, ms("A", "B", "C"))
        lp.grow_mode = "off"  # build 79: with growth on, a passed milestone would raise the 5-step limit (test_build79_job_growth)
        p = lp.start("g", "stub", caps={"max_total_steps": 5})
        self.assertEqual(p.state, "stopped")
        self.assertIn("step limit", p.reason)
        self.assertEqual([m["state"] for m in p.milestones], ["passed", "passed", "pending"])
        self.assertEqual(p.spent["steps"], 8)

    def test_the_run_limit_shrinks_to_what_the_total_cap_allows(self):
        lp = self.loop(self.writer("a.txt"), ms("A"))
        lp.packet = pk.Packet(goal="g", caps=pk.clean_caps({"steps_per_run": 40, "max_total_steps": 50}))
        lp.packet.spent["steps"] = 30
        self.assertEqual(lp.run_limit(), 20)
        lp.packet.spent["steps"] = 49
        self.assertEqual(lp.run_limit(), 1)
        lp.packet.spent["steps"] = 60
        self.assertEqual(lp.run_limit(), 1)

    def test_the_time_cap_stops_the_job(self):
        now = [0.0]

        def run(task, context, plan, base):
            now[0] += 120.0
            return done_summary(base=base)
        lp = self.loop(run, ms("A", "B"), clock=lambda: now[0])
        lp.grow_mode = "off"  # build 79: growth would raise the 1-minute limit after a passed milestone
        p = lp.start("g", "stub", caps={"max_minutes": 1})
        self.assertEqual(p.state, "stopped")
        self.assertIn("time limit", p.reason)
        self.assertGreaterEqual(p.spent["minutes"], 2.0)
        self.assertEqual(p.milestones[1]["state"], "pending")

    def test_a_stop_during_a_run_stops_without_judging_and_resume_goes_back_to_last_good(self):
        holder = {}

        def run(task, context, plan, base):
            if "build First" in task:
                (self.ws / "a.txt").write_text("a", encoding="utf-8")
                return done_summary(base=base)
            (self.ws / "half.txt").write_text("half done", encoding="utf-8")
            holder["loop"].stop()  # the owner pressed Stop; the run reports it was canceled
            return {"status": "canceled", "final": "Canceled.", "steps": 2, "plan": [], "base": base}
        lp = self.loop(run, ms("First", "Second"))
        holder["loop"] = lp
        p = lp.start("g", "stub")
        self.assertEqual(p.state, "stopped")
        self.assertEqual([m["state"] for m in p.milestones], ["passed", "pending"])
        self.assertEqual(self.tests, ["check"], "the canceled run was not judged")
        self.assertTrue((self.ws / "half.txt").exists(), "nothing is reset until the owner resumes")
        ran = []

        def run2(task, context, plan, base):
            ran.append(task)
            self.assertFalse((self.ws / "half.txt").exists(), "resume went back to last_good first")
            self.assertTrue((self.ws / "a.txt").exists())
            (self.ws / "b.txt").write_text("b", encoding="utf-8")
            return done_summary(base=base)
        lp2 = self.loop(run2, [])
        p2 = lp2.resume()
        self.assertEqual(p2.state, "done", p2.reason)
        self.assertEqual(len(ran), 1)
        self.assertIn("build Second", ran[0])
        self.assertEqual([m["state"] for m in p2.milestones], ["passed", "passed"])

    def test_stop_requested_in_the_file_stops_after_the_run(self):
        def run(task, context, plan, base):
            pk.request_stop(self.ws)  # `trigami job stop` from another process
            return done_summary(base=base)
        p = self.loop(run, ms("A", "B")).start("g", "stub")
        self.assertEqual(p.state, "stopped")
        self.assertEqual(p.milestones[1]["state"], "pending")
        self.assertTrue(pk.load(self.ws).stop_requested)

    def test_resume_clears_the_stop_and_gives_failed_milestones_their_tries_back(self):
        def bad(task, context, plan, base):
            (self.ws / "bad.txt").write_text("x", encoding="utf-8")
            return done_summary(base=base)
        p = self.loop(bad, ms("Only"), test_results=[(False, "no")] * 3).start("g", "stub")
        self.assertEqual(p.state, "failed")
        p2 = self.loop(self.writer("fixed.txt"), []).resume()
        self.assertEqual(p2.state, "done", p2.reason)
        self.assertEqual(p2.milestones[0]["tries"], 0)
        self.assertFalse((self.ws / "bad.txt").exists())

    def test_a_new_job_does_not_inherit_an_old_stop_request(self):
        pk.save(self.ws, pk.Packet(goal="old", state="running"))
        pk.request_stop(self.ws)
        p = self.loop(self.writer("a.txt"), ms("A")).start("new", "stub")
        self.assertEqual(p.state, "done", p.reason)

    def test_resume_of_a_missing_or_finished_job(self):
        lp = self.loop(self.writer("a.txt"), [])
        with self.assertRaises(pk.PacketError):
            lp.resume()
        self.loop(self.writer("a.txt"), ms("A")).start("g", "stub")
        again = self.loop(self.writer("never.txt"), []).resume()
        self.assertEqual(again.state, "done")
        self.assertFalse((self.ws / "never.txt").exists())

    def test_checkin_is_called_between_milestones_but_not_after_the_last(self):
        calls = []

        def checkin(i, digest, stat):
            calls.append((i, digest, stat, [m["state"] for m in states()]))
            return "use tabs" if i == 0 else None

        lp = self.loop(self.writer("a.txt", "b.txt", "c.txt"), ms("A", "B", "C"), checkin=checkin)
        states = lambda: lp.packet.milestones
        p = lp.start("g", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual([c[0] for c in calls], [0, 1])
        self.assertIn("Milestone 1", calls[0][1])
        self.assertIn("a.txt", calls[0][2], "the diff stat of the milestone is passed")
        self.assertEqual(calls[0][3][0], "passed")
        self.assertEqual(self.planner.revise_calls[0]["note"], "use tabs")
        self.assertIn("Note from the owner: use tabs", self.tasks[1])
        self.assertNotIn("Note from the owner", self.tasks[2], "the note is used once")
        self.assertEqual(len(self.planner.revise_calls), 2)
        self.assertTrue(any(d["state"] == "waiting" for k, d in self.events if k == "job"))

    def test_a_checkin_that_raises_is_ignored(self):
        def checkin(i, digest, stat):
            raise RuntimeError("boom")
        p = self.loop(self.writer("a.txt", "b.txt"), ms("A", "B"), checkin=checkin).start("g", "stub")
        self.assertEqual(p.state, "done")

    def test_the_planner_can_replace_the_remaining_milestones(self):
        new = ms("B2", "B3")
        lp = self.loop(self.writer("a.txt", "b.txt", "c.txt"), ms("A", "B"), revisions=[new])
        p = lp.start("g", "stub")
        self.assertEqual([m["title"] for m in p.milestones], ["A", "B2", "B3"])
        self.assertEqual(p.state, "done")
        self.assertTrue(any("revised" in n for n in self.notes()))

    def test_a_run_that_cannot_start_stops_the_job_with_the_reason(self):
        def run(task, context, plan, base):
            raise RuntimeError("no model")
        p = self.loop(run, ms("A")).start("g", "stub")
        self.assertEqual(p.state, "stopped")
        self.assertIn("a run could not start", p.reason)

    def test_an_acceptance_command_that_cannot_start_stops_the_job_without_a_failed_try(self):
        lp = self.loop(self.writer("a.txt", "b.txt", "c.txt"), ms("A"))
        lp.run_test = mock.Mock(side_effect=RuntimeError("x"))
        p = lp.start("g", "stub")
        self.assertEqual(p.state, "stopped")
        self.assertIn("could not be run", p.reason)
        self.assertEqual(p.milestones[0]["tries"], 0)
        self.assertTrue((self.ws / "a.txt").exists(), "nothing was rolled back")

    def test_plan_md_lists_the_milestones(self):
        seen = []

        def run(task, context, plan, base):
            seen.append((self.ws / ".trigami" / "PLAN.md").read_text(encoding="utf-8"))
            return done_summary(base=base)
        self.loop(run, ms("Alpha", "Beta")).start("g", "stub")
        self.assertIn("Alpha", seen[0])
        self.assertIn("Beta", seen[0])

    def test_task_text_names_the_test_and_the_goal(self):
        self.loop(self.writer("a.txt"), ms("Only")).start("make the thing", "stub")
        t = self.tasks[0]
        self.assertIn("milestone 1 of 1", t)
        self.assertIn("make the thing", t)
        self.assertIn("running: check", t)


@needs_git
class JobFilesTests(Tmp):
    def test_the_model_cannot_write_job_json_through_policy(self):
        from trigami.config import Settings
        from trigami.guard import HardDeny
        from trigami.policy import DENY, Policy
        pol = Policy(self.ws, settings=Settings(), hard_deny=HardDeny.build(self.dir / "home"))
        d = pol.check("write_file", {"path": ".trigami/JOB.json", "content": "{}"})
        self.assertEqual(d.verdict, DENY)


if __name__ == "__main__":
    unittest.main()
