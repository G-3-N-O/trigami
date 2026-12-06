"""Ready-to-paste setup text for each client, built from the real command on this computer.

Formats checked against the clients' own documentation (October 2026):
Claude Code `claude mcp add --transport stdio NAME -- COMMAND ARGS` and `.mcp.json`;
Claude Desktop `claude_desktop_config.json` `mcpServers`; Codex `~/.codex/config.toml` `[mcp_servers.NAME]`.
"""

from __future__ import annotations

import json
import subprocess
import sys

from ..frozen import executable_path, is_frozen

CLIENTS = (("claude-code", "Claude Code"), ("claude-desktop", "Claude Desktop"), ("codex", "Codex"))


def server_command(models: str = "") -> tuple[str, list[str]]:
    """(program, arguments before the caller label). A frozen build is its own program; otherwise Python runs the package."""
    if is_frozen():
        prog, base = executable_path(), []
    else:
        prog, base = sys.executable, ["-m", "trigami"]
    args = [*base, "serve-mcp"]
    if models:
        args += ["--models", models]
    return prog, args


def _shell_quote(s: str) -> str:
    return subprocess.list2cmdline([s]) if sys.platform == "win32" else (
        s if s and all(c.isalnum() or c in "/._-:=" for c in s) else "'" + s.replace("'", "'\\''") + "'")


def _toml_literal(s: str) -> str:
    # A single-quoted TOML literal string takes backslashes as they are (Windows paths).
    return "'" + s + "'" if "'" not in s else json.dumps(s)


CLAUDE_CODE_TIMEOUT_NOTE = (
    "Long tasks: run_task can wait for the whole task, but Claude Code gives up on a tool call after its own timeout. "
    "Set the environment variable MCP_TOOL_TIMEOUT (in milliseconds) to more than the longest wait_seconds you "
    "will use, for example MCP_TOOL_TIMEOUT=1200000 for 20 minutes, in the shell that starts Claude Code or under "
    "\"env\" in its settings.json.")
CODEX_TIMEOUT_NOTE = (
    "Long tasks: Codex stops a tool after 60 seconds unless tool_timeout_sec is longer than the wait_seconds you "
    "use. The block below sets it to 900; raise it for longer tasks.")


def snippets(models: str = "") -> dict[str, dict]:
    prog, args = server_command(models)
    out: dict[str, dict] = {}
    for key, title in CLIENTS:
        full = [*args, "--caller", key]
        line = " ".join(_shell_quote(p) for p in [prog, *full])
        entry = {"command": prog, "args": full}
        if key == "claude-code":
            out[key] = {
                "title": title,
                "command_line": f"claude mcp add --transport stdio --scope user trigami -- {line}",
                "file_name": ".mcp.json (in a project folder, to share it with that project only)",
                "file_text": json.dumps({"mcpServers": {"trigami": entry}}, indent=2),
                "note": CLAUDE_CODE_TIMEOUT_NOTE,
            }
        elif key == "claude-desktop":
            out[key] = {
                "title": title,
                "file_name": r"%APPDATA%\Claude\claude_desktop_config.json (Mac: ~/Library/Application Support/Claude/claude_desktop_config.json)",
                "file_text": json.dumps({"mcpServers": {"trigami": entry}}, indent=2),
            }
        else:
            toml = "\n".join([
                "[mcp_servers.trigami]",
                f"command = {_toml_literal(prog)}",
                "args = [" + ", ".join(_toml_literal(a) for a in full) + "]",
                "startup_timeout_sec = 30",
                "tool_timeout_sec = 900",
            ])
            out[key] = {"title": title, "command_line": f"codex mcp add trigami -- {line}",
                        "file_name": "~/.codex/config.toml", "file_text": toml,
                        "note": CODEX_TIMEOUT_NOTE}
    return out
