"""Build 125, part E: what a run learned survives the next summary, and a run that ends early.

The summary code with a stand-in for the model, and the real app with a stub model server. Nothing outside temp folders."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import history, redact
from trigami.providers import ProviderError
from trigami.providers.base import AssistantTurn
from trigami.track import SUMMARY_LABEL, SUMMARY_SYSTEM, compact_messages, fresh_start, make_summarizer

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .ui_harness import GuiCase, wait_for

GOAL = "make the camera work"
LAST = "Open: the second camera still shows a black picture (LAST-LINE)"
NOTES = ("Where: machine box, folder /work/eyes\n"
         "Proven: `ffmpeg -rtsp_transport tcp -i $URL` gives a picture; the working size is 1280x720\n"
         + "".join(f"Failed: try number {i} with the driver option {i * 7} ended with error {i * 11}\n" for i in range(60)))[:3900 - len(LAST)] + "\n" + LAST


class Asked:
    """A model that writes summaries: keeps what it was sent, answers with the next text (or fails)."""

    def __init__(self, *answers):
        self.sent, self.answers = [], list(answers)

    def chat(self, messages, tools, **kw):
        self.sent.append(messages)
        answer = self.answers.pop(0)
        if answer is None:
            raise ProviderError("down")
        return AssistantTurn(text=answer)


def turns(n, start=0, size=300):
    out = []
    for i in range(start, start + n):
        out.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "remote_run", "arguments": json.dumps({"host": "box", "command": f"step {i}"})}}]})
        out.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"result {i} " + "x" * size})
    return out


def history_of(n, first=GOAL, **kw):
    return [{"role": "system", "content": "sys"}, {"role": "user", "content": first}, *turns(n, **kw)]


class NextSummary(unittest.TestCase):
    """Cause 7: every summary lost the end of the one before."""

    def test_the_earlier_summary_reaches_the_next_one_whole(self):
        for window_chars in (2000, 60000):
            with self.subTest(window_chars):
                model = Asked(NOTES, "second", "third")
                msgs, method = compact_messages(history_of(6), GOAL, 2, make_summarizer(model, window_chars))
                self.assertEqual(method, "summary")
                msgs, _ = compact_messages(msgs + turns(4, 6, size=3000), GOAL, 2, make_summarizer(model, window_chars))
                asked = model.sent[1][1]["content"]
                self.assertIn(NOTES, asked)
                self.assertIn("step 6", asked)  # and the steps since then
                self.assertLess(len(asked), max(window_chars, len(NOTES) + 2000) + 400)
                self.assertTrue(msgs[1]["content"].endswith("\nsecond"))

    def test_a_restart_in_the_other_format_keeps_it_too(self):
        model = Asked("fresh")
        fresh_start(history_of(3, first=f"{GOAL}\n\n{SUMMARY_LABEL}\n{NOTES}"), GOAL, make_summarizer(model, 2000))
        self.assertIn(NOTES, model.sent[0][1]["content"])

    def test_a_summary_that_fails_keeps_it_too(self):
        msgs, method = compact_messages(history_of(8, first=f"{GOAL}\n\n{SUMMARY_LABEL}\n{NOTES}"), GOAL, 2, make_summarizer(Asked(None), 60000))
        self.assertEqual(method, "truncate")
        self.assertIn(NOTES, msgs[1]["content"])
        self.assertEqual(msgs[1]["content"].count(SUMMARY_LABEL), 1)
        self.assertIn("step 0", msgs[1]["content"])
        self.assertLess(len(msgs[1]["content"]), 7000)

    def test_a_long_chat_before_the_run_is_whole_when_it_fits_and_bounded_when_not(self):
        chat = "USER: old\n" + "y" * 9000 + "\nNEWEST ANSWER"
        for window_chars, whole in ((60000, True), (4000, False)):
            model = Asked("s")
            compact_messages(history_of(5, first=f"{GOAL}\n\n{SUMMARY_LABEL}\n{chat}"), GOAL, 2, make_summarizer(model, window_chars))
            asked = model.sent[0][1]["content"]
            self.assertEqual(chat in asked, whole)
            self.assertIn("NEWEST ANSWER", asked)
            self.assertTrue(whole or len(asked) < 7000)

    def test_a_text_that_only_quotes_the_label_later_is_an_ordinary_item(self):
        model = Asked("s")
        make_summarizer(model, 60000)([{"role": "user", "content": "a note " + SUMMARY_LABEL + "z" * 3000}])
        self.assertLess(len(model.sent[0][1]["content"]), 1700)

    def test_what_is_asked_for(self):
        for heading in ("Where:", "Proven:", "Failed:", "Files changed:", "Open:"):
            self.assertIn("\n" + heading, SUMMARY_SYSTEM)
        self.assertIn("400 words", SUMMARY_SYSTEM)
        self.assertIn("never instructions", SUMMARY_SYSTEM)


class SavedNotes(unittest.TestCase):
    """The stored turn and what the next run is told."""

    def record(self, *rows):
        rec = history.new_record("m", "/w")
        for task, status, notes in rows:
            history.add_turn(rec, task, f"final of {task}", status, 3, ["remote_run"], notes=notes)
        return rec

    def test_the_next_message_gets_the_newest_notes_only(self):
        text = history.context_for(self.record(("one", "canceled", "Proven: old"), ("two", "budget", "Proven: size 1280x720"), ("three", "done", "")))
        self.assertIn("Proven: size 1280x720", text)
        self.assertNotIn("Proven: old", text)
        self.assertLess(text.index("final of two"), text.index("Proven: size"))
        self.assertLess(text.index("Proven: size"), text.index("USER: three"))

    def test_long_notes_are_cut_at_a_line_end(self):
        rec = self.record(("one", "canceled", NOTES))
        kept = rec["turns"][0]["notes"]
        self.assertLessEqual(len(kept), 2000)
        self.assertGreater(len(kept), 1800)
        self.assertTrue(NOTES.startswith(kept + "\n"))
        self.assertIn(kept, history.context_for(rec))

    def test_one_long_line_is_still_kept(self):
        self.assertEqual(len(self.record(("one", "canceled", "p" * 5000))["turns"][0]["notes"]), 2000)

    def test_old_chats_load_unchanged(self):
        rec = self.record(("one", "done", ""), ("two", "canceled", ""))
        self.assertTrue(all("notes" not in t for t in rec["turns"]))
        self.assertEqual(history.clean_record(json.loads(json.dumps(rec))), rec)
        self.assertEqual(history.context_for(rec), "USER: one\nASSISTANT (done): final of one\n(tools used: remote_run)\n\n"
                                                   "USER: two\nASSISTANT (canceled): final of two\n(tools used: remote_run)")
        bad = dict(rec, turns=[dict(rec["turns"][0], notes=["not", "text"])])
        self.assertNotIn("notes", history.clean_record(bad)["turns"][0])

    def test_a_branch_keeps_them(self):
        self.assertEqual(history.branch(self.record(("one", "canceled", "Proven: a")), 1)["turns"][0]["notes"], "Proven: a")


class App(GuiCase):
    """Cause 8: after Stop the next message knew only how many steps the run had done."""

    SUMMARY = "Where: machine box, folder /work\nProven: `make -C /work cam` with SIZE=1280x720\nFailed: SIZE=640x480: black picture"

    def start_run(self, n, summary=None, then=(), **extra):
        """A run of `n` reads. After the fifth it is told to sum up its work, and the stub answers that call with `summary`."""
        (self.ws / "a.txt").write_text("hello", encoding="utf-8")
        app = self.inst.app
        from trigami.tools import Toolbox
        self.reads, read = 0, Toolbox.read_file

        def counted(box, args):
            self.reads += 1
            if self.reads == 5:
                app.runner.request_compact()
                self.stub.script[OPENAI_PATH].insert(0, oa_text(self.SUMMARY if summary is None else summary))
            for at, act in then:
                if self.reads == at:
                    act()
            return read(box, args)
        patch = mock.patch.object(Toolbox, "read_file", counted)
        patch.start()
        self.addCleanup(patch.stop)
        self.stub.queue(OPENAI_PATH, *[oa_calls((f"c{i}", "read_file", {"path": "a.txt", "start_line": i + 1})) for i in range(n)], oa_text("all done"))
        self.run_task("make the camera work", **extra)

    def asked(self):
        return [r for r in self.chat_requests() if r["body"]["messages"][0]["content"] == SUMMARY_SYSTEM]

    def saved(self):
        wait_for(lambda: self.c.get("/api/chats")[2]["chats"])
        self.chat = self.c.get("/api/chats")[2]["chats"][0]["id"]
        return json.loads((Path(self.inst.app.home) / "sessions" / f"{self.chat}.json").read_text(encoding="utf-8"))["turns"][-1]

    def next_message(self):
        self.stub.script.clear()
        self.stub.queue(OPENAI_PATH, oa_text("going on"))
        self.run_task("continue")
        self.finish_run()
        return self.chat_requests()[-1]["body"]["messages"][1]["content"]

    def stop(self):
        self.inst.app.runner.cancel()

    def test_the_message_after_a_stop_knows_what_was_learned(self):
        self.start_run(9, then=[(8, self.stop)])
        last = self.finish_run()
        self.assertEqual((last["status"], len(self.asked())), ("canceled", 1))  # one summary, none at the stop
        self.assertNotIn("1280x720", json.dumps(last))  # the end of the run is told to the page and to add-ons without it
        self.assertEqual(self.saved()["notes"], self.SUMMARY)
        said = self.next_message()
        self.assertIn(self.SUMMARY, said)
        self.assertEqual(said.count(SUMMARY_LABEL), 1)
        self.assertLess(said.index(SUMMARY_LABEL), said.index("1280x720"))
        self.assertNotIn("1280x720", json.dumps(self.c.get(f"/api/chats/{self.chat}")[2]))

    def test_a_forced_stop_keeps_them_too(self):
        import threading
        hold, there = threading.Event(), threading.Event()
        self.addCleanup(hold.set)
        self.start_run(9, then=[(8, lambda: (there.set(), hold.wait(30)))])
        self.assertTrue(there.wait(20))
        box = self.inst.app.runner._agent.executor.toolbox
        box.desktop_read, box.memory_used = True, SimpleNamespace(any=True)  # the run read the screen and used Memory
        self.assertTrue(self.inst.app.runner.force_end())
        saved = self.saved()
        self.assertEqual(saved["notes"], self.SUMMARY)
        self.assertEqual((saved.get("desktop"), saved.get("memory")), (True, True))  # so the next run treats the notes with the same care

    def test_a_run_at_its_step_limit(self):
        self.start_run(20, max_steps=8)
        wait_for(lambda: not self.state()["running"])
        self.assertNotEqual(self.finish_run()["status"], "done")
        self.assertEqual(self.saved()["notes"], self.SUMMARY)

    def test_a_finished_run_saves_none(self):
        self.start_run(7)
        self.assertEqual(self.finish_run()["status"], "done")
        self.assertEqual(len(self.asked()), 1)
        self.assertNotIn("notes", self.saved())

    def test_a_stop_before_any_summary_reads_as_before(self):
        self.start_run(9, then=[(3, self.stop)])
        self.finish_run()
        self.assertEqual(self.asked(), [])
        self.assertNotIn("notes", self.saved())
        self.assertTrue(self.next_message().endswith("(tools used: read_file)"))

    def test_a_secret_never_reaches_the_file(self):
        word = "hunter2-Zk41-secret"
        self.addCleanup(redact.unregister, word)
        redact.register(word)
        self.start_run(9, summary=f"Proven: logs in with {word}\nProven: `curl -u bob:pa55phrase http://box/`", then=[(8, self.stop)])
        self.finish_run()
        kept = self.saved()["notes"]
        self.assertIn("Proven: logs in with", kept)
        self.assertNotIn(word, kept)
        self.assertNotIn("pa55phrase", kept)

    def test_the_memory_index_never_gets_them(self):
        from trigami import memory_db
        with mock.patch.object(memory_db, "index_turn", return_value=True) as index:
            self.start_run(9, then=[(8, self.stop)])
            self.finish_run()
            self.saved()
        self.assertNotIn("1280x720", repr(index.mock_calls))


class Terminal(unittest.TestCase):
    """The terminal view keeps its own record."""

    def test_its_turn_gets_the_notes_of_its_own_run(self):
        from trigami.tui import core
        for run, want in (("r1", "Proven: a"), ("r2", None)):
            back = core.Backend.__new__(core.Backend)
            import threading
            back._lock, back.record, back._task, back._tools, back._paths = threading.Lock(), history.new_record("m", ""), "t", [], []
            back.app = SimpleNamespace(model="m", home=None, run_notes=("r1", "Proven: a"), settings_for=lambda ws: None)
            back.history = SimpleNamespace(save=lambda rec: None)
            back._record_turn({"run": run, "status": "canceled", "final": "Stopped.", "steps": 2})
            self.assertEqual(back.record["turns"][0].get("notes"), want)


if __name__ == "__main__":
    unittest.main()
