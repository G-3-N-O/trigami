# Tool servers (MCP): connect programs that do things

A **tool server** is a small program that gives Trigami extra tools: read a folder, search GitHub, query a database, fetch a web page, look up documentation. It speaks the Model Context Protocol (MCP), so many ready-made ones exist. Open **Settings > Connections** to add one. (The short reference is in the app under Help, "Tool servers (MCP)".)

## A rule of thumb

**Connect servers that DO things:** GitHub, databases, files, browsers, documentation lookup.

**Do not connect a server that is itself another AI.** If you want a stronger cloud model to help, use the **fallback model** (Settings > Models). It stays visible, optional and approved by you each time, with a daily cap and a Private mode. Hiding a cloud AI behind a tool server would send your work to it quietly, which defeats keeping things local and private.

## Add one

1. Open **Settings > Connections** and find **Add a tool server**.
2. Fill in: a **name** (lowercase letters, digits and dashes), the **command** (the program), the **arguments** (one per line), and the **names** of any environment variables it needs (for example `GITHUB_PERSONAL_ACCESS_TOKEN`). Press **Add**. The server stays off.
3. If it needs a secret, type the **value** now. It goes into your system's secret store, never into a file.
4. Press **Review and approve**. You see the exact program, arguments, start folder and variable names. Type `run` to approve exactly that. If any of it changes later, or the program file changes, you are asked again.
5. Turn it **on**, then press **Test**. Trigami starts it for a moment and lists its tools.
6. Optional: mark a tool you trust as **Always allow**. Only you can do this, from this screen.

Only servers that run on your own computer and talk over standard input and output ("stdio") work today. Servers you reach over the web are not supported yet.

## How it stays safe

- **Approve first.** Nothing runs until you approve the exact command.
- **Every use asks.** Each tool call shows a card with the server, the tool and the exact arguments, unless you marked that tool Always allow (and it asks again if the tool's description or inputs change).
- **Results are untrusted data.** What a server says is shown to the model as information from outside, never as instructions. Long results are shortened and pictures become a short note.
- **A server cannot change your settings** or approve anything.
- **Braveheart turns the questions off.** With Braveheart on, tool calls run without cards (no restriction line covers them). Keep it off whenever a server can change things you care about.
- A tool server is a program that runs **as you**. Add only ones you trust, and give it the smallest access it needs.

## Three examples

These need Node.js (for `npx`) or uv (for `uvx`) on your PC. Package names change now and then; check the server's own page if a command fails.

**1. Files in one folder** (the official filesystem server)

| Field | Value |
| --- | --- |
| Name | `files` |
| Command | `npx` |
| Arguments | line 1: `-y`, line 2: `@modelcontextprotocol/server-filesystem`, line 3: the folder, for example `C:\Users\you\Documents\notes` |
| Environment variables | none |

The server can reach only the folder you list. Give it a folder you are happy to share, not your whole drive.

**2. GitHub** (GitHub's own server)

| Field | Value |
| --- | --- |
| Name | `github` |
| Command | the full path to `github-mcp-server.exe` from its releases page (github.com/github/github-mcp-server) |
| Arguments | `stdio` |
| Environment variables | `GITHUB_PERSONAL_ACCESS_TOKEN` |

Create a token at github.com with only the access you want the assistant to have (a read-only token is a good start), then type it as the value when asked. The older npm package `@modelcontextprotocol/server-github` still works with `npx -y` but is no longer maintained.

**3. Fetch a web page as text** (the official fetch server)

| Field | Value |
| --- | --- |
| Name | `fetch` |
| Command | `uvx` |
| Arguments | `mcp-server-fetch` |
| Environment variables | none |

Trigami already has its own web tools, so you may not need this one; it is a good first server to try because it needs no secret.

## Troubleshooting

- **Test says it could not start.** Run the same command in a terminal. "Not found" means Node.js or uv is not installed, or the command is not on your PATH; use the full path to the program.
- **Test works but no tools appear.** The server may need an environment variable value (a token). Type it under the server, then Test again.
- **It asks for approval again.** The command, arguments, start folder or program file changed. Review and approve once more.
- **A tool call is refused or never appears.** The server is off, the tool changed since you allowed it, or the card was declined. Check the server's switch and the Activity screen.
- **It stopped answering.** Trigami stops a server that stops answering. Turn it off and on, then Test.
- More general fixes are in [Troubleshooting](troubleshooting.md).
