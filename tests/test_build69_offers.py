"""Build 69 (package A7): end-of-task offers and the "Check with me first" switch. No model is called."""
import copy
import unittest

from trigami import hooks, offers, runcard
from trigami.history import add_turn, new_record
from trigami.notify.notifier import kind_for
from trigami.ui import api, chats

LONG = ("I went through the log folder and merged the daily files into 9 monthly archives.\n\n"
        "- 151 daily files were read\n- 9 archives were written\n- nothing was deleted yet\n\n")

# (answer, expected kind or None, expected button labels or None to skip the label check)
CORPUS = [
    # --- real-looking endings that must give an offer or a question
    (LONG + "Say the word and I'll prune the 151 originals.", "offer", ["Yes, prune the 151 originals", "No, keep them"]),
    ("Done. The report is in out/report.md. Want me to email it to the team?", "offer", ["Yes, email it to the team", "No, thanks"]),
    ("I found 3 duplicate photos.\n\nShould I delete the duplicates?", "offer", ["Yes, delete the duplicates", "No, keep them"]),
    ("All tests pass. Let me know if you want me to commit the changes.", "offer", ["Yes, commit the changes", "No, thanks"]),
    ("The backup is ready. If you'd like, I can move it to your external drive.", "offer", ["Yes, move it to my external drive", "No, leave it as it is"]),
    ("Renamed 40 files. I can overwrite the old versions if you want.", "offer", ["Yes, overwrite the old versions", "No, leave them as they are"]),
    ("The cache folder is 4 GB.\n\nWould you like me to clear it?", "offer", ["Yes, clear it", "No, keep it"]),
    ("Everything is sorted. Do you want me to remove the empty folders?", "offer", ["Yes, remove the empty folders", "No, keep them"]),
    ("The draft is saved as draft.docx. Shall I send it to Maria?", "offer", ["Yes, send it to Maria", "No, thanks"]),
    ("Fixed the typo in the title.\n\n**Just say so and I'll fix the other 12 pages too.**", "offer", ["Yes, fix the other 12 pages", "No, thanks"]),
    ("Scan finished: 14 old installers found.\n\nI can delete your old installers. Want me to?", "offer", ["Yes, delete my old installers", "No, keep them"]),
    ("Report is ready.\nTell me if you want me to archive last year's folders.", "offer", ["Yes, archive last year's folders", "No, leave them as they are"]),
    ("Checked the settings. I'd be happy to reset them to the defaults if you say so.", "offer", ["Yes, reset them to the defaults", "No, leave them as they are"]),
    ("The plan is in plan.md. I'll start with the database changes. Sound good?", "offer", ["Yes, go ahead", "No, not now"]),
    ("Done! Should I use SQLite or Postgres for the next step?", "choice", ["SQLite", "Postgres"]),
    ("Both versions work. Do you want me to keep the old file or replace it?", "choice", ["Keep the old file", "Replace it"]),
    ("The folder holds three kinds of files.\n\nWhich folder should I clean first?", "question", []),
    ("I could not find the receipts. What is the name of the shared drive?", "question", []),
    ("Imported the contacts. Let me know which ones you'd like merged.", "question", []),
    ("I see two Johns in the list. Did you mean John Smith?", "question", ["Yes", "No"]),
    ("Fixed. Hope this helps! Let me know if you want me to delete the temp folder.", "offer", ["Yes, delete the temp folder", "No, keep it"]),
    ("Backup finished.\n\nWould you like me to delete the old backups? Hope this helps!", "offer", ["Yes, delete the old backups", "No, keep them"]),
    ("All set. Just let me know and I'll upload the files to your server.", "offer", ["Yes, upload the files to my server", "No, thanks"]),
    ("Merged the branches. Can I push the result?", "offer", ["Yes, push the result", "No, thanks"]),
    # --- must give nothing
    ("Done. The report is in out/report.md.", None, None),
    ("The function returns 4. Hope this helps!", None, None),
    ("That fixes the crash. Let me know if you have any questions.", None, None),
    ("All files were copied. Is there anything else I can help with?", None, None),
    ("The answer is 42. Does that make sense?", None, None),
    ("Here is the summary. Feel free to ask if anything is unclear.", None, None),
    ("It works now. Why did it fail before? The config file was missing a comma, and the loader gave up silently.", None, None),
    ("Wrote the script.\n\n```\nprint('Want me to run this?')\n```", None, None),
    ("The error says \"Should I retry?\" and then stops.", None, None),
    ("Here is what the tool printed:\n\n> Do you want me to continue?", None, None),
    ("Everything is done. Would you like more details?", None, None),
    ("Done. Want me to explain how the merge works?", None, None),
    ("I can explain the options in more detail if you like.", None, None),
    ("Finished. Let me know how it goes!", None, None),
    ("I'm happy to help with anything else. Enjoy!", None, None),
    ("The tests pass. What else can I help you with?", None, None),
    ("Is this what you were looking for?", None, None),
    ("I deleted the 151 originals as you asked. Everything is clean.", None, None),
    ("Pruned the old files. I can't undo that, so the backup is in D:\\backup.", None, None),
    ("The two options are SQLite, Postgres, or MySQL.", None, None),
    ("Next steps: review the diff, run the tests, commit.", None, None),
    ("Done.", None, None),
    ("", None, None),
    ("Thanks for waiting! I hope this helps. Good luck!", None, None),
    ("Result: 12 files. Isn't that great?", None, None),
    ("Copied. Should I also remove the originals from the old drive?", "offer", ["Yes, remove the originals", "No, keep them"]),
    ("Found 2 matches.\n\nWould you like to open the first one?", "offer", ["Yes, open the first one", "No, thanks"]),
    ("It compiled. I can run the tests now if you want.", "offer", ["Yes, run the tests", "No, thanks"]),
    ("Here are the three fixes, in order of risk. I recommend the first.", None, None),
    ("The disk is 90% full. I can free up space by clearing the temp folder.", None, None),
    ("I changed the port to 8080. Why 8080? It is the default for this tool.", None, None),
    ("Updated the readme. Let me know what you think!", None, None),
    ("Sorted the photos by date. Want me to do the same for the videos?", "offer", ["Yes, do the same for the videos", "No, thanks"]),
]


class CorpusTests(unittest.TestCase):
    def test_the_corpus_has_enough_cases(self):
        self.assertGreaterEqual(len(CORPUS), 30)
        self.assertGreaterEqual(sum(1 for c in CORPUS if c[1] is None), 10)

    def test_every_case(self):
        bad = []
        for text, kind, labels in CORPUS:
            got = offers.detect(text)
            if kind is None:
                if got is not None:
                    bad.append(("expected nothing", text[-70:], got))
                continue
            if got is None or got["kind"] != kind:
                bad.append((kind, text[-70:], got))
                continue
            if labels is not None and [b["label"] for b in got["buttons"]] != labels:
                bad.append((labels, text[-70:], [b["label"] for b in got["buttons"]]))
        self.assertEqual(bad, [], f"{len(bad)} of {len(CORPUS)} cases wrong")

    def test_quants_sentence_gives_the_two_named_buttons(self):
        got = offers.detect(LONG + "Say the word and I'll prune the 151 originals.")
        self.assertEqual([b["label"] for b in got["buttons"]], ["Yes, prune the 151 originals", "No, keep them"])
        self.assertEqual([b["answer"] for b in got["buttons"]], ["Yes, prune the 151 originals.", "No, keep them."])

    def test_labels_are_short_and_plain(self):
        long_act = "reorganize every photograph in the vacation folder by date and camera model and then rename them all"
        got = offers.detect(f"Done. Want me to {long_act}?")
        for b in got["buttons"]:
            self.assertLessEqual(len(b["label"]), offers.MAX_LABEL + 5)
        self.assertLessEqual(len(got["buttons"]), 2)

    def test_a_card_block_after_the_offer_does_not_hide_it(self):
        text = "Done. Should I delete the duplicates?\n\n```trigami-card\n{\"not_verified\": [\"x\"]}\n```"
        self.assertEqual(offers.detect(text)["kind"], "offer")

    def test_garbage_never_raises(self):
        for v in (None, 5, [], {}, "\x00\x01?", "?" * 5000, "a. " * 3000):
            offers.detect(v)


class MarkTests(unittest.TestCase):
    def summary(self, final, status="done"):
        card = runcard.build_card(status, 5, 12.0, {}, {})
        return {"run": "r1", "status": status, "final": final, "steps": 5, "card": card}

    def test_an_offer_turns_the_card_into_needs_you_and_the_real_alert_and_chat_mark_follow(self):
        s = self.summary(LONG + "Say the word and I'll prune the 151 originals.")
        self.assertEqual(s["card"]["state"], "finished")
        self.assertTrue(offers.mark(s))
        self.assertEqual(s["card"]["state"], "needs_you")
        self.assertEqual(s["card"]["label"], "Finished, needs you")
        self.assertIn("prune the 151 originals", s["card"]["next_steps"][0])
        self.assertEqual(kind_for(s), "run_needs_you")  # the existing "Done, needs you" alert
        self.assertIsNotNone(runcard.clean_card(copy.deepcopy(s["card"])))  # survives the save
        rec = new_record("m", "w")
        add_turn(rec, "task", s["final"], s["status"], 5, [], None, s["card"], "m", "r1")
        self.assertTrue(chats.needs_you(rec))  # the chat is marked

    def test_no_offer_leaves_the_card_alone(self):
        s = self.summary("All done. Hope this helps!")
        before = copy.deepcopy(s["card"])
        self.assertFalse(offers.mark(s))
        self.assertEqual(s["card"], before)

    def test_only_a_finished_run_is_marked(self):
        for status in ("budget", "canceled", "provider_error"):
            s = self.summary("Should I delete the duplicates?", status)
            self.assertFalse(offers.mark(s))
            self.assertNotEqual(s["card"]["state"], "needs_you")

    def test_a_card_that_already_needs_you_is_kept(self):
        s = self.summary("Should I delete the duplicates?")
        s["card"] = runcard.build_card("done", 3, 4.0, {"next_steps": ["Log in first"]}, {})
        self.assertFalse(offers.mark(s))
        self.assertEqual(s["card"]["next_steps"], ["Log in first"])

    def test_bad_summaries_never_raise(self):
        for s in (None, {}, {"status": "done"}, {"status": "done", "card": "x", "final": "?"}, {"status": "done", "card": None}):
            self.assertFalse(offers.mark(s))


class CheckFirstTests(unittest.TestCase):
    def setUp(self):
        hooks.register("extra_context", offers._extra_context)  # another test file may have cleared the bus
        offers.set_check_first(False)
        self.addCleanup(offers.set_check_first, False)

    def test_off_by_default_adds_nothing(self):
        self.assertFalse(offers.check_first())
        self.assertNotIn(offers.CHECK_FIRST_LINE, hooks.extra_context(run="r", task="clean up the logs"))

    def test_on_adds_the_line_to_the_next_task_only(self):
        offers.set_check_first(True)
        first = hooks.extra_context(run="r1", task="clean up the logs")
        self.assertIn("check with them first", first)
        self.assertFalse(offers.check_first())  # one task
        self.assertNotIn("check with them first", hooks.extra_context(run="r2", task="again"))

    def test_the_line_is_within_the_hook_cap_and_plain(self):
        line = offers.check_first_line()
        self.assertLess(len(line), hooks.EXTRA_CONTEXT_EACH_MAX)
        self.assertTrue(line.isascii())

    def test_the_example_question_in_the_line_is_caught_by_the_detector(self):
        got = offers.detect("I counted 151 old logs. " + offers.CHECK_FIRST_EXAMPLE)
        self.assertEqual([b["label"] for b in got["buttons"]], ["Yes, delete the 151 old logs", "No, keep them"])

    def test_the_line_asks_for_the_question_last_and_no_changes_yet(self):
        line = offers.check_first_line().lower()
        for word in ("delete", "overwrite", "move", "last sentence"):
            self.assertIn(word, line)


class RouteTests(unittest.TestCase):
    class App:
        def __init__(self, rec):
            self.chats = type("C", (), {"record": rec, "get": lambda s, sid: rec})()

    def setUp(self):
        offers.set_check_first(False)
        self.addCleanup(offers.set_check_first, False)

    def rec(self, *finals):
        r = new_record("m", "w")
        for i, f in enumerate(finals):
            add_turn(r, f"t{i}", f, "done", 1, [], None, None, "m", f"0123456789a{i}")
        return r

    def call(self, app, method, path, query=None, body=None):
        return api.dispatch(app, api.Request(method, path, query or {}, body))

    def test_routes_are_registered(self):
        paths = {(m, p.pattern) for m, p, _f, _n in api.ROUTES}
        self.assertIn(("GET", "/api/offers"), paths)
        self.assertIn(("PUT", "/api/offers/check-first"), paths)

    def test_the_last_answer_gives_the_offer(self):
        app = self.App(self.rec("Old. Should I delete the duplicates?", "Done. Say the word and I'll prune the 151 originals."))
        status, body = self.call(app, "GET", "/api/offers", {"chat": "abc"})
        self.assertEqual(status, 200)
        self.assertEqual(body["offer"]["buttons"][0]["label"], "Yes, prune the 151 originals")
        self.assertEqual(body["run"], "0123456789a1")

    def test_an_answered_offer_is_gone(self):
        app = self.App(self.rec("Should I delete the duplicates?", "Done. The duplicates are deleted."))
        self.assertIsNone(self.call(app, "GET", "/api/offers")[1]["offer"])

    def test_no_turns_and_a_bad_id(self):
        self.assertIsNone(self.call(self.App(new_record("m", "w")), "GET", "/api/offers")[1]["offer"])
        from trigami.ui.store import ApiError
        with self.assertRaises(ApiError):
            self.call(self.App(None), "GET", "/api/offers", {"chat": "../x"})

    def test_the_switch_route(self):
        app = self.App(None)
        self.assertEqual(self.call(app, "GET", "/api/offers/check-first")[1], {"on": False})
        self.assertEqual(self.call(app, "PUT", "/api/offers/check-first", None, {"on": True})[1], {"on": True})
        self.assertTrue(offers.check_first())
        from trigami.ui.store import ApiError
        with self.assertRaises(ApiError):
            self.call(app, "PUT", "/api/offers/check-first", None, {"on": "yes"})


if __name__ == "__main__":
    unittest.main()
