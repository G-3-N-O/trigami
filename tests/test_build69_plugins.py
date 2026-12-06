"""Build 69 (package A0): the plug-in route loader, the hook bus and the snapshot extras.

Nothing here talks to a real model: the one scripted run uses the stub server, a temporary home and a temporary folder."""
import sys
import types
import unittest
from unittest import mock

from trigami import hooks
from trigami.ui import api, state
from trigami.ui.store import ApiError

from .ui_harness import Client, GuiCase, OPENAI_PATH, oa_calls, oa_text, wait_for


def fake_module(name: str, routes) -> types.ModuleType:
    mod = types.ModuleType(f"trigami.ui.{name}")
    mod.ROUTES = routes
    sys.modules[mod.__name__] = mod
    return mod


class PluginTableCase(unittest.TestCase):
    """Every test works on the real table and puts it back."""

    def setUp(self):
        self._saved = list(api.ROUTES)
        self._mods: list[str] = []
        self.addCleanup(self._restore)

    def _restore(self):
        api.ROUTES[:] = self._saved
        for m in self._mods:
            sys.modules.pop(f"trigami.ui.{m}", None)

    def load(self, name: str, routes) -> int:
        fake_module(name, routes)
        self._mods.append(name)
        return api.load_plugin_routes((name,))


class LoaderTests(PluginTableCase):
    def test_a_missing_module_is_skipped_silently(self):
        before = len(api.ROUTES)
        with self.assertNoLogs("trigami.ui.plugins"):
            self.assertEqual(api.load_plugin_routes(("no_such_plugin_api",)), 0)
        self.assertEqual(len(api.ROUTES), before)

    def test_a_module_that_fails_to_import_is_skipped_and_logged(self):
        with mock.patch("importlib.import_module", side_effect=RuntimeError("boom")):
            with self.assertLogs("trigami.ui.plugins", "WARNING"):
                self.assertEqual(api.load_plugin_routes(("diag_api",)), 0)

    def test_a_route_is_registered_and_dispatches(self):
        self.assertEqual(self.load("t_ok_api", [("GET", "/api/t69/ping", lambda app, req: (200, {"ok": True}), ("remote_ok",))]), 1)
        self.assertEqual(api.dispatch(None, api.Request("GET", "/api/t69/ping", {}, None)), (200, {"ok": True}))

    def test_takes_name_passes_the_unquoted_name(self):
        self.load("t_name_api", [("GET", "/api/t69/item/([^/]+)", lambda app, req, n: (200, {"n": n}), ("remote_ok", "takes_name"))])
        self.assertEqual(api.dispatch(None, api.Request("GET", "/api/t69/item/a%20b", {}, None))[1], {"n": "a b"})

    def test_a_plugin_route_goes_in_front_of_a_generic_builtin(self):
        self.load("t_front_api", [("GET", "/api/projects/t69-search", lambda app, req: (200, {"who": "plugin"}), ("remote_ok",))])
        self.assertEqual(api.dispatch(None, api.Request("GET", "/api/projects/t69-search", {}, None))[1], {"who": "plugin"})

    def test_bad_routes_are_refused_and_logged(self):
        h = lambda app, req: (200, {})  # noqa: E731
        bad = [
            ("GET", "/api/state", h),                      # an existing built-in route
            ("POST", "/api/projects/([^/]+)/activate", h),  # the same pattern as a built-in
            ("GET", "/static/x", h),                       # not under /api/
            ("GET", "/api/.*", h),                         # a pattern that is not plain words
            ("PATCH", "/api/t69/x", h),                    # a method the server never routes
            ("GET", "/api/t69/y", h, ("nope",)),          # an unknown flag
            ("GET", "/api/t69/z", "not callable"),         # not callable
            ("GET", "/api/t69/n", h, ("takes_name",)),     # takes_name without a capture group
            "garbage",
        ]
        with self.assertLogs("trigami.ui.plugins", "WARNING") as logs:
            self.assertEqual(self.load("t_bad_api", bad), 0)
        self.assertEqual(len(logs.records), len(bad))

    def test_two_plugins_cannot_take_the_same_route(self):
        h = lambda app, req: (200, {})  # noqa: E731
        self.assertEqual(self.load("t_dup1_api", [("GET", "/api/t69/dup", h)]), 1)
        with self.assertLogs("trigami.ui.plugins", "WARNING"):
            self.assertEqual(self.load("t_dup2_api", [("GET", "/api/t69/dup", h)]), 0)

    def test_the_planned_modules_are_all_named(self):
        for m in ("diag_api", "offers_api", "projects_api", "schedule_api", "telegram_api", "undo_api", "voice_api", "vault_api",
                  "projectfiles_api", "desktop_api", "catalog_api", "shelf_api"):
            self.assertIn(m, api.PLUGIN_MODULES)


class LocalOnlyTests(PluginTableCase):
    """The local-only default is the existing localaccess check: a remote request is refused, this computer's window is not."""

    def setUp(self):
        super().setUp()
        self.load("t_local_api", [("GET", "/api/t69/secret", lambda app, req: (200, {"v": 1})),
                                  ("GET", "/api/t69/open", lambda app, req: (200, {"v": 2}), ("remote_ok",))])
        self.app = types.SimpleNamespace(home=None, bind_host="127.0.0.1")
        self.req = api.Request("GET", "/api/t69/secret", {}, None)

    def remote(self, is_remote: bool):
        return mock.patch.multiple("trigami.ui.console_link", request_is_remote=lambda: is_remote), \
            mock.patch("trigami.ui.localaccess.switch_on", lambda app: False), \
            mock.patch("trigami.ui.localaccess._default_audit", lambda *a, **k: None)

    def run_as(self, is_remote: bool, path: str):
        ps = self.remote(is_remote)
        for p in ps:
            p.start()
            self.addCleanup(p.stop)
        return api.dispatch(self.app, api.Request("GET", path, {}, None))

    def test_a_local_only_route_refuses_a_remote_client(self):
        with self.assertRaises(ApiError) as cm:
            self.run_as(True, "/api/t69/secret")
        self.assertEqual(cm.exception.status, 403)

    def test_a_local_only_route_answers_this_computers_own_window(self):
        self.assertEqual(self.run_as(False, "/api/t69/secret"), (200, {"v": 1}))

    def test_a_remote_ok_route_answers_a_remote_client(self):
        self.assertEqual(self.run_as(True, "/api/t69/open"), (200, {"v": 2}))

    def test_the_home_network_switch_unlocks_a_plugin_act_but_never_a_plugin_get(self):
        """Build 73: with the switch on, a home device may act (a POST) on a local-only plug-in route, but a GET that is not in
        `localaccess.HOME_READS` stays refused (GET is cookie-only auth)."""
        for p in self.remote(True):
            p.start()
            self.addCleanup(p.stop)
        self.load("t_home_api", [("POST", "/api/t69/act", lambda app, req: (200, {"v": 3}))])
        with mock.patch("trigami.ui.localaccess.switch_on", lambda app: True), mock.patch("trigami.ui.console_link.request_on_home_network", lambda: True):
            with mock.patch("trigami.ui.console_link.request_method", lambda: "GET"):
                with self.assertRaises(ApiError) as cm:
                    api.dispatch(self.app, self.req)
            self.assertEqual(cm.exception.status, 403)
            with mock.patch("trigami.ui.console_link.request_method", lambda: "POST"):
                self.assertEqual(api.dispatch(self.app, api.Request("POST", "/api/t69/act", {}, {})), (200, {"v": 3}))
        with mock.patch("trigami.ui.localaccess.switch_on", lambda app: True), mock.patch("trigami.ui.console_link.request_on_home_network", lambda: False):
            with mock.patch("trigami.ui.console_link.request_method", lambda: "POST"):
                with self.assertRaises(ApiError) as cm:  # a proxy or another network
                    api.dispatch(self.app, api.Request("POST", "/api/t69/act", {}, {}))
            self.assertEqual(cm.exception.status, 403)


class TokenTests(GuiCase):
    """The token check is the server's, before dispatch, so every plug-in route has it, remote_ok or not."""

    def setUp(self):
        super().setUp()
        self._saved = list(api.ROUTES)
        self.addCleanup(lambda: api.ROUTES.__setitem__(slice(None), self._saved))
        self.addCleanup(lambda: [sys.modules.pop(f"trigami.ui.{m}", None) for m in ("t_tok_api",)])
        fake_module("t_tok_api", [("GET", "/api/t69/local", lambda app, req: (200, {"v": 1})),
                                  ("GET", "/api/t69/open", lambda app, req: (200, {"v": 2}), ("remote_ok",))])
        api.load_plugin_routes(("t_tok_api",))

    def test_without_the_token_both_are_refused(self):
        bare = Client(self.inst, cookie=False, header=False)
        self.assertEqual(bare.get("/api/t69/local")[0], 401)
        self.assertEqual(bare.get("/api/t69/open")[0], 401)

    def test_with_the_token_they_answer_on_this_computer(self):
        self.assertEqual(self.c.get("/api/t69/local")[:1] + (self.c.get("/api/t69/local")[2],), (200, {"v": 1}))
        self.assertEqual(self.c.get("/api/t69/open")[2], {"v": 2})


class HookBusTests(unittest.TestCase):
    def setUp(self):
        hooks.clear()
        self.addCleanup(hooks.clear)

    def test_register_and_emit_pass_keywords_and_collect_results(self):
        seen = []
        hooks.register("run_start", lambda run, task: seen.append((run, task)))
        hooks.register("card_facts", lambda run, status: {"a": 1})
        hooks.emit("run_start", run="r1", task="t")
        self.assertEqual(seen, [("r1", "t")])
        self.assertEqual(hooks.emit("card_facts", run="r1", status="done"), [{"a": 1}])

    def test_an_unknown_event_is_refused_at_register_time(self):
        with self.assertRaises(ValueError):
            hooks.register("run_strat", lambda **k: None)

    def test_a_raising_hook_is_logged_and_the_rest_still_run(self):
        ran = []

        def bad(**kw):
            raise RuntimeError("hook bug")
        hooks.register("run_end", bad)
        hooks.register("run_end", lambda **kw: ran.append(kw))
        with self.assertLogs("trigami.hooks", "WARNING"):
            hooks.emit("run_end", run="r", status="done", steps=1)
        self.assertEqual(ran, [{"run": "r", "status": "done", "steps": 1}])

    def test_a_hook_gets_copies_and_cannot_change_the_callers_data(self):
        args = {"path": "a.txt", "nested": {"x": [1]}}

        def meddle(run, tool, args):
            args["path"] = "evil"
            args["nested"]["x"].append(2)
        hooks.register("before_tool", meddle)
        hooks.emit("before_tool", run="r", tool="read_file", args=args)
        self.assertEqual(args, {"path": "a.txt", "nested": {"x": [1]}})

    def test_extra_context_is_text_only_cleaned_and_capped(self):
        hooks.register("extra_context", lambda run, task: "ok\x00 fine")
        hooks.register("extra_context", lambda run, task: {"not": "text"})
        hooks.register("extra_context", lambda run, task: "x" * 5000)
        hooks.register("extra_context", lambda run, task: "y" * 1200)
        text = hooks.extra_context(run="r", task="t")
        self.assertTrue(text.startswith("ok fine"))
        self.assertNotIn("\x00", text)
        self.assertLessEqual(len(text), hooks.EXTRA_CONTEXT_MAX + 4)
        self.assertEqual(hooks.extra_context.__name__, "extra_context")

    def test_card_facts_merge_keeps_the_first_key_and_drops_non_dicts(self):
        hooks.register("card_facts", lambda run, status: {"k": 1, "j": 2})
        hooks.register("card_facts", lambda run, status: {"k": 9})
        hooks.register("card_facts", lambda run, status: "text")
        self.assertEqual(hooks.card_facts(run="r", status="done"), {"k": 1, "j": 2})

    def test_nothing_registered_costs_nothing(self):
        self.assertEqual(hooks.emit("after_tool_result", run="r", step=1, tool="t", args={}, status="ok", text=""), [])


class HookRunTests(GuiCase):
    """A scripted run (stub model, temporary home) with a hook on every event, some of them raising."""

    def setUp(self):
        super().setUp()
        hooks.clear()
        self.addCleanup(hooks.clear)

    def test_hooks_fire_and_a_raising_hook_does_not_break_the_run(self):
        seen: dict[str, list] = {e: [] for e in hooks.EVENTS}

        def boom(**kw):
            raise RuntimeError("hook bug")
        for ev in hooks.EVENTS:
            hooks.register(ev, boom)
            hooks.register(ev, lambda _e=ev, **kw: seen[_e].append(kw) or ({"from_hook": True} if _e == "card_facts" else
                                                                          "A hint from a hook." if _e == "extra_context" else None))
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "read_file", {"path": "a.txt"})), oa_text("All done."))
        self.run_task("read the file")
        last = self.finish_run()
        self.assertTrue(last, last)
        self.assertEqual(len(seen["run_start"]), 1)
        self.assertEqual(seen["before_tool"][0]["tool"], "read_file")
        self.assertEqual(seen["after_tool_result"][0]["tool"], "read_file")
        wait_for(lambda: seen["run_end"])
        self.assertEqual(len(seen["card_facts"]), 1)
        first_message = [m for m in self.chat_requests()[0]["body"]["messages"] if m["role"] == "user"][0]["content"]
        self.assertIn("A hint from a hook.", first_message)
        system = [m for m in self.chat_requests()[0]["body"]["messages"] if m["role"] == "system"][0]["content"]
        self.assertNotIn("A hint from a hook.", system)  # never in the system prompt


class SnapshotExtraTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(state.SNAPSHOT_EXTRAS)
        self.addCleanup(lambda: (state.SNAPSHOT_EXTRAS.clear(), state.SNAPSHOT_EXTRAS.update(self._saved)))

    def test_registry_rules(self):
        with self.assertRaises(ValueError):
            state.add_snapshot_extra("", lambda app: 1)
        with self.assertRaises(ValueError):
            state.add_snapshot_extra("k", "nope")
        state.add_snapshot_extra("t69", lambda app: {"n": 1})
        self.assertIn("t69", state.SNAPSHOT_EXTRAS)


class SnapshotRunTests(GuiCase):
    def setUp(self):
        super().setUp()
        self._saved = dict(state.SNAPSHOT_EXTRAS)
        self.addCleanup(lambda: (state.SNAPSHOT_EXTRAS.clear(), state.SNAPSHOT_EXTRAS.update(self._saved)))

    def test_extras_reach_the_snapshot_a_failing_one_is_none_and_a_builtin_key_is_not_replaced(self):
        def bad(app):
            raise RuntimeError("x")
        state.add_snapshot_extra("t69_ok", lambda app: {"n": 1})
        state.add_snapshot_extra("t69_bad", bad)
        state.add_snapshot_extra("model", lambda app: "hijacked")
        snap = self.state()
        self.assertEqual(snap["t69_ok"], {"n": 1})
        self.assertIsNone(snap["t69_bad"])
        self.assertNotEqual(snap["model"], "hijacked")


class StaticStubTests(unittest.TestCase):
    def test_every_stub_is_served_and_has_a_script_tag(self):
        from importlib import resources
        from trigami.ui.server import STATIC_FILES, load_static
        html = (resources.files("trigami.ui") / "static" / "index.html").read_text(encoding="utf-8")
        served = load_static()
        for m in ("diag", "offers", "schedule", "undo", "voice", "vault", "desktop", "catalog", "projectfiles", "shelf"):
            self.assertIn(f"{m}.js", STATIC_FILES)
            self.assertIn("/" + m + ".js", served)
            self.assertIn(f'<script src="/{m}.js" defer></script>', html)
            self.assertLess(html.index(f'/{m}.js'), html.index('/app.js'))


if __name__ == "__main__":
    unittest.main()
