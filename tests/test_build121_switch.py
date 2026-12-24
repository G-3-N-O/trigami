"""Build 121 (2.2.0), B4: quick, safe switching between the models of a shared computer.

A run on another computer holds the model between its steps, picking a model asks the host to load it, and a model that another one
keeps out says so in plain words. Local only: a stub engine and a listener on 127.0.0.1."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import agent
from trigami.providers import ProviderError, make_provider
from trigami.session import TerminalConfirm
from trigami.share import client, service
from trigami.share.holds import HOLD_S, MAX_HOLDS, HostHolds, RunHold, read_hold
from trigami.share.wake import REFUSED_S, Wake, WakeError, in_a_job

from .share_harness import CHAT, Clock, FakeSecrets, Rig
from .test_share_client import Env
from .stub_server import Sse
from .ui_harness import GuiCase, wait_for

ROOT = Path(__file__).resolve().parent.parent
BUSY = "Nano is in the middle of a job. Try again when it finishes, or use Nano."


def engine_wake(cls=Wake, **kw):
    """A Wake over a pretend engine: `w.eng.up` says whether it answers, `w.eng.starts` counts the start command."""
    eng = SimpleNamespace(up=False, starts=0)

    def spawn(_argv):
        eng.starts += 1
        eng.up = True
        return SimpleNamespace(poll=lambda: None, terminate=lambda: setattr(eng, "up", False))
    kw.setdefault("sleep", lambda s: time.sleep(0.005))
    w = cls(lambda: eng.up, ["engine"], None, spawn=spawn, **kw)
    w.eng = eng
    return w


class BusyWake(Wake):
    """A host that keeps several models: `other` is the one in the middle of a job, or ""."""
    other = ""

    def busy_text(self):
        return in_a_job(self.other) if self.other else ""


class HostHoldTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.wake = engine_wake(clock=self.clock)
        self.holds = HostHolds(self.wake.hold, self.clock)

    def test_a_run_is_one_hold_however_often_it_renews(self):
        for _ in range(3):
            self.assertTrue(self.holds.on("pc", "run1"))
        self.assertEqual(self.wake.held, 1)
        self.holds.off("pc", "run1")
        self.holds.off("pc", "run1")  # twice is harmless
        self.holds.off("pc", "never")
        self.assertEqual(self.wake.held, 0)

    def test_a_hold_that_is_not_renewed_runs_out(self):
        self.holds.on("pc", "gone")
        self.holds.on("pc", "alive")
        self.clock.advance(HOLD_S - 1)
        self.holds.on("pc", "alive")
        self.holds.sweep()
        self.assertEqual(self.wake.held, 2)
        self.clock.advance(1)
        self.holds.sweep()
        self.assertEqual(self.wake.held, 1)
        self.holds.off("pc", "gone")  # the client came back and lets go of a hold that already ran out
        self.assertEqual(self.wake.held, 1)

    def test_each_computer_has_its_own_limit(self):
        for i in range(MAX_HOLDS):
            self.assertTrue(self.holds.on("pc", f"r{i}"))
        self.assertFalse(self.holds.on("pc", "one-more"))
        self.assertTrue(self.holds.on("pc", "r0"))  # renewing still works at the limit
        self.assertTrue(self.holds.on("laptop", "r0"))
        self.assertEqual(self.wake.held, MAX_HOLDS + 1)
        self.clock.advance(HOLD_S)
        self.assertTrue(self.holds.on("pc", "one-more"))  # the old ones ran out
        self.assertEqual(self.wake.held, 1)

    def test_a_hold_never_wakes_a_sleeping_model(self):
        self.holds.on("pc", "r")
        self.assertEqual((self.wake.eng.starts, self.wake.info()["state"]), (0, "off"))

    def test_the_request_is_read_strictly(self):
        self.assertEqual(read_hold({"run": "a-B_9", "on": True, "path": "C:/x"}), ("a-B_9", True))
        for bad in (None, [], {}, {"run": "a"}, {"on": True}, {"run": "a", "on": 1}, {"run": "a", "on": "true"}, {"run": 7, "on": True},
                    {"run": "", "on": True}, {"run": "a" * 65, "on": True}, {"run": "a\n", "on": True}, {"run": "../x", "on": True}):
            self.assertIsNone(read_hold(bad), bad)


class WakeHoldTests(unittest.TestCase):
    def test_neither_the_idle_stop_nor_a_swap_takes_a_held_engine(self):
        clock = Clock()
        w = engine_wake(clock=clock, idle_s=60)
        w.begin()
        w.end()
        release = w.hold()
        clock.advance(10_000)
        self.assertFalse(w.tick())
        self.assertFalse(w.stop_now())
        self.assertTrue(w.eng.up)
        self.assertEqual((w.active, w.held), (0, 1))  # a host can tell a run in progress from a request in flight
        release()
        self.assertTrue(w.stop_now())
        self.assertFalse(w.eng.up)

    def test_a_held_engine_that_died_starts_again(self):
        w = engine_wake()
        w.begin()
        w.end()
        w.hold()
        w.eng.up = False
        w.begin()
        self.assertEqual(w.eng.starts, 2)


class PickTests(unittest.TestCase):
    """`wake_early(select=True)`: the person picked this model."""

    class Host(Wake):
        """How the live hosts use Wake: `_early_run` marks its thread, the start command reads the mark."""

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.local, self.seen, self.gate = threading.local(), [], threading.Event()
            self.gate.set()

        def _early_run(self):
            self.local.passive = not self.selecting
            return super()._early_run()

        def _wake(self, keepalive):
            self.gate.wait(10)
            self.seen.append(getattr(self.local, "passive", None))
            if getattr(self.local, "passive", False):
                raise WakeError("Another model is loaded.")
            return super()._wake(keepalive)

    def test_a_page_that_opened_is_told_apart_from_a_pick(self):
        w = engine_wake(self.Host)
        w.wake_early()
        wait_for(lambda: w.seen and not w._early)
        self.assertEqual((w.seen, w.eng.up), ([True], False))
        self.assertNotIn("busy", w.info())  # nobody asked for the model: nothing to explain
        w.wake_early(select=True)
        wait_for(lambda: w.eng.up)
        self.assertEqual(w.seen, [True, False])
        self.assertFalse(w.selecting)  # only that thread is

    def test_an_ordinary_request_is_neither(self):
        w = engine_wake(self.Host)
        w.begin()
        self.assertEqual(w.seen, [None])

    def test_a_pick_during_a_page_wake_gets_its_own_turn(self):
        w = engine_wake(self.Host)
        w.gate.clear()
        w.wake_early()
        for _ in range(3):
            w.wake_early(select=True)
        w.gate.set()
        wait_for(lambda: w.eng.up and not w._early)
        self.assertEqual((w.seen, w.eng.starts), ([True, False], 1))

    def test_a_host_that_only_knows_the_old_way_still_works(self):
        class Old(Wake):
            def _early_run(self):
                self.mark = True
                return super()._early_run()
        w = engine_wake(Old)
        w.wake_early(select=True)
        wait_for(lambda: w.eng.up)
        self.assertTrue(w.mark)

    def test_the_reason_a_pick_failed_is_told_for_a_while(self):
        class Refuses(Wake):
            def _wake(self, keepalive):
                raise WakeError("The cards are reserved.\nPlease retry   later.")
        clock = Clock()
        w = engine_wake(Refuses, clock=clock)
        w.wake_early()
        wait_for(lambda: not w._early)
        self.assertNotIn("busy", w.info())
        w.wake_early(select=True)
        wait_for(lambda: not w._early)
        self.assertEqual(w.info()["busy"], "The cards are reserved. Please retry later.")
        clock.advance(REFUSED_S)
        self.assertNotIn("busy", w.info())


class BusyTests(unittest.TestCase):
    def test_a_model_kept_out_by_a_job_says_so_at_once_and_starts_nothing(self):
        w = engine_wake(BusyWake)
        w.other = "Nano"
        with self.assertRaises(WakeError) as cm:
            w.begin()
        self.assertEqual(str(cm.exception), BUSY)
        for select in (False, True):
            self.assertEqual({k: w.wake_early(select=select)[k] for k in ("state", "busy")}, {"state": "off", "busy": BUSY})
        self.assertEqual((w.eng.starts, w.active), (0, 0))
        w.other = ""
        self.assertNotIn("busy", w.info())
        w.begin()
        self.assertEqual(w.eng.starts, 1)

    def test_a_model_that_is_up_is_never_busy(self):
        w = engine_wake(BusyWake)
        w.eng.up, w.other = True, "Nano"
        w.begin()
        self.assertEqual(w.info(), {"state": "ready", "eta_s": 0})


class HttpTests(Env):
    """The two endpoints another computer can reach."""

    def setUp(self):
        super().setUp()
        self.wake = engine_wake(BusyWake)
        self.rig = Rig(self, wake=self.wake)
        self.token = self.rig.pair().token

    def test_hold_on_renew_and_off(self):
        with self.rig.http(self.token) as h:
            r = h.post("/hold", json={"run": "r1", "on": True, "model": "C:/x.gguf", "argv": ["cmd"]})  # only the two fields are read
            self.assertEqual((r.status_code, r.json()), (200, {"on": True, "expires_s": 120}))
            h.post("/hold", json={"run": "r1", "on": True})
            self.assertEqual((self.wake.held, self.wake.eng.starts), (1, 0))
            for _ in range(2):
                self.assertEqual(h.post("/hold", json={"run": "r1", "on": False}).json()["on"], False)
            self.assertEqual(self.wake.held, 0)

    def test_an_abandoned_hold_runs_out_by_itself(self):
        with self.rig.http(self.token) as h:
            h.post("/hold", json={"run": "r1", "on": True})
        self.rig.clock.advance(HOLD_S)
        wait_for(lambda: self.wake.held == 0)  # the service's own watch, nobody asks

    def test_stopping_the_share_lets_go_of_everything(self):
        with self.rig.http(self.token) as h:
            h.post("/hold", json={"run": "r1", "on": True})
        self.rig.svc.stop()
        self.assertEqual(self.wake.held, 0)

    def test_the_same_rules_as_the_other_endpoints(self):
        for path, good in (("/hold", {"run": "r", "on": True}), ("/wake", {"select": True})):
            with self.subTest(path=path):
                with self.rig.http() as h:
                    self.assertEqual(h.post(path, json=good).status_code, 401)
                with self.rig.http("wrong-token") as h:
                    self.assertEqual(h.post(path, json=good).status_code, 401)
                with self.rig.http(self.token) as h:
                    self.assertEqual(h.get(path).status_code, 405)
                    self.assertEqual(h.post(path, content=b"x" * 5000).status_code, 413)
                    for bad in (b"{", b"[]", b'"on"', b"\xff\xfe", b"[" * 4000):
                        self.assertEqual(h.post(path, content=bad).status_code, 400, bad[:10])
        self.assertEqual((self.wake.held, self.wake.eng.starts), (0, 0))

    def test_too_many_runs_from_one_computer(self):
        with self.rig.http(self.token) as h:
            codes = [h.post("/hold", json={"run": f"r{i}", "on": True}).status_code for i in range(MAX_HOLDS + 1)]
        self.assertEqual(codes, [200] * MAX_HOLDS + [429])
        self.assertEqual(self.wake.held, MAX_HOLDS)

    def test_select_reaches_the_wake_and_nothing_else_does(self):
        with mock.patch.object(self.wake, "wake_early", return_value={"state": "waking", "eta_s": 9}) as early:
            with self.rig.http(self.token) as h:
                self.assertEqual(h.post("/wake", json={"select": True, "model": "x", "path": "C:/x"}).json()["state"], "waking")
                self.assertEqual(early.call_args, mock.call(select=True))
                for body in (b"", b"{}", b'{"select": false}', b'{"select": "yes"}', b'{"select": 1}'):
                    early.reset_mock()
                    self.assertEqual(h.post("/wake", content=body).status_code, 200)
                    self.assertEqual(early.call_args, mock.call(), body)  # a host's own Wake from before build 121 takes no argument

    def test_the_words_reach_the_page_and_the_request(self):
        self.wake.other = "Nano"
        _res, _key, entry = self.pair_and_register()
        with self.rig.http(self.token) as h:
            self.assertEqual(h.get("/status").json()["busy"], BUSY)
            self.assertEqual(h.post("/wake", json={"select": True}).json()["busy"], BUSY)
            for stream in (False, True):
                r = h.post("/v1/chat/completions", json={"messages": [], "stream": stream})
                self.assertEqual((r.status_code, r.json()["error"]), (503, BUSY))
        got = client.remote_status(entry, wake=True, select=True)
        self.assertEqual((got["state"], got["busy"], got["text"]), ("off", BUSY, BUSY))
        provider = make_provider(entry)
        self.addCleanup(provider.close)
        for kw in ({}, {"on_delta": lambda _t: None}):
            t0 = time.monotonic()
            with self.assertRaises(ProviderError) as cm:
                provider.chat([{"role": "user", "content": "hi"}], None, **kw)
            self.assertEqual(str(cm.exception), "TESTBOX: " + BUSY)
            self.assertLess(time.monotonic() - t0, 10)
        self.wake.other = ""
        self.assertNotIn("busy", client.remote_status(entry))

    def test_a_hostile_busy_text_is_one_short_line(self):
        self.wake.busy_text = lambda: "a\r\n\x1b[2J " + "b" * 900
        _res, _key, entry = self.pair_and_register()
        got = client.remote_status(entry)["busy"]
        self.assertLessEqual(len(got), 200)
        self.assertNotIn("\n", got)


class RunHoldTests(Env):
    """The other computer's side, against a real listener."""

    def setUp(self):
        super().setUp()
        self.wake = engine_wake()
        self.rig = Rig(self, wake=self.wake)
        _res, _key, self.entry = self.pair_and_register()
        self.provider = make_provider(self.entry)
        self.addCleanup(self.provider.close)

    def held(self, n):
        wait_for(lambda: self.wake.held == n)

    def test_a_run_holds_lets_go_for_the_person_and_ends(self):
        release = self.provider.hold_run()
        self.held(1)
        self.provider.person_waits(True)
        self.provider.person_waits(True)  # two cards at once
        self.held(0)
        self.provider.person_waits(False)
        time.sleep(0.05)
        self.assertEqual(self.wake.held, 0)
        self.provider.person_waits(False)
        self.held(1)
        release()
        self.assertEqual(self.wake.held, 0)  # release() waits a moment for the last message
        release()
        self.assertEqual((self.wake.held, self.wake.eng.starts), (0, 0))

    def test_a_canceled_run_still_lets_go(self):
        release = self.provider.hold_run()
        self.held(1)
        self.provider._client.close()  # what a cancel does to the client the requests use
        release()
        self.assertEqual(self.wake.held, 0)

    def test_it_renews(self):
        with mock.patch.object(self.rig.svc.holds, "on", wraps=self.rig.svc.holds.on) as on:
            release = self.provider.hold_run(renew_s=0.05)
            wait_for(lambda: on.call_count >= 3)
            release()
        self.assertEqual({c.args[1] for c in on.call_args_list}.__len__(), 1)  # one run id throughout
        self.assertEqual(self.wake.held, 0)

    def test_an_older_host_is_used_as_before(self):
        with mock.patch.object(service, "KNOWN_PATHS", service.KNOWN_PATHS - {"/hold"}):
            release = self.provider.hold_run()
            wait_for(lambda: not self.provider._run_hold._thread.is_alive())  # it gave up after the 404
            self.provider.person_waits(True)
            self.rig.stub.queue("/v1/chat/completions", CHAT)
            self.assertEqual(self.provider.chat([{"role": "user", "content": "hi"}], None).text, "OK")
            release()
        self.assertEqual(self.wake.held, 0)

    def test_a_host_that_is_off_never_slows_the_run(self):
        self.rig.svc.stop()
        t0 = time.monotonic()
        release = self.provider.hold_run()
        self.assertLess(time.monotonic() - t0, 1.0)
        release()
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_an_unpaired_computer_holds_nothing(self):
        self.secrets.data.clear()
        self.provider.hold_run()()
        self.assertEqual(self.wake.held, 0)

    def test_the_agent_holds_for_the_whole_run(self):
        a = agent.Agent(self.provider, SimpleNamespace(), tool_mode="native")
        a.usage = None
        a._finish_card = lambda r: None
        a._emit = lambda *x, **k: None

        def run(_task, _ctx):
            self.held(1)
            return SimpleNamespace(status="done", steps=1, final="", timing=None)
        a._run = run
        a.run("t")
        self.assertEqual(self.wake.held, 0)

    def test_a_question_in_the_terminal_lets_go(self):
        seen = []

        def confirm(_tool, _args, _reason):
            self.held(0)
            seen.append(self.wake.held)
            return True
        ask = TerminalConfirm(confirm)
        self.assertTrue(ask("shell", {}, "why"))  # before the session is open, and for a model without a host
        release = self.provider.hold_run()
        ask.provider = self.provider
        self.held(1)
        self.assertTrue(ask("shell", {}, "why"))
        self.held(1)
        release()
        self.assertEqual(seen, [0, 0])


class SendTests(unittest.TestCase):
    def test_nothing_is_sent_after_the_end_and_a_failure_is_quiet(self):
        sent = []

        def send(on):
            sent.append(on)
            raise RuntimeError("boom")
        done = threading.Event()
        hold = RunHold(send, done.set)
        self.assertTrue(done.wait(5))
        hold.person_waits(True)
        hold.release()
        self.assertEqual(sent, [True])


class CardTests(GuiCase):
    """The app window: a card that waits for the person frees the other computer."""

    def test_a_waiting_card_lets_go_and_the_answer_takes_it_back(self):
        p = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        client.use_secret_store(FakeSecrets())
        self.addCleanup(client.use_secret_store, None)
        wake = engine_wake()
        rig = Rig(self, wake=wake)
        key = client.register_pairing(rig.pair(), host="127.0.0.1", port=rig.port, models_path=self.models)
        self.models.write_text(self.models.read_text(encoding="utf-8").replace('engine = "none"', 'engine = "none"\ntool_mode = "native"'), encoding="utf-8")
        asked = []

        def on_chat(body, _name):
            wait_for(lambda: wake.held == 1)  # the run holds the model whenever it asks it something, before the card and after it
            asked.append(body)
            return body
        rig.svc.on_chat = on_chat
        calls = [{"index": i, "id": f"c{i}", "function": {"name": n, "arguments": a}}  # read first: an unread file is not overwritten
                 for i, (n, a) in enumerate([("read_file", '{"path": "a.txt"}'), ("write_file", '{"path": "a.txt", "content": "new"}')])]
        rig.stub.queue("/v1/chat/completions", *[Sse([("", {"choices": [{"delta": d, "finish_reason": "stop"}]}), ("", "[DONE]")])
                                                 for d in [{"tool_calls": calls}] + [{"content": "Done: a.txt says new."}] * 6])
        listeners = len(self.inst.app.broker._listeners)
        self.run_task("change a.txt", model=key)
        card = wait_for(lambda: self.state()["pending_confirms"])[0]
        wait_for(lambda: wake.held == 0 and wake.active == 0)
        self.assertEqual(self.c.post("/api/confirm", {"id": card["id"], "approved": True})[0], 200)
        self.finish_run()
        self.assertEqual((wake.held, wake.active), (0, 0))
        self.assertGreaterEqual(len(asked), 2)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "new")
        self.assertEqual(len(self.inst.app.broker._listeners), listeners)  # the run's own listener went with it

    def test_a_card_of_something_else_changes_nothing(self):
        told = []
        stop = self.inst.app.runner._free_while_asking("run1", SimpleNamespace(person_waits=told.append))
        note = self.inst.app.broker._notify
        note("pending", {"run": "other", "id": "a"})
        note("resolved", {"run": "run1", "id": "", "approved": True})  # answered by a setting: no card was shown
        note("pending", {"run": "run1", "id": "b"})
        note("resolved", {"run": "run1", "id": "b"})
        note("resolved", {"run": "run1", "id": "b"})
        stop()
        note("pending", {"run": "run1", "id": "c"})
        self.assertEqual(told, [True, False])


class TerminalPickTests(unittest.TestCase):
    """`/model NAME` in the terminal app."""

    def tui(self, wake_answer, running=False):
        from trigami.tui.core import TuiError
        calls, notes, works = [], [], []

        def api(method, path, body):
            calls.append((path, body))
            if path == "/api/model/wake" and wake_answer is None:
                raise TuiError("gone")
            return wake_answer if path == "/api/model/wake" else {"ok": True}
        return SimpleNamespace(backend=SimpleNamespace(api=api, running=running), note=lambda t, k="note": notes.append((t, k)),
                               refresh_status=lambda: None, run_worker=lambda work, **kw: works.append((work, kw)),
                               call_from_thread=lambda fn, *a: fn(*a), calls=calls, notes=notes, works=works)

    def test_a_switch_loads_the_model_off_the_screen_thread_and_says_why_not(self):
        from trigami.tui.app import switch_model
        for answer, extra in (({"state": "off", "busy": BUSY}, [(BUSY, "warn")]), ({"state": "waking"}, []), (None, [])):
            tui = self.tui(answer)
            switch_model(tui, "x")
            self.assertEqual([p for p, _b in tui.calls], ["/api/model"])  # nothing else is asked on the screen's own thread
            (work, kw), = tui.works
            self.assertTrue(kw["thread"])
            work()
            self.assertEqual(tui.calls[1:], [("/api/model/wake", {"model": "x", "select": True})])
            self.assertEqual(tui.notes[1:], extra)

    def test_a_run_in_progress_keeps_its_model(self):
        from trigami.tui.app import switch_model
        tui = self.tui({}, running=True)
        switch_model(tui, "x")
        self.assertEqual(tui.works, [])


class PageTests(unittest.TestCase):
    def app(self, **entries):
        return SimpleNamespace(model="m", registry=lambda: (entries, "", None))

    def test_a_pick_is_passed_on_with_the_words_that_come_back(self):
        from trigami.ui import wake_api
        entry = SimpleNamespace(name="x", pair="host1", wake_start=())
        with mock.patch("trigami.share.client.remote_status",
                        return_value={"ok": True, "state": "off", "eta_s": 0, "text": BUSY, "busy": BUSY}) as rs:
            _s, got = wake_api.post_wake(self.app(x=entry), SimpleNamespace(body={"model": "x", "select": True}))
            rs.assert_called_once_with(entry, wake=True, select=True)
            self.assertEqual((got["state"], got["busy"]), ("off", BUSY))
            _s, got = wake_api.get_wake(self.app(x=entry), SimpleNamespace(body=None, query={"model": "x"}))
            rs.assert_called_with(entry, wake=False)  # the state of the picked model, not of the main one

    def test_a_model_on_this_computer_is_not_started_by_a_pick(self):
        from trigami.ui import wake_api
        w = mock.Mock()
        w.info.return_value = {"state": "off", "eta_s": 0}
        with mock.patch.object(wake_api, "_local_wake", return_value=w):
            _s, got = wake_api.post_wake(self.app(m=SimpleNamespace(pair=None, wake_start=["x"])), SimpleNamespace(body={"select": True}))
        w.wake_early.assert_not_called()
        self.assertEqual(got["state"], "off")

    def test_the_page_code(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "wake.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])
        app = (ROOT / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('renderPin(); updateStatus(); wakeEarly("select"); }', app)  # the picker by the text box; the "Next:" line follows it
        self.assertIn("m.name === pickedModel() && m.remote", app)  # a model on this computer asks nothing: it loads when the person types
        self.assertIn('if (!quiet && pickedModel() === name) wakeEarly("select");', app)  # "Use" on the Models screen


if __name__ == "__main__":
    unittest.main()
