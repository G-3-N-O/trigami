# Tool servers (MCP)

A tool server gives the AI extra tools, such as a file indexer, a database browser or a calendar. It follows the Model Context Protocol (MCP). Open **Settings > Connections** to add one.

**A tool server is a program that runs on this computer as you.** Add only ones you trust. Nothing is connected until you add a server, approve its exact command, and turn it on.

## Adding a server

Open **Add a tool server** and pick one of five choices.

- **Popular servers:** a short list with one-line descriptions, what each needs and a safety note. Press **Add** on a card; folders and secrets are asked for right there. If Node.js or uv is missing, the card offers **Install for me** (your Windows user only, no administrator prompt).
- **Paste from a readme:** paste the JSON a server publishes for Claude Desktop, VS Code or Cursor, press **Read it**, review each server, then **Add selected**. Secret values in the snippet go straight to the secret store and are never shown again.
- **From Claude Desktop:** reads Claude Desktop's settings file on this PC and lets you pick which servers to copy.
- **Remote server:** a web address (`https://`, or `http://localhost` for this computer) and the names of any headers. Header values are secrets you type on the server's card. Servers that need a browser sign-in (OAuth) are not supported yet; a token can go in an `Authorization` header as the word `Bearer`, a space and the token.
- **Other program:** a name, a program, arguments (one per line) and the names of secret settings.

Every new server is added **off**. Press **Review and approve** to see the exact program, arguments, folder and setting names (or the exact web address and header names), and type `run` to approve. If any of those change later, the approval is dropped and you are asked again. Then turn the server on and press **Test**. The first Test can take a minute while the server's package downloads.

Each server shows **Running**, **Stopped**, **Off** or **Failed: the reason**, and **Show log** shows what it printed (secrets hidden).

## Every use asks first

Each time the AI wants to use one of a server's tools, you see a card that names the server, the tool and the exact arguments. A tool you trust can be marked **Always allow** in this screen; it asks again if the tool's description or inputs change, and you can undo it any time. Only you can set it: neither the AI nor the server can.

## Big servers and small models

Big gateway servers (Docker MCP Gateway, Composio, Zapier, Pipedream, MetaMCP) expose hundreds of tools, and every tool's definition is sent with every message, which can fill a small local model's memory. When your tools use more than about a tenth of the model's memory, or there are more than 40, a notice at the top of this panel and in the chat status says how much, and asks you to turn off tools you do not need.

Press **Test** on a server, then untick tools under **Only these tools**. A tool that is off is never sent to the AI. With more than 20 tools there is a search box, and **Select all** and **Select none** work on the tools the search shows. Your choice is remembered, and it does not need a new approval.

## What a server cannot do

- Its tools are named `server__tool`, so they can never replace the built-in tools.
- What a server says (descriptions and results) is treated as data from outside, not instructions. It is shortened if it is very long, and pictures and files become a short note.
- A server cannot change your safety settings, approve anything, or ask the AI's model questions.
- A server that stops answering is stopped, and all servers stop when you close the app.

The settings file is `mcp/mcp.json` in the Trigami settings folder, which the AI cannot read or change. Change a program or its arguments only from this computer's own window.
