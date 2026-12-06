"""Build 43: the request is append-only within a run. Request N, message by message, is the start of request N+1, so a
server that checkpoints the end of the last message (Basalt) reuses the whole previous prompt. The build 42 test looked
at the history; the send-time note joined to the last message made the real request differ, so these tests compare what
the provider actually receives."""

import json
import unittest

from trigami import speed
from trigami.providers import AssistantTurn
from trigami.track import AnchorLog

from .gate_helpers import GateCase, call, plan_done, plan_set, say


class Recorder:
    """Answers with scripted turns and keeps what it was sent as JSON, taken at the moment of the call."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.sent: list[list[str]] = []

    def chat(self, messages, tools, **kwargs):
        self.sent.append([json.dumps(m, sort_keys=True) for m in messages])
        return self.turns.pop(0)

    def close(self):
        pass


def diverges(a: list[str], b: list[str]) -> int | None:
    """None when `a` is a prefix of `b`, else the index of the first message that differs."""
    for i, x in enumerate(a):
        if i >= len(b) or b[i] != x:
            return i
    return None


class AnchorLogTests(unittest.TestCase):
    def test_a_joined_note_comes_back_unchanged_in_later_requests(self):
        log = AnchorLog()
        hist = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}, {"role": "user", "content": "result 1"}]
        log.add(hist, "NOTE")
        first = log.apply(hist)
        self.assertEqual(first[-1]["content"], "result 1\n\nNOTE")
        self.assertEqual(hist[-1]["content"], "result 1")  # the history is not changed
        hist += [{"role": "assistant", "content": "call"}, {"role": "user", "content": "result 2"}]
        second = log.apply(hist)
        self.assertEqual(second[2], first[2])
        self.assertEqual(second[-1]["content"], "result 2")  # no new note: nothing added

    def test_a_note_after_a_tool_message_is_a_message_of_its_own_and_stays(self):
        log = AnchorLog()
        hist = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"},
                {"role": "assistant", "content": None, "tool_calls": []}, {"role": "tool", "content": "r"}]
        log.add(hist, "NOTE")
        a = log.apply(hist)
        self.assertEqual([m["role"] for m in a], ["system", "user", "assistant", "tool", "user"])
        hist += [{"role": "assistant", "content": "x"}, {"role": "tool", "content": "r2"}]
        b = log.apply(hist)
        self.assertEqual(b[:5], a)

    def test_an_insert_earlier_does_not_move_a_note(self):
        log = AnchorLog()
        hist = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}, {"role": "user", "content": "r1"}]
        log.add(hist, "NOTE")
        hist.insert(2, {"role": "assistant", "content": "reply"})
        self.assertEqual(log.apply(hist)[-1]["content"], "r1\n\nNOTE")

    def test_compaction_makes_new_messages_and_the_notes_go(self):
        log = AnchorLog()
        hist = [{"role": "system", "content": "s"}, {"role": "user", "content": "r1"}]
        log.add(hist, "NOTE")
        hist[:] = [{"role": "system", "content": "s"}, {"role": "user", "content": "r1"}]
        self.assertEqual(log.apply(hist)[-1]["content"], "r1")
        self.assertEqual(len(log), 0)


class ElisionPointTests(unittest.TestCase):
    def history(self, n):
        big = "x = 1\n" * 200
        out = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}]
        for i in range(n):
            out.append({"role": "assistant", "content": json.dumps({"tool": "write_file", "args": {"path": f"f{i}.py", "content": big}})})
            out.append({"role": "user", "content": f"wrote f{i}.py"})
        return out

    def test_a_fixed_cut_gives_the_same_request_while_the_history_grows(self):
        h = self.history(10)
        a = speed.elide_old_writes(h, 8, cut=8)
        h2 = h + [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "more"}]
        b = speed.elide_old_writes(h2, 8, cut=8)
        self.assertEqual([json.dumps(m) for m in a], [json.dumps(m) for m in b[:len(a)]])
        self.assertIn(speed.PLACEHOLDER, a[2]["content"])
        self.assertNotIn(speed.PLACEHOLDER, a[10]["content"])  # past the cut: whole

    def test_without_a_cut_the_old_rule_still_works(self):
        h = self.history(10)
        self.assertIn(speed.PLACEHOLDER, speed.elide_old_writes(h, 8)[2]["content"])


class RequestsAreAppendOnly(GateCase):
    def read_calls(self, n):
        return [call("read_file", path="a.txt") if i % 2 else call("list_dir", path=".") for i in range(n)]

    def check(self, prov, allowed=()):
        for i in range(len(prov.sent) - 1):
            at = diverges(prov.sent[i], prov.sent[i + 1])
            self.assertIsNone(at, f"request {i + 1} is not the start of request {i + 2}: differs at message {at}")

    def test_native_run_with_plan_changes_and_notes(self):
        prov = Recorder(plan_set("one", "two", "three"), *self.read_calls(5), plan_done(1), *self.read_calls(3), plan_done(2),
                        plan_done(3), say("All done."))
        r = self.agent(prov, max_steps=30).run("do the three things")
        self.assertGreaterEqual(len(prov.sent), 10)
        self.check(prov)

    def test_a_nudge_or_a_held_final_does_not_rewrite_the_history(self):
        # A final answer with plan steps open is sent back by the gate; the next request still starts with the last one.
        prov = Recorder(plan_set("one", "two"), call("read_file", path="a.txt"), say("done"), call("read_file", path="a.txt"),
                        plan_done(1), plan_done(2), say("really done"))
        self.agent(prov, max_steps=30).run("two things")
        self.check(prov)

    def test_the_cache_check_reports_where_a_request_stops_matching(self):
        prov = Recorder(plan_set("one"), call("read_file", path="a.txt"), plan_done(1), say("ok"))
        self.agent(prov, max_steps=30).run("one thing")
        rows = [d for k, d in self.events if k == "cache"]
        self.assertTrue(rows)
        self.assertTrue(all("diverged_at" in d for d in rows))
        self.assertTrue(all(d["diverged_at"] is None for d in rows))

    def test_text_mode_run_is_append_only_too(self):
        def fenced(tool, **args):
            return AssistantTurn(text="```json\n" + json.dumps({"tool": tool, "args": args}) + "\n```")
        prov = Recorder(fenced("plan", action="set", steps="one\ntwo"), fenced("read_file", path="a.txt"), fenced("list_dir", path="."),
                        fenced("read_file", path="a.txt"), fenced("plan", action="done", step=1), fenced("plan", action="done", step=2),
                        say("Finished."))
        from trigami.agent import Agent
        from trigami.audit import AuditLog
        from trigami.executor import Executor
        from trigami.policy import Policy
        from trigami.tools import Toolbox
        executor = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: True, audit=AuditLog(self.audit_path))
        a = Agent(prov, executor, tool_mode="text", on_event=lambda k, d: self.events.append((k, d)), max_steps=30)
        r = a.run("two things")
        self.assertEqual(r.status, "done", r.final)
        self.assertGreaterEqual(len(prov.sent), 6)
        self.check(prov)


if __name__ == "__main__":
    unittest.main()
