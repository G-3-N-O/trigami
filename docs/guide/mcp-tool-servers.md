# Tool servers (MCP)

This page is about tool servers that Trigami connects to. A tool server gives the AI extra tools: look things up on the web, work with files in one folder, read a database, use GitHub. They follow the Model Context Protocol (MCP). Open **Settings > Connections > Tool servers (MCP)**.

**A tool server is a program that runs on this computer as you, or a service on the internet that you give a key to.** Add only ones you trust. For the opposite direction, where another program such as Claude Code uses Trigami as its worker, see [Worker mode](worker-mode.md). Nothing is connected until you add a server, approve its exact command or address, and turn it on. Every time the AI wants to use a tool, you get a card that shows the exact request, unless you marked that one tool "Always allow".

## A rule of thumb

**Connect servers that DO things:** GitHub, databases, files, browsers, documentation lookup.

**Do not connect a server that is itself another AI.** If you want a stronger cloud model to help, use the **fallback model** (Models > Fallback model; see [The fallback model](fallback-model.md)). It stays visible, optional and approved by you each time, with a daily cap and a Private mode. Hiding a cloud AI behind a tool server would send your work to it quietly, which defeats keeping things local and private.

## Five ways to add a server

Under **Add a tool server** pick one of the five choices.

### 1. Popular servers (one click)

A short list of servers that are widely used: files in one folder, fetch a web page, GitHub, git, a real browser (Playwright), memory, time, and library documentation lookup. Each card says in one line what it does, what it needs (Node.js or uv), and a safety note you should read. Use the search box to narrow the list.

1. Press **Add** on a card. If it needs a folder, choose one specific folder. A whole drive or your whole user folder is refused, and a folder inside one of your projects is refused too. If it needs a secret (a GitHub token, a database connection string), type it in the password box; it goes straight to your system's secret store.
2. The server is added **off**. On its card press **Review and approve**, read the exact command, and approve it.
3. Turn it on and press **Test**. The first Test can take a minute because the server's package is downloaded.

If a card needs Node.js or uv and it is not installed, the card says so and offers **Install for me**. That installs it for your Windows user only, with no administrator prompt, after checking the download's signature or checksum.

### 2. Paste from a readme

Most servers publish a snippet like this for Claude Desktop, VS Code or Cursor:

```json
{ "mcpServers": { "files": { "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\Users\\me\\Documents"] } } }
```

Paste it into **Paste from a readme** and press **Read it**. Trigami accepts the Claude Desktop and Cursor form (`mcpServers`), the VS Code form (`servers`, with `type` and `inputs`), a single server on its own, several servers at once, and text with comments or trailing commas. You see a form for each server to review before anything is added: the program, the arguments (you can edit them), the address of a remote server, and the names of its settings. Warnings appear in plain words: a folder that does not exist on this PC, a drive root, a shell command that is not a tool server, an argument that looks like it carries a secret, `npx` without `-y` (Trigami adds it).

Secret values in the snippet (an API key in `env`, a token in `headers`) are moved to the system secret store when you press **Add selected**. They are never shown again, never written to the settings file, and never reach the AI. A placeholder such as `YOUR_API_KEY` is not stored; you type the real value on the server's card. The pasted text is cleared after a successful add.

### 3. From Claude Desktop

If Claude Desktop is installed on this PC, **From Claude Desktop** reads its settings file and lists its servers. You tick the ones to copy. The file is only read, never changed.

### 4. Remote server

A remote server runs on someone else's computer and is reached by a web address. Enter the address (it must start with `https://`; plain `http://` is allowed only for this computer, such as `http://localhost:8000/mcp`) and the **names** of any headers the server needs, such as `Authorization`. The header values are secrets; type them into the server's card after adding it. Approval covers the exact address and the header names; a different address or header asks you again.

Trigami speaks the Streamable HTTP connection. Servers that only offer the older SSE connection are not supported; try the address without `/sse`, often `/mcp`. Servers that need a **sign-in in a browser** (OAuth) are not supported yet. If the service gives you an access token, add it as an `Authorization` header with the value `Bearer <your token>`.

### 5. Other program

Type the name, program, arguments (one per line), an optional working folder, and the names of the secret settings. This is the original form.

## Status and problems

Each server shows **Running**, **Stopped**, **Off** or **Failed: the reason**. The reason is the real one: the program was not found, it stopped right away with an error, the server rejected the token, a certificate could not be verified. **Show log** shows the last lines the server printed; secrets are hidden in it.

If a server needs Node.js (`npx`) or uv (`uvx`) and they are missing, the card says exactly that and offers the per-user install, or a link to the official download.

## Big servers and small models

Big gateway servers such as Docker MCP Gateway, Composio, Zapier, Pipedream and MetaMCP expose dozens to hundreds of tools, and the definition of every enabled tool (its name, description and settings) is sent with every message. That can fill a local model's memory before you type a word, so the model has less room to think and may pick the wrong tool.

- **The notice.** When the enabled tools would use more than about 10% of the model's memory, or there are more than 40 of them, a notice appears at the top of the Tool servers panel and in the chat status line: "Your tool servers add about N tokens per message (X% of this model's memory); turn off tools you don't need." The sizes are rough estimates (characters divided by four). If the model's memory size is not known, 8,192 tokens is assumed and the notice says so.
- **Only these tools.** After you press Test, each server card lists its tools with a checkbox for each, all ticked. Untick what you do not need. A tool that is off is never sent to the model, so the model cannot call it, and the notice shrinks. With more than 20 tools there is a search box, and Select all and Select none act on the tools the search shows. The choice is remembered per server and is not part of the approval, so changing it does not ask you to approve the server again. In the terminal view, type the tool names to turn off, separated by commas, and press Save tools.
- **"Always allow" marks** stay as they were, but do nothing while the tool is off.
- Up to 500 tools per server are listed for you to pick from, and at most 100 enabled tools per server are sent to the model. For a gateway with hundreds of tools, also set up the gateway itself to expose only the tools or profiles you need.
- Services that only sign in through a browser (OAuth), such as Composio's Rube, are not supported yet; if the service gives you an access token, use **Remote server** with an `Authorization` header.

## What keeps this safe

- You approve the exact command (or address) first, and again whenever the program, its arguments, its folder, the setting names or the address change.
- Tool uses ask every time unless you marked that one tool "Always allow". The mark is dropped if the server changes the tool.
- What a server returns is treated as data from outside, never as instructions.
- Secrets live in the system secret store. They are not in the settings file, the audit log, the screen or the log view.
- A program's working folder is outside your projects, and a program that lives inside a project folder is refused.
- A remote address cannot contain a password or a key; keys go in headers. Redirects are not followed, so a header is never sent to another address. No proxy is used.
- **Braveheart turns the questions off.** With Braveheart on, tool calls run without cards, and no restriction line covers them. Keep it off whenever a server can change things you care about.

## Good to know

- Servers are fetched by `npx` or `uvx` when they start, so the first start needs the internet. The popular list pins exact versions, so a new release of a package does not reach you until Trigami's list is updated.
- The **Fetch** server reads any web address the AI picks. It does not have the protections of Trigami's own web tools, and its own check against private network addresses is only partial. Prefer Trigami's built-in web tools unless you need it, and read each request on the card.
- SQLite is not on the popular list: the original server was retired and none of the replacements has been checked yet. Add one with **Paste from a readme** if you trust it.

## Troubleshooting

- **Test says it could not start.** The card shows the real reason. "Not found" means Node.js or uv is not installed or not on your PATH; use the card's install button, or the full path to the program.
- **Test works but no tools appear.** The server may need a secret value (a token). Type it on the card, then Test again.
- **It asks for approval again.** The command, arguments, start folder, setting names, address or program file changed. Review and approve once more.
- **A tool call is refused or never appears.** The server is off, the tool is turned off in its list, the tool changed since you allowed it, or the card was declined. Check the server's switch and the Activity screen.
- **It stopped answering.** Trigami stops a server that stops answering. Turn it off and on, then Test.
- More general fixes are in [Troubleshooting](troubleshooting.md).
