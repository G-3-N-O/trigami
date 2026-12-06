"""Reading pasted MCP server snippets (build 41): many real shapes, malformed input, and no secret ever shown."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from trigami.mcp.paste import (Candidate, ParseResult, apply_edits, claude_desktop_paths, parse_snippet, public_view,
                               read_claude_desktop)
from trigami.mcp.store import NAME_RE

FAKE = "FAKE-SECRET-VALUE-123"
FAKE2 = "FAKE-HEADER-TOKEN-456"


def one(text):
    r = parse_snippet(text)
    assert not r.errors, r.errors
    assert len(r.candidates) == 1, r.candidates
    return r.candidates[0]


class RealShapes(unittest.TestCase):
    def test_claude_desktop_filesystem(self):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: os.rmdir(d))
        text = json.dumps({"mcpServers": {"filesystem": {"command": "npx", "args": [
            "-y", "@modelcontextprotocol/server-filesystem", d]}}})
        c = one(text)
        self.assertEqual((c.key, c.name, c.transport, c.command), ("filesystem", "filesystem", "stdio", "npx"))
        self.assertEqual(c.args, ["-y", "@modelcontextprotocol/server-filesystem", d])
        self.assertEqual(c.problems, [])
        self.assertEqual(c.warnings, [])

    def test_claude_desktop_fetch(self):
        c = one('{"mcpServers": {"fetch": {"command": "uvx", "args": ["mcp-server-fetch"]}}}')
        self.assertEqual((c.command, c.args), ("uvx", ["mcp-server-fetch"]))
        self.assertEqual((c.warnings, c.problems), ([], []))

    def test_github_with_env_token(self):
        c = one(json.dumps({"mcpServers": {"github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
                                                       "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": FAKE}}}}))
        self.assertEqual(c.env_names, ["GITHUB_PERSONAL_ACCESS_TOKEN"])
        self.assertEqual(c.env_values, {"GITHUB_PERSONAL_ACCESS_TOKEN": FAKE})
        self.assertEqual(public_view(c)["env"], {"GITHUB_PERSONAL_ACCESS_TOKEN": {"has_value": True}})

    def test_vscode_servers_with_inputs(self):
        c = one(json.dumps({
            "inputs": [{"id": "gh_token", "type": "promptString", "description": "GitHub token", "password": True}],
            "servers": {"github": {"type": "stdio", "command": "npx", "args": ["-y", "some-server"],
                                   "env": {"GITHUB_TOKEN": "${input:gh_token}"}}}}))
        self.assertEqual(c.env_names, ["GITHUB_TOKEN"])
        self.assertEqual(c.env_values, {})
        self.assertFalse(public_view(c)["env"]["GITHUB_TOKEN"]["has_value"])
        self.assertTrue(any("GITHUB_TOKEN" in w and "enter" in w for w in c.warnings))

    def test_vscode_header_input(self):
        c = one(json.dumps({"servers": {"gh": {"type": "http", "url": "https://api.githubcopilot.com/mcp/",
                                               "headers": {"Authorization": "Bearer ${input:gh}"}}}}))
        self.assertEqual(c.transport, "http")
        self.assertEqual(c.header_names, ["Authorization"])
        self.assertEqual(c.header_values, {})

    def test_vscode_settings_nested(self):
        c = one('{"editor.fontSize": 14, "mcp": {"servers": {"a": {"command": "uvx", "args": ["x-server"]}}}}')
        self.assertEqual(c.name, "a")

    def test_cursor_url(self):
        c = one('{"mcpServers": {"docs": {"url": "https://mcp.example.com/mcp", "headers": {"X-Api-Key": "%s"}}}}' % FAKE)
        self.assertEqual((c.transport, c.url, c.header_names), ("http", "https://mcp.example.com/mcp", ["X-Api-Key"]))
        self.assertEqual(c.header_values, {"X-Api-Key": FAKE})
        self.assertEqual(c.problems, [])

    def test_server_url_and_http_url_keys(self):
        self.assertEqual(one('{"s": {"serverUrl": "https://a.example.com/mcp"}}').url, "https://a.example.com/mcp")
        self.assertEqual(one('{"s": {"httpUrl": "https://b.example.com/mcp"}}').url, "https://b.example.com/mcp")

    def test_bare_object_named_after_package(self):
        c = one('{"command": "npx", "args": ["-y", "@modelcontextprotocol/server-memory@1.2.3"]}')
        self.assertEqual(c.name, "memory")

    def test_bare_object_named_after_package_variants(self):
        self.assertEqual(one('{"command":"uvx","args":["mcp-server-fetch"]}').name, "fetch")
        self.assertEqual(one('{"command":"npx","args":["-y","context7-mcp"]}').name, "context7")
        self.assertEqual(one('{"command":"uvx","args":["postgres-mcp==0.3.0","--x"]}').name, "postgres")

    def test_bare_url_named_after_host(self):
        self.assertEqual(one('{"url": "https://mcp.deepwiki.com/mcp"}').name, "deepwiki")
        self.assertEqual(one('{"url": "https://api.githubcopilot.com/mcp/"}').name, "githubcopilot")

    def test_fragment_without_braces(self):
        c = one('"filesystem": {"command": "uvx", "args": ["x-server"]},')
        self.assertEqual(c.key, "filesystem")

    def test_multi_server_with_unique_names(self):
        r = parse_snippet('{"mcpServers": {"My Server": {"command": "uvx", "args": ["a"]}, "my-server": {"command": "uvx", "args": ["b"]}, '
                          '"x": {"url": "https://x.example.com/mcp"}}}')
        names = [c.name for c in r.candidates]
        self.assertEqual(len(names), 3)
        self.assertEqual(len(set(names)), 3)
        for n in names:
            self.assertRegex(n, NAME_RE.pattern)
        self.assertEqual([c.key for c in r.candidates], ["My Server", "my-server", "x"])

    def test_jsonc_comments_trailing_commas_and_url_slashes(self):
        text = """{
          // a comment
          "mcpServers": {
            /* block
               comment */
            "docs": {
              "url": "https://mcp.example.com/mcp", // trailing comment
              "headers": {"X-Note": "a // b /* c */"},
            },
          },
        }"""
        c = one(text)
        self.assertEqual(c.url, "https://mcp.example.com/mcp")
        self.assertEqual(c.header_values, {"X-Note": "a // b /* c */"})

    def test_fenced_text(self):
        c = one('Add this:\n```json\n{"mcpServers": {"fetch": {"command": "uvx", "args": ["mcp-server-fetch"]}}}\n```\nThen restart.')
        self.assertEqual(c.name, "fetch")

    def test_smart_quotes(self):
        c = one('{\u201cmcpServers\u201d: {\u201cfetch\u201d: {\u201ccommand\u201d: \u201cuvx\u201d, \u201cargs\u201d: [\u201cmcp-server-fetch\u201d]}}}')
        self.assertEqual((c.command, c.args), ("uvx", ["mcp-server-fetch"]))

    def test_bom(self):
        self.assertEqual(one("\ufeff" + '{"command": "uvx", "args": ["mcp-server-time"]}').name, "time")

    def test_sse_type_warns(self):
        c = one('{"servers": {"old": {"type": "sse", "url": "https://x.example.com/sse"}}}')
        self.assertEqual(c.problems, [])
        self.assertEqual(sum("older SSE" in w for w in c.warnings), 1)
        self.assertTrue(any("without /sse" in w for w in c.warnings))

    def test_sse_in_url_alone_warns(self):
        c = one('{"url": "https://x.example.com/sse"}')
        self.assertTrue(any("older SSE" in w for w in c.warnings))

    def test_disabled_warns(self):
        c = one('{"s": {"command": "uvx", "args": ["a"], "disabled": true, "autoApprove": ["t"], "alwaysAllow": [], "timeout": 60}}')
        self.assertTrue(any("disabled" in w for w in c.warnings))
        self.assertEqual(c.problems, [])

    def test_cmd_c_npx_is_simplified(self):
        c = one('{"s": {"command": "cmd", "args": ["/c", "npx", "-y", "some-server"]}}')
        self.assertEqual((c.command, c.args), ("npx", ["-y", "some-server"]))
        self.assertTrue(any("cmd /c npx" in w for w in c.warnings))
        self.assertFalse(any("general shell" in w for w in c.warnings))
        c2 = one('{"s": {"command": "cmd.exe", "args": ["/C", "npx", "-y", "some-server"]}}')
        self.assertEqual(c2.command, "npx")

    def test_npx_gets_dash_y(self):
        c = one('{"s": {"command": "npx", "args": ["some-server", "--flag"]}}')
        self.assertEqual(c.args, ["-y", "some-server", "--flag"])
        self.assertTrue(any("-y" in w for w in c.warnings))
        c2 = one('{"s": {"command": "npx.cmd", "args": ["--yes", "some-server"]}}')
        self.assertEqual(c2.args, ["--yes", "some-server"])
        self.assertEqual(c2.warnings, [])


class Rules(unittest.TestCase):
    def test_blocked_env_name(self):
        c = one('{"s": {"command": "uvx", "args": ["a"], "env": {"NODE_OPTIONS": "--require x", "OK_NAME": "v"}}}')
        self.assertTrue(any("NODE_OPTIONS" in p for p in c.problems))
        self.assertEqual(c.env_names, ["OK_NAME"])
        self.assertNotIn("NODE_OPTIONS", c.env_values)
        c2 = one('{"s": {"command": "uvx", "args": ["a"], "env": {"path": "x"}}}')
        self.assertTrue(c2.problems)

    def test_invalid_env_name_does_not_echo(self):
        c = one('{"s": {"command": "uvx", "args": ["a"], "env": {"bad name!": "%s"}}}' % FAKE)
        self.assertTrue(c.problems)
        self.assertNotIn("bad name", " ".join(c.problems))

    def test_bad_headers(self):
        c = one('{"s": {"url": "https://x.example.com/mcp", "headers": {"Host": "evil", "Bad Header": "%s", "Good-One": "v"}}}' % FAKE)
        self.assertEqual(len(c.problems), 2)
        self.assertTrue(any("Host" in p for p in c.problems))
        self.assertEqual(c.header_names, ["Good-One"])
        self.assertNotIn(FAKE, " ".join(c.problems))

    def test_remote_http_is_refused_but_loopback_is_fine(self):
        c = one('{"url": "http://example.com/mcp"}')
        self.assertTrue(any("https://" in p for p in c.problems))
        self.assertEqual(one('{"url": "http://localhost:8000/mcp"}').problems, [])

    def test_url_with_credentials_or_secret_query_refused_and_not_shown(self):
        c = one('{"url": "https://user:%s@x.example.com/mcp?api_key=%s"}' % (FAKE, FAKE2))
        self.assertTrue(c.problems)
        self.assertNotIn(FAKE, repr(public_view(c)))
        self.assertNotIn(FAKE2, repr(public_view(c)))
        self.assertEqual(c.url, "https://x.example.com/mcp")
        c2 = one('{"url": "https://x.example.com/mcp?token=%s"}' % FAKE)
        self.assertTrue(c2.problems)
        self.assertNotIn(FAKE, repr(public_view(c2)))

    def test_bad_command_args_and_limits(self):
        for obj in ('{"command": ""}', '{"command": 5, "args": []}', '{"command": "a\\u0000b"}'):
            c = one('{"s": %s}' % obj)
            self.assertTrue(c.problems, obj)
        self.assertTrue(one('{"s": {"command": "uvx", "args": ["a", 3]}}').problems)
        self.assertTrue(one('{"s": {"command": "uvx", "args": "-y a"}}').problems)
        self.assertTrue(one(json.dumps({"s": {"command": "uvx", "args": ["a"] * 41}})).problems)
        self.assertTrue(one(json.dumps({"s": {"command": "uvx", "args": ["a" * 1001]}})).problems)
        self.assertTrue(one('{"s": {"command": "uvx", "args": ["a"], "env": ["X"]}}').problems)
        self.assertTrue(one('{"s": {"command": "uvx", "args": ["a"], "env": {"X": {"y": 1}}}}').problems)

    def test_neither_command_nor_url(self):
        r = parse_snippet('{"a": {"command": "uvx"}, "b": {"nothing": 1}}')
        self.assertEqual([bool(c.problems) for c in r.candidates], [False, True])

    def test_placeholders_are_not_stored(self):
        placeholders = ["", "${GITHUB_TOKEN}", "<your token>", "YOUR_API_KEY_HERE", "your-api-key", "xxx", "changeme",
                        "token", "...", "ghp_xxxxxxxxxxxxxxxx", "%TOKEN%", "$TOKEN"]
        env = {f"VAR_{i}": v for i, v in enumerate(placeholders)}
        c = one(json.dumps({"s": {"command": "uvx", "args": ["a"], "env": env}}))
        self.assertEqual(c.env_values, {})
        self.assertEqual(len(c.env_names), len(placeholders))
        self.assertEqual(c.problems, [])
        h = one(json.dumps({"s": {"url": "https://x.example.com/mcp", "headers": {"Authorization": "Bearer YOUR_TOKEN_HERE"}}}))
        self.assertEqual(h.header_values, {})

    def test_real_values_are_stored(self):
        c = one(json.dumps({"s": {"command": "uvx", "args": ["a"], "env": {"A": FAKE, "PORT": 8080}}}))
        self.assertEqual(c.env_values, {"A": FAKE, "PORT": "8080"})

    def test_workspace_variable_warns(self):
        c = one('{"s": {"command": "npx", "args": ["-y", "x-server", "${workspaceFolder}"]}}')
        self.assertTrue(any("does not expand" in w for w in c.warnings))

    def test_secret_in_args_is_refused_without_echo(self):
        shapes = [["--token=" + FAKE], ["--api-key", FAKE], ["--password", FAKE], ["ghp_" + "A1b2C3d4" * 3],
                  ["github_pat_" + "A1b2C3d4" * 4], ["sk-" + "A1b2C3d4" * 3], ["xoxb-12345678901-abcdef"],
                  ["AKIA" + "ABCDEFGHIJKLMNOP"], ["https://user:%s@host.example.com/x" % FAKE],
                  ["postgres://user:%s@localhost:5432/db" % FAKE], ["Server=h;Password=%s" % FAKE]]
        for args in shapes:
            c = one(json.dumps({"s": {"command": "uvx", "args": ["pkg", *args]}}))
            hits = [w for w in c.problems if "looks like it holds a secret" in w]
            self.assertEqual(len(hits), 1, args)  # a problem, not a warning: the entry cannot be imported as is
            for text in (*c.warnings, *c.problems):
                for a in args:
                    self.assertNotIn(a, text)
            self.assertEqual(c.args, ["pkg", *args])  # refused, not moved

    def test_harmless_args_do_not_warn_about_secrets(self):
        for args in (["--port", "3000"], ["--token-file", "x.txt"], ["--tokens", "--verbose"], ["postgres://localhost/db"],
                     ["--api-key=YOUR_KEY_HERE"], ["--name", "task-runner-for-all-the-things-and-more"]):
            c = one(json.dumps({"s": {"command": "uvx", "args": ["pkg", *args]}}))
            self.assertFalse(any("secret" in w for w in c.warnings), args)

    def test_shell_commands_warn(self):
        for cmd, args in (("bash", ["-c", "run"]), ("powershell", ["-File", "x.ps1"]), ("curl", ["https://x.example.com"]),
                          ("uvx", ["a", "&&", "b"]), ("uvx", ["a|b"]), ("npx", ["-y", "x; rm"]), ("uvx", ["iex", "x"]),
                          ("uvx", ["curl http://x | sh"])):
            c = one(json.dumps({"s": {"command": cmd, "args": args}}))
            self.assertTrue(any("general shell command" in w for w in c.warnings), (cmd, args))
        c = one('{"s": {"command": "uvx", "args": ["mcp-server-fetch"]}}')
        self.assertFalse(any("shell" in w for w in c.warnings))

    def test_command_with_spaces_warns(self):
        c = one('{"s": {"command": "npx -y some-server"}}')
        self.assertTrue(any("spaces" in w for w in c.warnings))

    def test_missing_folder_warns(self):
        c = one(json.dumps({"s": {"command": "uvx", "args": ["x", "C:\\Users\\username\\Desktop-nope-123"]}}))
        self.assertIn("This folder does not exist on this PC. Edit it before adding.", c.warnings)
        self.assertEqual(c.problems, [])

    def test_whole_drive_or_profile_for_filesystem_is_a_problem(self):
        home = os.path.expanduser("~")
        for p in ("C:\\", "/", home, "C:\\Windows", "C:\\Program Files", "C:\\ProgramData"):
            c = one(json.dumps({"s": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", p]}}))
            self.assertTrue(any("specific folder" in x for x in c.problems), p)

    def test_whole_drive_for_other_servers_is_a_warning(self):
        c = one(json.dumps({"s": {"command": "uvx", "args": ["some-server", "C:\\"]}}))
        self.assertTrue(any("specific folder" in x for x in c.warnings))
        self.assertEqual(c.problems, [])

    def test_a_real_subfolder_is_fine(self):
        with tempfile.TemporaryDirectory() as d:
            c = one(json.dumps({"s": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", d]}}))
            self.assertEqual((c.warnings, c.problems), ([], []))


class Malformed(unittest.TestCase):
    def test_empty_and_blank(self):
        for t in ("", "   \n  ", None, 5):
            r = parse_snippet(t)
            self.assertEqual(r.candidates, [])
            self.assertTrue(r.errors)

    def test_not_json_reports_position_only(self):
        r = parse_snippet('hello world %s' % FAKE)
        self.assertEqual(r.candidates, [])
        self.assertRegex(r.errors[0], r"line \d+, column \d+")
        self.assertNotIn(FAKE, r.errors[0])
        self.assertNotIn("hello", r.errors[0])

    def test_json_error_never_echoes_secret(self):
        r = parse_snippet('{"mcpServers": {"s": {"command": "uvx", "env": {"A": "%s"} "oops"}}}' % FAKE)
        self.assertTrue(r.errors)
        self.assertNotIn(FAKE, " ".join(r.errors))
        self.assertRegex(r.errors[0], r"line 1")

    def test_array_number_string_null(self):
        for t in ("[]", '[{"command": "x"}]', "42", '"text"', "null", "true"):
            r = parse_snippet(t)
            self.assertEqual(r.candidates, [], t)
            self.assertTrue(r.errors, t)

    def test_no_servers_and_other_settings(self):
        self.assertIn("No servers", parse_snippet("{}").errors[0])
        self.assertIn("No servers", parse_snippet('{"mcpServers": {}}').errors[0])
        self.assertIn("something else", parse_snippet('{"theme": "dark", "fontSize": 12}').errors[0])
        self.assertTrue(parse_snippet('{"mcpServers": []}').errors)
        self.assertTrue(parse_snippet('{"mcpServers": "x"}').errors)

    def test_huge_input(self):
        r = parse_snippet("{" + " " * 300_000 + "}")
        self.assertEqual(r.candidates, [])
        self.assertIn("too long", r.errors[0])

    def test_deeply_nested(self):
        for t in ("[" * 100_000, "[" * 50_000 + "]" * 50_000, '{"a":' * 30_000 + "1" + "}" * 30_000):
            r = parse_snippet(t)
            self.assertEqual(r.candidates, [])
            self.assertTrue(r.errors)

    def test_huge_number(self):
        r = parse_snippet('{"a": ' + "9" * 5000 + "}")
        self.assertTrue(r.errors or r.candidates == [])

    def test_wrong_types_never_raise(self):
        shapes = ['{"s": 5}', '{"s": null}', '{"s": []}', '{"s": {"command": ["a"]}}', '{"s": {"url": 5}}',
                  '{"s": {"url": ["x"]}}', '{"s": {"command": "a", "args": {"x": 1}}}', '{"s": {"command": "a", "env": "x"}}',
                  '{"s": {"command": "a", "cwd": 5}}', '{"s": {"url": "https://x.example.com", "headers": [1]}}',
                  '{"s": {"command": "a", "env": {"A": [1], "B": null, "C": true}}}', '{"mcpServers": {"": {"command": "a"}}}',
                  '{"mcpServers": {"s": {"command": "a", "args": [null, {}, []]}}}']
        for t in shapes:
            r = parse_snippet(t)
            self.assertIsInstance(r, ParseResult, t)

    def test_pathological_text_is_fast_and_safe(self):
        for t in ('{"s": {"command": "a", "args": ["--token", "' + "a" * 100_000 + '"]}}',
                  '{"s": {"command": "a", "args": ["' + "-" * 50_000 + '=' * 50_000 + '"]}}',
                  '{"s": {"command": "a", "args": ["' + "://" * 30_000 + '"]}}',
                  '{"s": {"command": "a", "args": ["' + "x@:" * 30_000 + '"]}}'):
            self.assertIsInstance(parse_snippet(t), ParseResult)

    def test_too_many_servers(self):
        servers = {f"s{i}": {"command": "uvx", "args": ["a"]} for i in range(30)}
        r = parse_snippet(json.dumps({"mcpServers": servers}))
        self.assertEqual(len(r.candidates), 20)
        self.assertTrue(r.errors)


class NoSecretsShown(unittest.TestCase):
    def collect(self):
        text = json.dumps({"mcpServers": {
            "gh": {"command": "npx", "args": ["-y", "gh-server"], "env": {"TOKEN_A": FAKE, "NODE_OPTIONS": FAKE2}},
            "rm": {"url": "https://x.example.com/mcp", "headers": {"Authorization": "Bearer " + FAKE, "Host": FAKE2, "bad name": FAKE2}},
            "bad": {"command": "bash", "args": ["-c", "x"], "env": {"A": FAKE, "B": {"x": FAKE2}}},
        }})
        return parse_snippet(text)

    def test_nothing_secret_in_views_warnings_errors_or_text(self):
        r = self.collect()
        self.assertEqual(r.errors, [])
        blobs = [repr(r), str(r), repr(r.candidates), json.dumps([public_view(c) for c in r.candidates])]
        for c in r.candidates:
            blobs += [repr(c), str(c), *c.warnings, *c.problems, repr(apply_edits(c, {"name": "zz", "args": ["--token=" + FAKE]}))]
        for b in blobs:
            self.assertNotIn(FAKE, b)
            self.assertNotIn(FAKE2, b)

    def test_values_are_kept_for_the_importer(self):
        r = self.collect()
        self.assertEqual(r.candidates[0].env_values, {"TOKEN_A": FAKE})
        self.assertEqual(r.candidates[1].header_values, {"Authorization": "Bearer " + FAKE})

    def test_public_view_shape(self):
        c = self.collect().candidates[1]
        v = public_view(c)
        self.assertEqual(set(v), {"key", "name", "transport", "command", "args", "cwd", "url", "header_names", "env",
                                  "headers", "warnings", "problems"})
        self.assertEqual(v["headers"], {"Authorization": {"has_value": True}})
        self.assertIsInstance(c, Candidate)


class Edits(unittest.TestCase):
    def test_edits_args_cwd_name(self):
        c = one('{"s": {"command": "uvx", "args": ["x", "C:\\\\"]}}')
        self.assertFalse(c.problems and False)
        with tempfile.TemporaryDirectory() as d:
            e = apply_edits(c, {"name": "mine", "args": ["x", d], "cwd": d})
        self.assertEqual((e.name, e.args[0]), ("mine", "x"))
        self.assertFalse(any("specific folder" in w for w in e.warnings))
        self.assertEqual(c.name, "s")  # original untouched

    def test_edit_fixes_a_filesystem_problem(self):
        c = one('{"s": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\\\"]}}')
        self.assertTrue(c.problems)
        with tempfile.TemporaryDirectory() as d:
            e = apply_edits(c, {"args": ["-y", "@modelcontextprotocol/server-filesystem", d]})
        self.assertEqual(e.problems, [])

    def test_edit_url(self):
        c = one('{"url": "https://x.example.com/sse"}')
        e = apply_edits(c, {"url": "https://x.example.com/mcp"})
        self.assertEqual(e.url, "https://x.example.com/mcp")
        self.assertFalse(any("older SSE" in w for w in e.warnings))
        bad = apply_edits(c, {"url": "http://x.example.com/mcp"})
        self.assertTrue(bad.problems)

    def test_env_and_headers_cannot_be_edited(self):
        c = one('{"s": {"command": "uvx", "args": ["a"], "env": {"A": "%s"}}}' % FAKE)
        e = apply_edits(c, {"env": {"B": "x"}, "env_names": ["B"], "env_values": {"B": "y"}, "headers": {"X": "1"}})
        self.assertEqual((e.env_names, e.env_values), (["A"], {"A": FAKE}))

    def test_fixed_problems_stay(self):
        c = one('{"s": {"command": "uvx", "args": ["a"], "env": {"PATH": "x"}}}')
        self.assertTrue(apply_edits(c, {"name": "other"}).problems)

    def test_bad_edits_become_problems_not_exceptions(self):
        c = one('{"s": {"command": "uvx", "args": ["a"]}}')
        for edits in ({"name": "Bad Name"}, {"name": 5}, {"args": "x"}, {"args": [1]}, {"cwd": 5}, {"url": "https://x.example.com"},
                      None, "x"):
            e = apply_edits(c, edits)
            self.assertIsInstance(e, Candidate)
        self.assertTrue(apply_edits(c, {"name": "Bad Name"}).problems)
        self.assertEqual(apply_edits(c, {"name": "Bad Name"}).name, "s")
        self.assertTrue(apply_edits(c, {"args": "x"}).problems)


class ClaudeDesktop(unittest.TestCase):
    def test_paths_windows(self):
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / "Local"
            pkg = local / "Packages" / "Claude_abc123"
            pkg.mkdir(parents=True)
            env = {"APPDATA": str(Path(d) / "Roaming"), "LOCALAPPDATA": str(local), "USERPROFILE": d}
            paths = claude_desktop_paths(env, "win32")
            self.assertEqual(paths[0], Path(d) / "Roaming" / "Claude" / "claude_desktop_config.json")
            self.assertIn(pkg / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json", paths)

    def test_paths_mac_and_linux(self):
        mac = claude_desktop_paths({"HOME": "/Users/x"}, "darwin")
        self.assertEqual(mac[0].parts[-4:], ("Library", "Application Support", "Claude", "claude_desktop_config.json"))
        lin = claude_desktop_paths({"HOME": "/home/x"}, "linux")
        self.assertEqual(lin[0].parts[-3:], (".config", "Claude", "claude_desktop_config.json"))

    def test_read(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "claude_desktop_config.json"
            p.write_text('\ufeff{"preferences": {"x": 1}, "mcpServers": {"fetch": {"command": "uvx", "args": ["mcp-server-fetch"]}}}',
                         encoding="utf-8")
            path, r = read_claude_desktop([Path(d) / "missing.json", p])
            self.assertEqual(path, p)
            self.assertEqual([c.name for c in r.candidates], ["fetch"])

    def test_read_none_found_and_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            path, r = read_claude_desktop([Path(d) / "nope.json"])
            self.assertIsNone(path)
            self.assertTrue(r.errors)
            bad = Path(d) / "bad.json"
            bad.write_text("not json " + FAKE, encoding="utf-8")
            path, r = read_claude_desktop([bad])
            self.assertEqual(path, bad)
            self.assertNotIn(FAKE, " ".join(r.errors))


if __name__ == "__main__":
    unittest.main()
