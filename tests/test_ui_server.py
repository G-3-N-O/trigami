"""GUI server: authentication, Host check, headers, static files, SSE, binding, single instance."""

import contextlib
import io
import json
import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

from trigami import cli, __version__, brand
from trigami.ui import launch
from trigami.ui.api import ROUTES
from trigami.ui.lock import lock_path, read_lock, write_lock
from trigami.ui.server import CSP, load_static

from .ui_harness import Client, GuiCase, SseReader, wait_for
from ._pro import needs_pro

# One concrete GET and one concrete mutating request for every route in the table.
GET_PATHS = [
    "/api/help/pages/settings",
    "/api/update",  # build 83
    "/api/tripwire", "/api/safety/home_trust", "/api/autostart",
    "/", "/app.js", "/app.css", "/help.js", "/markdown.js", "/rig.js", "/logo-mark-64.png", "/trigami.ico", "/favicon.ico", "/api/events", "/api/state",
    "/api/models", "/api/projects", "/api/project-file", "/api/policy", "/api/fs", "/api/tools", "/api/ui", "/api/advanced",
    "/api/audit", "/api/about", "/api/help", "/api/help/safety", "/api/projects/x", "/api/chats", "/api/chats/x", "/api/model/wake", "/api/remote/settings", "/api/remote/scratch", "/api/wisdom", "/api/wisdom/export", "/api/wisdom/settings", "/api/wisdom/changes", "/api/skills", "/api/skills/changes", "/api/skills/offers", "/api/skills/settings", "/api/skills/x", "/api/skills/runs/x", "/api/skills/x/file", "/api/skills/x/export", "/api/memory/pictures", "/api/memory/picture/x/file",
    "/api/share", "/api/pair/hosts", "/api/pair/status/x", "/api/mcp", "/api/worker",
    "/api/mcp/servers/x/log", "/api/mcp/catalog", "/api/mcp/claude-desktop", "/api/mcp/install-runner",
    "/api/rig", "/api/setup/scan", "/api/setup/catalog", "/api/setup/fit", "/api/setup/engines", "/api/setup/picks",
    "/api/setup/detect", "/api/setup/recommended", "/api/basalt", "/api/adminhelper", "/api/rig/score", "/api/rig/score/status", "/api/rig/score/history", "/api/rig/score/compare",
    "/api/rig/score/runs/x",
    "/api/share", "/api/pair/hosts", "/api/pair/status/x", "/api/mcp", "/api/remote", "/api/fallback", "/api/api-spend", "/api/extensions", "/api/license", "/api/extensions/x/panels/x", "/api/fallback/chatgpt/status", "/api/fallback/chatgpt/models", "/api/full-log", "/api/fallback/claude/status",
    "/eyes.js", "/api/eyes", "/api/eyes/windows", "/api/models/state", "/api/models/vision", "/api/camera", "/api/clip", "/api/phone", "/api/job", "/api/job/team", "/api/braveheart/lines", "/api/phone/console", "/api/browsers", "/api/browsers/status", "/manifest.webmanifest", "/sw.js",
    "/admin.js", "/usage.js", "/meters.js", "/pause.js", "/activity.js", "/topsearch.js", "/api/outcomes", "/api/usage", "/api/usage/csv", "/api/usage/prices", "/api/usage/projects", "/api/usage/project", "/api/memory", "/api/tool-folders",
    "/notify", "/notify.js", "/notify.css", "/api/notify/vapid", "/api/notify/devices", "/api/notify/settings", "/api/autostart",
]
MUTATING = [
    ("POST", "/api/update/check"), ("PUT", "/api/update/settings"), ("POST", "/api/update/later"), ("POST", "/api/update/skip"), ("POST", "/api/update/install"), ("POST", "/api/update/cancel"), ("POST", "/api/update/dismiss"),  # build 83
    ("POST", "/api/safety/home_trust"), ("POST", "/api/autostart"), ("POST", "/api/tripwire/approve"), ("POST", "/api/tripwire/delete"), ("POST", "/api/tripwire/trust-restore"), ("POST", "/api/run"), ("POST", "/api/compact"), ("POST", "/api/model/wake"), ("POST", "/api/cancel"), ("POST", "/api/job/start"), ("POST", "/api/job/stop"), ("POST", "/api/job/resume"), ("POST", "/api/job/team/forget"), ("POST", "/api/confirm"), ("POST", "/api/braveheart"),
    ("DELETE", "/api/braveheart"), ("PUT", "/api/braveheart/lines"), ("POST", "/api/braveheart/lines/allow_all"), ("POST", "/api/braveheart/lines/defaults"), ("POST", "/api/braveheart/installs"), ("DELETE", "/api/braveheart/installs"), ("POST", "/api/model"), ("PUT", "/api/models/x"), ("DELETE", "/api/models/x"),
    ("POST", "/api/models/x/test"), ("POST", "/api/project"), ("PUT", "/api/policy"), ("POST", "/api/tools"),
    ("PUT", "/api/windows-admin"), ("DELETE", "/api/windows-admin/remembered"), ("PUT", "/api/ui"), ("PUT", "/api/advanced"), ("POST", "/api/focus"),
    ("POST", "/api/projects"), ("POST", "/api/projects/check"), ("POST", "/api/projects/pick-folder"), ("POST", "/api/fs/mkdir"),
    ("PUT", "/api/projects/x"), ("DELETE", "/api/projects/x"), ("POST", "/api/projects/x/activate"),
    ("PUT", "/api/projects/x/access"), ("POST", "/api/chats/new"), ("PUT", "/api/chats/x"),
    ("DELETE", "/api/chats/x"), ("POST", "/api/chats/x/open"), ("POST", "/api/chats/x/seen"),
    ("PUT", "/api/share"), ("POST", "/api/share/start"), ("POST", "/api/share/stop"), ("POST", "/api/share/code"),
    ("DELETE", "/api/share/devices/x"), ("POST", "/api/pair"),
    ("PUT", "/api/mcp/allow"), ("PUT", "/api/mcp/servers/x"), ("DELETE", "/api/mcp/servers/x"),
    ("POST", "/api/mcp/servers/x/approve"), ("POST", "/api/mcp/servers/x/enable"), ("POST", "/api/mcp/servers/x/test"),
    ("PUT", "/api/mcp/servers/x/secret"), ("PUT", "/api/worker"),
    ("POST", "/api/mcp/catalog/add"), ("POST", "/api/mcp/parse"), ("POST", "/api/mcp/import"),
    ("POST", "/api/mcp/install-runner"), ("PUT", "/api/mcp/servers/x/tools"),
    ("PUT", "/api/extensions/theme"), ("POST", "/api/extensions/x/enable"), ("POST", "/api/extensions/x/acknowledge"), ("DELETE", "/api/extensions/x"),
    ("POST", "/api/extensions/x/providers/x/add"), ("POST", "/api/license/activate"), ("POST", "/api/license/trial"),
    ("POST", "/api/license/check"), ("POST", "/api/license/deactivate"),
    ("POST", "/api/setup/scan"), ("POST", "/api/setup/plan"), ("POST", "/api/setup/register"), ("POST", "/api/basalt/start"), ("POST", "/api/basalt/cancel"),
    ("POST", "/api/rig/score/run"), ("POST", "/api/rig/score/cancel"), ("DELETE", "/api/rig/score/runs/x"),
    ("PUT", "/api/fallback"), ("PUT", "/api/api-spend"), ("POST", "/api/fallback/presets/x"), ("POST", "/api/fallback/check/x"),
    ("POST", "/api/fallback/setup/x"), ("PUT", "/api/fallback/keys/x"), ("DELETE", "/api/fallback/keys/x"),
    ("POST", "/api/queue/edit"), ("POST", "/api/queue/remove"), ("POST", "/api/queue/send-now"), ("POST", "/api/fallback/chatgpt/start"), ("POST", "/api/fallback/claude/start"), ("POST", "/api/fallback/claude/cancel"), ("DELETE", "/api/full-log"), ("POST", "/api/fallback/chatgpt/cancel"), ("POST", "/api/fallback/chatgpt/use"),
    ("POST", "/api/fallback/chatgpt/welcomed"), ("POST", "/api/fallback/chatgpt/signout"), ("POST", "/api/fallback/chatgpt/model"),
    ("PUT", "/api/remote/hosts/x"), ("DELETE", "/api/remote/hosts/x"), ("POST", "/api/remote/hosts/x/test"),
    ("POST", "/api/sandbox/network"), ("POST", "/api/adminhelper/install"), ("POST", "/api/adminhelper/remove"), ("POST", "/api/tool-folders/add"), ("POST", "/api/tool-folders/remove"),
    ("POST", "/api/tool-folders/find"), ("POST", "/api/eyes/start"), ("POST", "/api/eyes/stop"), ("POST", "/api/eyes/pause"), ("PUT", "/api/eyes/settings"),
    ("POST", "/api/eyes/cloud"), ("DELETE", "/api/eyes/recordings"),
    ("POST", "/api/models/check"), ("PUT", "/api/models/vision"), ("PUT", "/api/models/pin"), ("POST", "/api/attachments"),
    ("POST", "/api/camera/start"), ("POST", "/api/camera/stop"), ("POST", "/api/camera/frame"), ("POST", "/api/camera/save"),
    ("PUT", "/api/clip"), ("POST", "/api/clip/last"),
    ("POST", "/api/remote/hosts/x/forget"), ("POST", "/api/remote/hosts/x/enable"), ("PUT", "/api/remote/hosts/x/password"),
    ("PUT", "/api/remote/settings"), ("POST", "/api/remote/setup"), ("POST", "/api/remote/scratch/remove"),  # build 61
    ("POST", "/api/wisdom/edit"), ("POST", "/api/wisdom/delete"), ("POST", "/api/wisdom/restore"), ("POST", "/api/wisdom/approve"), ("POST", "/api/wisdom/enable"), ("POST", "/api/wisdom/remote-approve"), ("POST", "/api/wisdom/builtin"),
    # phone approvals (M6)
    ("PUT", "/api/phone"), ("DELETE", "/api/phone"), ("PUT", "/api/phone/token"), ("POST", "/api/phone/pair"),
    ("POST", "/api/phone/pair/confirm"), ("DELETE", "/api/phone/pair"), ("POST", "/api/phone/test"),
    ("POST", "/api/phone/console/pair"), ("DELETE", "/api/phone/console/pair"),
    ("PUT", "/api/browsers"), ("POST", "/api/browsers/pair"), ("DELETE", "/api/browsers/pair"), ("POST", "/api/browsers/stop"), ("POST", "/api/browsers/save-extension"), ("DELETE", "/api/browsers/aaaa"),
    ("POST", "/api/notify/devices"), ("DELETE", "/api/notify/devices/x"), ("POST", "/api/notify/settings"), ("POST", "/api/notify/test/x"), ("POST", "/api/autostart"),
    ("PUT", "/api/outcomes"), ("PUT", "/api/usage/prices"), ("DELETE", "/api/usage/prices"), ("PUT", "/api/memory/x"), ("POST", "/api/memory/x/clear"),
    # build 64 (Wisdom 2 and Memory)
    ("POST", "/api/wisdom/add"), ("POST", "/api/wisdom/correction"), ("POST", "/api/wisdom/feedback"), ("POST", "/api/wisdom/pin"), ("POST", "/api/wisdom/settings"),
    ("POST", "/api/wisdom/undo"), ("POST", "/api/wisdom/export-pack"), ("POST", "/api/wisdom/import-pack"), ("POST", "/api/skills/add"), ("POST", "/api/skills/edit"), ("POST", "/api/skills/approve"), ("POST", "/api/skills/retire"), ("POST", "/api/skills/delete"), ("POST", "/api/skills/pin"), ("POST", "/api/skills/import"), ("POST", "/api/skills/restore"), ("POST", "/api/skills/undo"), ("POST", "/api/skills/draft"), ("POST", "/api/skills/offer/dismiss"), ("POST", "/api/skills/settings"),
    ("POST", "/api/memory/remember"), ("POST", "/api/memory/fact"), ("POST", "/api/memory/fact/x/pin"), ("POST", "/api/memory/fact/x/edit"),
    ("POST", "/api/memory/fact/x/delete"), ("POST", "/api/memory/fact/x/confirm"), ("POST", "/api/memory/forget-chats"), ("POST", "/api/memory/forget-everything"),
    ("POST", "/api/memory/picture"), ("POST", "/api/memory/picture/x/delete"), ("POST", "/api/memory/picture/x/pin"),
    ("POST", "/api/memory/pictures/forget-name"), ("POST", "/api/memory/camera/add"), ("POST", "/api/memory/camera/remove"),
]


class AuthTests(GuiCase):
    def test_a_get_with_a_body_is_read_before_the_401(self):
        """Build 71: the parallel suite once saw "connection aborted" (10053) for an unauthenticated GET sent with `{}`: the
        server answered 401 with the body unread, and Windows reset the connection. The body is now read first, so no answer
        comes before it arrives, and then the 401 does."""
        if getattr(getattr(self.inst, "server", None), "tls", False):
            self.skipTest("plain HTTP instance only")
        host = f"127.0.0.1:{self.inst.port}"
        with socket.create_connection(("127.0.0.1", self.inst.port), timeout=15) as s:
            s.sendall(f"GET /api/schedules HTTP/1.0\r\nHost: {host}\r\nContent-Type: application/json\r\n"
                      f"Content-Length: 2\r\n\r\n".encode())
            s.settimeout(1.0)
            with self.assertRaises(socket.timeout):  # no answer while the declared body is still on its way
                s.recv(1)
            s.settimeout(15)
            s.sendall(b"{}")
            data = b""
            while chunk := s.recv(65536):
                data += chunk
        self.assertTrue(data.startswith(b"HTTP/1.0 401") or data.startswith(b"HTTP/1.1 401"), data[:80])
        bare = Client(self.inst, cookie=False, header=False)
        for _ in range(40):
            self.assertEqual(bare.request("GET", "/api/schedules", {})[0], 401)

    def test_every_route_needs_the_token(self):
        bare = Client(self.inst, cookie=False, header=False)
        for path in GET_PATHS:
            with self.subTest(path=path):
                status, _h, body = bare.get(path)
                self.assertEqual(status, 401)
                self.assertEqual(body, {"error": "unauthorized"})
        for method, path in MUTATING:
            with self.subTest(method=method, path=path):
                self.assertEqual(bare.request(method, path, {})[0], 401)
        wrong = Client(self.inst, cookie=False, header=False)
        status, _h, _b = wrong.get("/api/state", headers={"Cookie": "sh_session=not-the-token"})
        self.assertEqual(status, 401)
        status, _h, _b = wrong.get("/api/state", headers={"X-Trigami-Token": "nope"})
        self.assertEqual(status, 401)

    def test_route_table_is_covered(self):
        import importlib
        from trigami.ui import api as ui_api
        plugin_paths: set = set()  # build 69: plug-in routes are listed by their own modules; they are checked by their gate below
        for modname in ui_api.PLUGIN_MODULES:
            try:
                mod = importlib.import_module(f"trigami.ui.{modname}")
            except ImportError:
                continue
            plugin_paths |= {(e[0], e[1]) for e in (getattr(mod, "ROUTES", None) or ())}
        bare = Client(self.inst, cookie=False, header=False)
        for method, path in sorted(plugin_paths):
            with self.subTest(plugin_route=(method, path)):  # the token gate in server.py covers every /api/ path, plug-ins included
                self.assertEqual(bare.request(method, path.replace("([^/]+)", "x"), {})[0], 401)
        covered = {(m, p) for m, p in MUTATING} | {("GET", p) for p in GET_PATHS}
        for method, pattern, _fn, _takes in ROUTES:
            if (method, pattern.pattern) in plugin_paths:
                continue
            probe = pattern.pattern.replace("([^/]+)", "x")
            self.assertTrue(any(m == method and (p == probe or p.startswith(probe.rstrip("x"))) for m, p in covered),
                            (method, pattern.pattern))

    def test_bootstrap_sets_cookie_and_redirects(self):
        bare = Client(self.inst, cookie=False, header=False)
        status, headers, _b = bare.get(f"/?t={self.inst.token}")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/")
        cookie = headers["Set-Cookie"]
        self.assertIn(f"sh_session={self.inst.token}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Path=/", cookie)
        self.assertEqual(bare.get("/?t=wrong")[0], 401)
        # With the cookie, / serves the page and puts the token into the meta tag.
        status, _h, page = Client(self.inst, header=False).get("/")
        self.assertEqual(status, 200)
        self.assertIn(f'<meta name="sh-token" content="{self.inst.token}">'.encode(), page)

    def test_mutating_routes_need_the_header(self):
        no_header = Client(self.inst, header=False)
        for method, path in MUTATING:
            with self.subTest(method=method, path=path):
                self.assertEqual(no_header.request(method, path, {})[0], 403)
        self.assertEqual(self.c.post("/api/cancel")[0], 200)

    def test_bad_host_is_refused(self):
        for host in ("evil.example", f"evil.example:{self.inst.port}", f"127.0.0.1:{self.inst.port + 1}", ""):
            with self.subTest(host=host):
                status, _h, _b = Client(self.inst, host=host or None).get("/api/state", headers={"Host": host})
                self.assertEqual(status, 403)
        for host in (f"127.0.0.1:{self.inst.port}", f"localhost:{self.inst.port}", f"[::1]:{self.inst.port}"):
            self.assertEqual(Client(self.inst, host=host).get("/api/state")[0], 200)

    def test_security_headers_on_every_kind_of_response(self):
        for path in ("/", "/api/state", "/nope", "/api/nope"):
            with self.subTest(path=path):
                _s, h, _b = self.c.get(path)
                self.assertEqual(h["Content-Security-Policy"], CSP)
                self.assertEqual(h["X-Content-Type-Options"], "nosniff")
                self.assertEqual(h["Referrer-Policy"], "no-referrer")
                self.assertEqual(h["Cache-Control"], "no-store")
        _s, h, _b = Client(self.inst, cookie=False, header=False).get("/api/state")
        self.assertEqual(h["Content-Security-Policy"], CSP)

    def test_body_cap_and_bad_json(self):
        # The size is judged from the header, before any of the body is read.
        status, _h, body = self.c.request("POST", "/api/run", raw_body=b"x" * 10,
                                          headers={"Content-Length": "1000001"})
        self.assertEqual(status, 413)
        status, _h, body = self.c.request("POST", "/api/run", raw_body=b"x" * 10,
                                          headers={"Content-Length": "-5"})
        self.assertEqual(status, 400)
        self.assertEqual(self.c.request("POST", "/api/run", raw_body=b"{not json")[0], 400)
        self.assertEqual(self.c.request("POST", "/api/run", raw_body=b"[1]")[0], 400)

    def test_early_replies_still_read_the_post_body(self):
        # Replying 401/403/405 or answering the focus route with the body unread makes Windows reset
        # the connection. Many calls with a body big enough to sit in the socket buffer must all get
        # their answer.
        bare = Client(self.inst, cookie=False, header=False)
        payload = b'{"pad": "' + b"x" * 900000 + b'"}'
        for _ in range(20):
            self.assertEqual(bare.request("POST", "/api/run", raw_body=payload)[0], 401)
            self.assertEqual(self.c.request("PATCH", "/api/state", raw_body=payload)[0], 405)
            self.assertEqual(bare.request("POST", "/api/focus", raw_body=payload,
                                          headers={"X-Trigami-Focus": "wrong"})[0], 401)

    def test_oversized_body_gets_413_with_close(self):
        status, h, _b = self.c.request("POST", "/api/run", raw_body=b"x" * 10,
                                       headers={"Content-Length": "5000000"})
        self.assertEqual(status, 413)
        self.assertEqual(h.get("Connection"), "close")

    def test_other_methods_check_the_token_before_answering_405(self):
        bare = Client(self.inst, cookie=False, header=False)
        for method in ("HEAD", "OPTIONS", "PATCH"):
            with self.subTest(method=method):
                self.assertEqual(bare.request(method, "/api/state")[0], 401)
                self.assertEqual(self.c.request(method, "/api/state")[0], 405)
        self.assertEqual(Client(self.inst, host="evil.example").request("OPTIONS", "/api/state")[0], 403)

    def test_unknown_paths_and_methods(self):
        self.assertEqual(self.c.get("/api/nope")[0], 404)
        self.assertEqual(self.c.get("/../etc/passwd")[0], 404)
        self.assertEqual(self.c.get("/fonts/../app.js")[0], 404)
        self.assertEqual(self.c.get("/%2e%2e/app.js")[0], 404)
        self.assertEqual(self.c.request("DELETE", "/api/state")[0], 405)

    @needs_pro
    def test_get_of_every_route_makes_no_model_request(self):
        for path in GET_PATHS:
            if path == "/api/events":
                continue
            self.assertIn(self.c.get(path)[0], (200, 400, 404) if path.endswith("/x") or "/x/" in path else (200, 400), path)
        reader = SseReader(self.inst)
        wait_for(lambda: reader.events("hello"))
        reader.close()
        self.assertEqual(self.stub.requests, [])

    def test_token_not_in_state_events_or_about(self):
        reader = SseReader(self.inst)
        wait_for(lambda: reader.events("hello"))
        self.c.post("/api/braveheart", {"phrase": "wrong"})
        self.c.put("/api/ui", {"theme": "dark"})
        wait_for(lambda: reader.events("settings_changed"))
        text = json.dumps(reader.frames) + json.dumps(self.state()) + json.dumps(self.c.get("/api/about")[2])
        reader.close()
        self.assertNotIn(self.inst.token, text)


class StaticTests(GuiCase):
    def test_static_files_come_from_the_allowlist(self):
        allow = load_static()
        self.assertIn("/", allow)
        for path in [p for p in allow if p != "/"]:
            status, headers, body = self.c.get(path)
            self.assertEqual(status, 200, path)
            if path == "/notify":  # the page carries the session token, like "/"
                self.assertIn(self.inst.token.encode(), body)
                continue
            self.assertEqual(body if isinstance(body, bytes) else json.dumps(body, sort_keys=True), allow[path][0] if isinstance(body, bytes) else json.dumps(json.loads(allow[path][0]), sort_keys=True))
            self.assertEqual(headers["Content-Type"], allow[path][1])
        self.assertTrue(all(p in ("/", "/notify") or p.split(".")[-1] in ("js", "css", "png", "ico", "woff2", "webmanifest") for p in allow))

    def test_help_pages(self):
        status, _h, pages = self.c.get("/api/help")
        self.assertEqual(status, 200)
        self.assertIsInstance(pages, list)
        if pages:
            status, headers, text = self.c.get("/api/help/" + pages[0]["slug"])
            self.assertEqual(status, 200)
            self.assertIn("markdown", headers["Content-Type"])
        self.assertEqual(self.c.get("/api/help/..%2f..%2fpyproject")[0], 404)
        self.assertEqual(self.c.get("/api/help/nope")[0], 404)
        for page in pages:
            status, headers, text = self.c.get("/api/help/pages/" + page["slug"])
            self.assertEqual(status, 200, page)
            self.assertIn("markdown", headers["Content-Type"], page)
            if page["slug"] == "settings":
                self.assertIn(b"Local answer previews", text)
        self.assertIn("settings", self.c.get("/api/help/settings")[2])
        self.assertEqual(self.c.get("/api/help/pages/..%2fsettings")[0], 404)

    def test_about_and_state(self):
        status, _h, about = self.c.get("/api/about")
        self.assertEqual(status, 200)
        self.assertEqual((about["version"], about["build"]), (__version__, brand.BUILD))
        self.assertEqual(about["lines"], brand.about_lines(__version__, brand.BUILD))
        state = self.state()
        for key in ("version", "build", "product", "running", "run", "model", "models", "workspace", "profile",
                    "braveheart", "banner", "tuning_line", "ui", "plan", "pending_confirms", "tools"):
            self.assertIn(key, state)
        self.assertEqual(state["tuning_line"], "Tunes itself on the first run")
        self.assertEqual(state["model"], "stub")
        self.assertEqual([m["name"] for m in state["models"]], ["stub", "other"])
        self.assertTrue(state["models"][0]["local"])


class SseTests(GuiCase):
    def test_hello_then_events_with_monotonic_ids(self):
        reader = SseReader(self.inst)
        wait_for(lambda: reader.events("hello"))
        self.assertIn(b"text/event-stream", reader.head)
        hello = reader.events("hello")[0]
        self.assertEqual(hello["data"]["state"]["model"], "stub")
        self.c.put("/api/ui", {"theme": "dark"})
        self.c.put("/api/ui", {"theme": "light"})
        wait_for(lambda: len(reader.events("settings_changed")) >= 2)
        ids = [int(f["id"]) for f in reader.events("settings_changed")]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(set(ids)), len(ids))
        reader.close()

    def test_last_event_id_replays_missed_events(self):
        for theme in ("dark", "light", "dark"):
            self.c.put("/api/ui", {"theme": theme})
        first = self.inst.app.bus.last_id
        reader = SseReader(self.inst, last_event_id=first - 2)
        wait_for(lambda: len(reader.events("settings_changed")) >= 2)
        self.assertEqual([int(f["id"]) for f in reader.events("settings_changed")], [first - 1, first])
        reader.close()

    def test_ring_buffer_is_bounded_and_slow_clients_are_dropped(self):
        bus = self.inst.app.bus
        client, _replay, _hello = bus.subscribe()
        for i in range(300):
            bus.publish("settings_changed", {"section": str(i)})
        self.assertTrue(client.dropped)
        self.assertEqual(bus.client_count(), 0)
        for i in range(600):
            bus.publish("settings_changed", {"section": str(i)})
        _c, replay, _h = bus.subscribe(0)
        self.assertEqual(len(replay), 500)

    def test_keepalive_comment(self):
        from trigami.ui import server as server_mod
        with mock.patch.object(server_mod, "KEEPALIVE_S", 0.2):
            reader = SseReader(self.inst)
            wait_for(lambda: reader.comments, 5)
            reader.close()
        self.assertTrue(reader.comments[0].startswith(": keepalive"))


class BindTests(GuiCase):
    def test_binds_loopback_only_by_default(self):
        self.assertEqual(self.inst.server.server_address[0], "127.0.0.1")

    def test_non_loopback_is_refused_without_a_token(self):
        for host in ("0.0.0.0", "::", "192.168.1.5", "example.org"):
            with self.subTest(host=host):
                with self.assertRaises(launch.LaunchError) as cm:
                    launch.start_instance(host=host, models=str(self.models), workspace=str(self.ws),
                                          home=self.home, trust_env=False)
                self.assertIn("auth_token", str(cm.exception))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = launch.main(["--host", "0.0.0.0", "--no-window", "--models", str(self.models),
                                "--workspace", str(self.ws)], wait=lambda i: None)
        self.assertEqual(code, 2)

    @needs_pro
    def test_non_loopback_is_allowed_with_a_configured_token(self):
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "a-long-enough-token-1234"}))
        inst = launch.start_instance(host="0.0.0.0", models=str(self.models), workspace=str(self.ws),
                                     home=self.home, trust_env=False)
        self.addCleanup(inst.stop)
        self.assertEqual(inst.token, "a-long-enough-token-1234")
        status, _h, _b = Client(inst).get("/api/state")
        self.assertEqual(status, 200)

    def test_loopback_always_uses_a_fresh_random_token(self):
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "a-long-enough-token-1234"}))
        inst = launch.start_instance(models=str(self.models), workspace=str(self.ws), home=self.home, trust_env=False)
        self.addCleanup(inst.stop)
        self.assertNotEqual(inst.token, "a-long-enough-token-1234")
        self.assertNotEqual(inst.token, self.inst.token)
        self.assertGreaterEqual(len(inst.token), 40)

    def test_remote_with_auto_allow_still_opens_the_window_with_a_note(self):
        # The user may have turned these settings on from this very page; a window that will not open gives them no
        # way back. The window opens, a note goes to stderr, and each run is refused with the reason instead.
        import contextlib
        import io
        from trigami.config import Settings, project_policy_path, save_settings
        save_settings(project_policy_path(self.ws, self.home), Settings(remote=True, shell="allow-all"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            inst = launch.start_instance(models=str(self.models), workspace=str(self.ws), home=self.home, trust_env=False)
        try:
            self.assertIn("reachable over the network while auto-allow is active", err.getvalue())
            self.assertIn("Runs will be refused", err.getvalue())
        finally:
            inst.stop()

    def test_the_remote_note_is_written_only_when_no_project_can_run(self):
        import contextlib
        import io
        from trigami.config import Settings, project_policy_path, save_settings
        ws2 = self.dir / "ws2"
        ws2.mkdir()
        save_settings(project_policy_path(self.ws, self.home), Settings(remote=True, shell="allow-all"))
        save_settings(project_policy_path(ws2, self.home), Settings(remote=True, shell="allow-all", remote_allow_auto=True))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            first = launch.start_instance(models=str(self.models), workspace=str(ws2), home=self.home, trust_env=False)
            first.stop()
            second = launch.start_instance(models=str(self.models), workspace=str(self.ws), home=self.home, trust_env=False)
        try:
            self.assertEqual(err.getvalue(), "", "one project can run, so the blocked one is no stale line at start")
        finally:
            second.stop()

    def test_the_token_address_is_printed_only_when_asked_for_or_in_a_terminal(self):
        class Tty(io.StringIO):
            def isatty(self):
                return True
        self.inst.stop()
        outs = {}
        for label, argv, out in (("pipe", ["--no-window"], io.StringIO()), ("tty", ["--no-window"], Tty()),
                                 ("asked", ["--no-window", "--print-url"], io.StringIO())):
            with mock.patch.object(launch, "config_home", return_value=self.home):
                launch.main([*argv, "--port", "0", "--models", str(self.models), "--workspace", str(self.ws)],
                            wait=lambda inst: None, out=out, trust_env=False)
            outs[label] = out.getvalue()
        self.assertNotIn("?t=", outs["pipe"])
        self.assertIn("http://127.0.0.1:", outs["pipe"])
        self.assertIn("?t=", outs["tty"])
        self.assertIn("?t=", outs["asked"])

    def test_port_in_use_is_a_clean_error(self):
        with self.assertRaises(launch.LaunchError):
            launch.start_instance(port=self.inst.port, models=str(self.models), workspace=str(self.ws),
                                  home=self.dir / "home2", trust_env=False)


class RemoteAutoInheritanceTests(GuiCase):
    def test_a_new_project_inherits_the_global_opt_in(self):
        from trigami.config import global_config_path
        global_config_path(self.home).write_text("remote_allow_auto = true" + chr(10), encoding="utf-8")
        folder = self.dir / "inherit-me"
        folder.mkdir()
        s, _h, r = self.c.post("/api/projects", {"name": "Inherit", "path": str(folder)})
        self.assertEqual(s, 200, r)
        pol = self.c.get("/api/policy?workspace=" + str(folder))[2]
        self.assertTrue(pol["settings"]["remote_allow_auto"])


class MakeFolderTests(GuiCase):
    def test_a_typed_name_makes_a_folder_inside_the_shown_one(self):
        s, _h, r = self.c.post("/api/fs/mkdir", {"parent": str(self.ws), "name": "scanner app"})
        self.assertEqual(s, 200, r)
        self.assertTrue((self.ws / "scanner app").is_dir())
        self.assertEqual(self.c.post("/api/fs/mkdir", {"parent": str(self.ws), "name": "scanner app"})[0], 200)  # exists: fine
        for bad in ("", "..", "a/b", "a\b", "x" * 81, "ends."):
            self.assertEqual(self.c.post("/api/fs/mkdir", {"parent": str(self.ws), "name": bad})[0], 400, bad)
        self.assertEqual(self.c.post("/api/fs/mkdir", {"parent": "relative", "name": "x"})[0], 400)
        self.assertEqual(self.c.post("/api/fs/mkdir", {"parent": str(self.home), "name": "x"})[0], 403)
        self.assertFalse((self.home / "x").exists())


class SingleInstanceTests(GuiCase):
    def test_lock_file_holds_pid_port_and_focus_nonce_but_never_the_token(self):
        lock = read_lock(self.home)
        base = {"pid": os.getpid(), "port": self.inst.port, "focus_nonce": self.inst.app.focus_nonce}
        self.assertEqual({k: lock[k] for k in base}, base)
        # Build 69: where the copy listens and whether it has a window (never a token)
        self.assertEqual({k: lock[k] for k in ("host", "scheme", "window")}, {"host": "127.0.0.1", "scheme": "http", "window": False})
        self.assertNotIn(self.inst.token, lock_path(self.home).read_text())

    def test_second_launch_asks_the_first_to_focus(self):
        calls = []
        self.inst.app.focus = lambda: calls.append(1)
        out = io.StringIO()
        opened = []
        with mock.patch.object(launch, "config_home", return_value=self.home):
            code = launch.main([], window_opener=lambda *a: opened.append(a) or True,
                               browser_opener=opened.append, out=out)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [1])
        self.assertEqual(opened, [])  # no second window, no browser
        self.assertIn("already running", out.getvalue())
        self.assertNotIn(self.inst.token, out.getvalue())

    def test_stale_lock_is_taken_over(self):
        self.inst.stop()  # nothing answers on that port any more
        write_lock(self.home, self.inst.port, "stale-nonce")
        out = io.StringIO()
        opened = []
        with mock.patch.object(launch, "config_home", return_value=self.home):
            code = launch.main(["--models", str(self.models), "--workspace", str(self.ws)],
                               window_opener=lambda url, title, on: opened.append(url) or True,
                               browser_opener=lambda url: opened.append(("browser", url)), out=out, trust_env=False)
        self.assertEqual(code, 0)
        self.assertEqual(len(opened), 1)
        self.assertIn("/?t=", opened[0])
        self.assertFalse(lock_path(self.home).exists())  # removed again at shutdown

    def test_browser_fallback_when_the_window_cannot_open(self):
        self.inst.stop()
        opened = []
        with mock.patch.object(launch, "config_home", return_value=self.home):
            code = launch.main(["--models", str(self.models), "--workspace", str(self.ws)],
                               window_opener=lambda *a: False, browser_opener=lambda url: opened.append(url) or True,
                               wait=lambda inst: None, out=io.StringIO(), trust_env=False)
        self.assertEqual(code, 0)
        self.assertEqual(len(opened), 1)

    def test_print_url_and_no_window(self):
        self.inst.stop()
        out = io.StringIO()
        seen = {}
        with mock.patch.object(launch, "config_home", return_value=self.home):
            code = launch.main(["--no-window", "--print-url", "--port", "0", "--models", str(self.models),
                                "--workspace", str(self.ws)],
                               window_opener=lambda *a: self.fail("no window expected"),
                               browser_opener=lambda *a: self.fail("no browser expected"),
                               wait=lambda inst: seen.update(port=inst.port, status=Client(inst).get("/api/state")[0]),
                               out=out, trust_env=False)
        self.assertEqual(code, 0)
        self.assertEqual(seen["status"], 200)
        self.assertRegex(out.getvalue().strip(), r"^http://127\.0\.0\.1:\d+/\?t=[\w-]+$")


class DispatchTests(unittest.TestCase):
    def test_gui_dispatches_before_argparse(self):
        with mock.patch("trigami.ui.launch.main", return_value=7) as m:
            self.assertEqual(cli.main(["gui", "--no-window"]), 7)
        m.assert_called_once_with(["--no-window"])

    def test_a_normal_task_is_not_affected(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["--model", "x", "do something with gui"]), 2)


if __name__ == "__main__":
    unittest.main()
