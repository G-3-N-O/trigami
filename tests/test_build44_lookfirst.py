"""Build 44 part D: look first (the note on the first message), the live check at the end, and the shell-tool truth."""

import unittest
from dataclasses import replace
from types import SimpleNamespace

from trigami import lookfirst
from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.executor import Executor, ToolResult
from trigami.lookfirst import LookFirstHook, add_note, build_note, detect, safe_get_url, scan_services
from trigami.policy import ALLOW, CONFIRM, DENY, Decision, Policy
from trigami.textmode import system_prompt
from trigami.tools import Toolbox
from trigami.track import SUMMARY_LABEL, Hook, HookList, ModelCallCtx

from .gate_helpers import GateCase, ScriptProvider, call, say

CALC = "Build a small command-line calculator in Python with unit tests"
CALC_LONG = ("Build a small command-line calculator in Python in a folder named calc_app2: calc.py holds a function evaluate(expr) "
             "that parses and evaluates an arithmetic expression string with +, -, *, /, parentheses, unary minus, decimals; "
             "test_calc.py holds unittest tests. Run the tests with the embedded interpreter .python\\python.exe "
             "(python on PATH is a stub). Touch nothing outside calc_app2.")
BUG = ("The unit tests in test_pager.py fail. Find the bug in pager.py and fix it in pager.py (do not change test_pager.py). "
       "Run the tests with the embedded interpreter .python\\python.exe -m unittest (python on PATH is a stub) and report the exact result.")
NOTES = "a command-line note-taker: notes.py with add, list and search backed by a JSON file, with unit tests; then a README"
STOCK = "Write a script that prints the top 5 trending symbols from Stocktwits public trending data"


class DetectTests(unittest.TestCase):
    def test_the_three_benchmark_tasks_are_not_detected(self):
        for t in (CALC, CALC_LONG, BUG, NOTES, "Fix the typo in README.md and update config.toml", "Edit notes.py and calc.py"):
            with self.subTest(task=t[:40]):
                self.assertEqual(detect(t), [])

    def test_no_rig_score_task_is_detected(self):
        from trigami.rigscore import tasks
        self.assertTrue(tasks.TASKS)
        for t in tasks.TASKS:
            with self.subTest(task=t["id"]):
                self.assertEqual(detect(t["prompt"]), [])

    def test_stocktwits_phrase_is_detected(self):
        self.assertEqual(detect(STOCK), ["stocktwits"])

    def test_sams_exact_wording_with_a_trailing_apostrophe_is_detected(self):
        sam = "Write a script that prints the top 5 trending symbols from Stocktwits' public trending data"
        self.assertEqual(detect(sam), ["stocktwits"])
        self.assertEqual(detect(sam + ". Run it with the embedded interpreter .python\\python.exe and show me the output."), ["stocktwits"])
        self.assertEqual(detect("Use Reddit's public API to list posts"), ["reddit"])

    def test_addresses_domains_and_phrases(self):
        self.assertEqual(detect("Read https://api.stocktwits.com/api/2/trending/symbols.json and print it"), ["api.stocktwits.com"])
        self.assertEqual(detect("print the title of news.ycombinator.com"), ["news.ycombinator.com"])
        self.assertIn("reddit", detect("Use my account on Reddit to list my saved posts"))
        self.assertIn("github", detect("Use GitHub's API to count my repos"))
        self.assertIn("hacker news", detect("scrape Hacker News for the top story"))

    def test_local_private_and_file_like_names_are_ignored(self):
        for t in ("Open http://localhost:8000/ and http://127.0.0.1:5000/x", "serve on http://192.168.1.20/ and http://10.0.0.5:9/",
                  "http://printer.local/status", "see calc.py, notes.py, config.toml, README.md, data.json, run.sh, a.zip, x.exe",
                  "e.g. use a dict, i.e. a map", "https://example.com/page and www.example.org"):
            with self.subTest(task=t):
                self.assertEqual(detect(t), [])

    def test_capped_and_deduplicated(self):
        t = "use a.com b.com c.com d.com e.com f.com a.com".replace("a.com", "aa.com").replace("b.com", "bb.com")
        self.assertLessEqual(len(detect(t)), lookfirst.MAX_NAMES)
        self.assertEqual(detect("aa.com and aa.com"), ["aa.com"])


class NoteTests(unittest.TestCase):
    def test_note_follows_the_tools_the_run_has(self):
        both = build_note(["x.com"], True, ["fetch_url", "web_search"])
        self.assertIn("browse tool at Look level", both)
        self.assertIn("fetch_url / web_search", both)
        self.assertIn("login only if", both)
        off = build_note(["x.com"], False, ["fetch_url"])
        self.assertIn("Browsing is off", off)
        self.assertNotIn("browse tool", off)
        self.assertEqual(build_note(["x.com"], False, []), "")
        self.assertEqual(build_note([], True, ["fetch_url"]), "")
        self.assertLess(len(both.split()), 90)  # short: it rides on one message

    def test_note_goes_before_the_resume_summary_and_only_once(self):
        note = build_note(["x.com"], True, [])
        body = f"do it\n\n{SUMMARY_LABEL}\nearlier notes"
        out = add_note(body, note)
        self.assertLess(out.index(lookfirst.NOTE_MARK), out.index(SUMMARY_LABEL))
        self.assertTrue(out.endswith("earlier notes"))
        self.assertEqual(add_note(out, note), out)
        self.assertEqual(lookfirst.task_part(out), "do it")


class ShellTruthTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tb = Toolbox(self._tmp.name, trust_env=False)

    def test_shell_tool_description_states_the_truth_for_native_and_text_mode(self):
        desc = self.tb.specs["shell"].description
        for text in (desc, system_prompt(self.tb)):
            self.assertIn("starts in the project root", text)
            self.assertIn("cd does not persist", text)
            self.assertIn(".python\\python.exe relative to the project root", text)
        self.assertIn("shell", [s["function"]["name"] if "function" in s else s.get("name") for s in self.tb.schemas()])


class FakeExecutor:
    def __init__(self, status="ok", text="HTTP 200\nbody"):
        self.status, self.text = status, text
        self.asked, self.ran, self.last_decision = [], [], None

    def confirm(self, tool, args, reason):
        self.asked.append((tool, args, reason))
        return self.answer

    answer = True

    def run(self, name, args, origin="", harness_command=False):
        self.ran.append((name, args))
        return ToolResult(self.status, self.text)

    def _audit(self, *a, **k):
        return True


def fake_policy(brave=False, verdict=ALLOW):
    return SimpleNamespace(settings=SimpleNamespace(braveheart=brave), browse_worker=None, browse_level=lambda: "off",
                           check=lambda tool, args: Decision(verdict, "x"))


def make_hook(files, *, brave=False, verdict=ALLOW, can_ask=True, status="ok", text="HTTP 200\nbody", answer=True):
    ex = FakeExecutor(status, text)
    ex.answer = answer
    reports = []
    hook = LookFirstHook(ex, fake_policy(brave, verdict), SimpleNamespace(specs={}), can_ask=can_ask,
                         report=lambda state, services: reports.append((state, services)))
    hook.files = dict(files)
    return hook, ex, reports


CODE = {"bot.py": 'import requests\nr = requests.get("https://api.stocktwits.com/api/2/trending/symbols.json")\n'}
CTX = ModelCallCtx(3, 10, [], None)


class ScanTests(unittest.TestCase):
    def test_only_real_calls_in_delivered_code_count(self):
        files = {
            "bot.py": '# see https://docs.python.org/3/\nurl = "https://api.stocktwits.com/x"\nlocal = "http://localhost:8000/a"\n',
            "test_bot.py": 'U = "https://mock.example.net/x"\n',
            "README.md": "see https://reddit.com/",
            "tests/test_x.py": 'U = "https://other.com/"\n',
            "web.js": 'fetch("https://api.coingecko.com/api/v3/ping")\nconst ns = "http://www.w3.org/2000/svg"\n',
            "lan.py": 'u = "http://192.168.1.4/x"\n',
        }
        self.assertEqual(scan_services(files), {"api.stocktwits.com": ["https://api.stocktwits.com/x"],
                                                "api.coingecko.com": ["https://api.coingecko.com/api/v3/ping"]})

    def test_safe_get_url_is_concrete_and_read_only(self):
        self.assertEqual(safe_get_url("a.com", ["https://a.com/v1/items?limit=5"]), "https://a.com/v1/items")  # the query is always dropped
        self.assertEqual(safe_get_url("a.com", ["https://a.com/v1/{id}/items"]), "https://a.com/")
        self.assertEqual(safe_get_url("a.com", ["https://a.com/api/delete_all"]), "https://a.com/")
        self.assertEqual(safe_get_url("a.com", ["https://a.com/v1/user/logout"]), "https://a.com/")
        self.assertEqual(safe_get_url("a.com", ["https://a.com/v1/x?api_key=abc&n=1"]), "https://a.com/v1/x")
        self.assertEqual(safe_get_url("a.com", ["http://u:p@a.com/x"]), "http://a.com/")
        self.assertEqual(safe_get_url("a.com", ["https://a.com/%s/x"]), "https://a.com/")


class LiveCheckTests(unittest.TestCase):
    def test_braveheart_makes_one_get_without_a_card(self):
        hook, ex, reports = make_hook(CODE, brave=True)
        hook.on_finish(CTX)
        self.assertEqual(ex.asked, [])
        self.assertEqual(ex.ran, [("fetch_url", {"url": "https://api.stocktwits.com/api/2/trending/symbols.json"})])
        self.assertEqual(reports, [("done", ["api.stocktwits.com"])])

    def test_without_braveheart_a_locked_card_asks_first_and_names_the_request(self):
        hook, ex, reports = make_hook(CODE)
        hook.on_finish(CTX)
        self.assertEqual(len(ex.asked), 1)
        self.assertIn("GET https://api.stocktwits.com/", ex.asked[0][2])
        self.assertIn("nothing is posted", ex.asked[0][2])
        self.assertTrue(ex.last_decision.locked)
        self.assertEqual(ex.last_decision.rule, "livecheck.ask")
        self.assertEqual(len(ex.ran), 1)
        self.assertEqual(reports, [("done", ["api.stocktwits.com"])])

    def test_declined_card_makes_no_request_and_is_skipped(self):
        hook, ex, reports = make_hook(CODE, answer=False)
        hook.on_finish(CTX)
        self.assertEqual(ex.ran, [])
        self.assertEqual(reports, [("skipped", ["api.stocktwits.com"])])

    def test_the_web_policys_own_card_is_the_only_card(self):
        hook, ex, reports = make_hook(CODE, verdict=CONFIRM)
        hook.on_finish(CTX)
        self.assertEqual(ex.asked, [])  # executor.run (the real one) shows the policy's card
        self.assertEqual(len(ex.ran), 1)

    def test_a_declined_policy_card_is_skipped(self):
        hook, ex, reports = make_hook(CODE, verdict=CONFIRM, status="declined", text="DECLINED: no")
        hook.on_finish(CTX)
        self.assertEqual(reports, [("skipped", ["api.stocktwits.com"])])

    def test_denied_request_is_not_possible_and_nothing_runs(self):
        hook, ex, reports = make_hook(CODE, brave=True, verdict=DENY)
        hook.on_finish(CTX)
        self.assertEqual(ex.ran, [])
        self.assertEqual(reports, [("not_possible", ["api.stocktwits.com"])])

    def test_error_status_or_bad_reply_is_failed(self):
        for text in ("HTTP 503\nbusy", "HTTP 404\nnope"):
            hook, ex, reports = make_hook(CODE, brave=True, text=text)
            hook.on_finish(CTX)
            self.assertEqual(reports, [("failed", ["api.stocktwits.com"])], text)
        hook, ex, reports = make_hook(CODE, brave=True, text="error: fetch failed: ConnectError")
        hook.on_finish(CTX)
        self.assertEqual(reports[0][0], "failed")

    def test_risky_words_match_whole_words_only(self):
        for ok in ("https://a.com/assets/list", "https://a.com/v1/address", "https://a.com/output", "https://a.com/reddit/top",
                   "https://a.com/api/2/trending/symbols.json"):
            self.assertEqual(safe_get_url("a.com", [ok]), ok, ok)
        for bad in ("https://a.com/api/clear", "https://a.com/kill", "https://a.com/v1/run", "https://a.com/login",
                    "https://a.com/orders/delete"):
            self.assertEqual(safe_get_url("a.com", [bad]), "https://a.com/", bad)

    def test_a_4xx_on_the_front_address_is_not_checked_rather_than_failed(self):
        code = {"app.py": "import urllib.request\nurllib.request.urlopen('https://api.example-svc.com/v1/run')\n"}
        hook, ex, reports = make_hook(code, brave=True, text="HTTP 404\nnot found")
        hook.on_finish(CTX)
        self.assertEqual(reports[0][0], "not_possible")

    def test_hands_off_run_without_braveheart_never_asks(self):
        hook, ex, reports = make_hook(CODE, can_ask=False)
        hook.on_finish(CTX)
        self.assertEqual((ex.asked, ex.ran), ([], []))
        self.assertEqual(reports, [("skipped", ["api.stocktwits.com"])])

    def test_hands_off_braveheart_run_still_makes_the_get(self):
        hook, ex, reports = make_hook(CODE, brave=True, can_ask=False)
        hook.on_finish(CTX)
        self.assertEqual(ex.asked, [])
        self.assertEqual(reports[0][0], "done")

    def test_no_service_in_the_code_does_nothing(self):
        hook, ex, reports = make_hook({"calc.py": "print(1)\n", "README.md": "see https://x.com"}, brave=True)
        hook.on_finish(CTX)
        self.assertEqual((ex.asked, ex.ran, reports), ([], [], []))

    def test_a_real_answer_during_the_run_is_already_a_live_fact(self):
        hook, ex, reports = make_hook({})
        hook.after_tool_call(SimpleNamespace(step=1, name="write_file", status="ok", text="wrote", args={"path": "bot.py", "content": CODE["bot.py"]}))
        hook.after_tool_call(SimpleNamespace(step=2, name="fetch_url", status="ok", text="HTTP 200\n{}",
                                             args={"url": "https://api.stocktwits.com/api/2/trending/symbols.json"}))
        hook.on_finish(CTX)
        self.assertEqual((ex.asked, ex.ran), ([], []))
        self.assertEqual(reports, [("done", ["api.stocktwits.com"])])

    def test_a_failed_look_is_not_a_live_fact(self):
        hook, ex, reports = make_hook({})
        hook.after_tool_call(SimpleNamespace(step=1, name="write_file", status="ok", text="wrote", args={"path": "bot.py", "content": CODE["bot.py"]}))
        hook.after_tool_call(SimpleNamespace(step=2, name="fetch_url", status="ok", text="HTTP 500\noops",
                                             args={"url": "https://api.stocktwits.com/x"}))
        hook.on_finish(CTX)
        self.assertEqual(len(ex.asked), 1)

    def test_runs_once_and_appended_files_are_joined(self):
        hook, ex, reports = make_hook({}, brave=True)
        for content, app in (("import requests\n", False), ('requests.get("https://api.x.org/v1/a")\n', True)):
            hook.after_tool_call(SimpleNamespace(step=1, name="write_file", status="ok", text="wrote",
                                                 args={"path": "a.py", "content": content, "append": app}))
        hook.on_finish(CTX)
        hook.on_finish(CTX)
        self.assertEqual(len(ex.ran), 1)
        self.assertEqual(reports, [("done", ["api.x.org"])])

    def test_at_most_three_hosts_are_checked_in_one_card(self):
        files = {"a.py": "\n".join(f'u{i} = "https://h{i}.org/p"' for i in range(5))}
        hook, ex, reports = make_hook(files)
        hook.on_finish(CTX)
        self.assertEqual(len(ex.asked), 1)
        self.assertEqual(len(ex.ran), lookfirst.MAX_LIVE_HOSTS)


class HookListTests(unittest.TestCase):
    def test_on_finish_reaches_hooks_and_skips_old_ones(self):
        seen = []

        class H(Hook):
            def on_finish(self, ctx):
                seen.append(ctx)

        class Old:  # an extension hook object without the method
            pass
        HookList([H(), Old(), H()]).on_finish(CTX)
        self.assertEqual(len(seen), 2)


class FirstMessageTests(GateCase):
    def run_with_hook(self, task, turns, *, context="", pop=(), level="off", **hook_kw):
        policy = Policy(self.root)
        toolbox = Toolbox(self.root, trust_env=False)
        for name in pop:
            toolbox.specs.pop(name, None)
        policy._resolver = lambda host, port, proto=0: [(2, 1, 6, "", ("93.184.216.34", port))]  # no real DNS
        for name in ("web_search", "fetch_url"):  # no real network: the lookups answer from here
            if name in toolbox.specs:
                toolbox.specs[name] = replace(toolbox.specs[name], func=lambda a: "HTTP 200 fake result")
        executor = Executor(policy, toolbox, lambda *a: True, audit=AuditLog(self.audit_path))
        hook = LookFirstHook(executor, policy, toolbox, **hook_kw)
        prov = ScriptProvider(*turns)
        agent = Agent(prov, executor, tool_mode="native", max_steps=12, hooks=[hook])
        agent.run(task, context)
        return prov, hook

    def test_service_task_gets_the_note_on_the_first_message_and_it_stays(self):
        prov, hook = self.run_with_hook(STOCK, [call("write_file", path="a.txt", content="x"), say("done")])
        first = [m["content"] for m, in [(c[0][1],) for c in prov.calls]]
        self.assertEqual(len(prov.calls), 2)
        self.assertIn(lookfirst.NOTE_MARK, first[0])
        self.assertTrue(first[0].startswith(STOCK))
        self.assertEqual(first[0], first[1])  # same bytes on the next request: the prefix cache is untouched
        self.assertIn("stocktwits", first[0])
        self.assertIn("browse", first[0])
        self.assertEqual(sum(self.user_messages(prov, 1).count(lookfirst.NOTE_MARK) for _ in "x"), 1)

    def test_benchmark_tasks_get_no_note(self):
        for t in (CALC, BUG, NOTES):
            prov, _hook = self.run_with_hook(t, [call("read_file", path="a.txt"), say("hello")])
            self.assertNotIn(lookfirst.NOTE_MARK, self.user_messages(prov, 0), t)
            self.assertEqual(prov.calls[0][0][1]["content"], t)

    def test_resume_context_stays_after_the_note(self):
        prov, _ = self.run_with_hook(STOCK, [call("read_file", path="a.txt"), say("ok")], context="earlier work")
        content = prov.calls[0][0][1]["content"]
        self.assertLess(content.index(lookfirst.NOTE_MARK), content.index(SUMMARY_LABEL))

    def test_no_lookup_tool_means_no_note(self):
        prov, _ = self.run_with_hook(STOCK, [call("read_file", path="a.txt"), say("ok")], pop=("browse", "fetch_url", "web_search"))
        self.assertNotIn(lookfirst.NOTE_MARK, prov.calls[0][0][1]["content"])

    def test_hands_off_run_with_browsing_off_is_told_to_use_plain_lookups(self):
        prov, _ = self.run_with_hook(STOCK, [call("read_file", path="a.txt"), say("ok")], can_ask=False)
        content = prov.calls[0][0][1]["content"]
        self.assertIn("Browsing is off", content)
        self.assertNotIn("browse tool", content)

    def test_one_nudge_when_service_code_is_written_before_any_look(self):
        prov, hook = self.run_with_hook(STOCK, [call("write_file", path="bot.py", content="print(1)\n"),
                                                call("write_file", path="bot2.py", content="print(2)\n"), say("done"), say("done"), say("done"), say("done")])
        nudges = [i for i in range(len(prov.calls)) if "have not looked at the real service" in str(prov.calls[i][0][2:])]
        self.assertTrue(nudges)
        text = " ".join(str(m) for m in prov.calls[-1][0])
        self.assertEqual(text.count("have not looked at the real service"), 1)

    def test_no_nudge_after_a_look(self):
        prov, hook = self.run_with_hook(STOCK, [call("web_search", query="stocktwits trending"),
                                                call("write_file", path="bot.py", content="print(1)\n"), say("done"), say("done"), say("done"), say("done")])
        self.assertNotIn("have not looked at the real service", " ".join(str(m) for m in prov.calls[-1][0]))
        self.assertGreaterEqual(hook.look_calls, 1)


if __name__ == "__main__":
    unittest.main()
