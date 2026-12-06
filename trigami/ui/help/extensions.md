# Extensions

An extension adds something to Trigami: a color theme (a skin), a tool the AI can use, a read-only panel, or a model endpoint you can add. Open **Settings > Connections > Extensions** to see what is installed, turn one on or off, open its panels and remove it (in the terminal view, type `/extensions`). Extensions are free; they are part of the core.

**Code from an extension runs on this computer. Install only extensions you trust.** A color theme is only colors and runs no code. Trigami never downloads, installs or updates an extension by itself.

## How an extension runs

Extension code runs in a **separate process of its own**, started for each call. It shares nothing with Trigami: it cannot see your settings, your safety rules, your keys or your license. Where Windows or Linux can confine it, the operating system also limits it: it reads its own folder, writes only its own data folder, and has no network unless it declared one. The Extensions page tells you when a PC cannot do that. The permissions an extension lists (`files`, `network`) are then what the author says, not a lock.

An extension that presents itself as an official Trigami extension must carry a valid signature and shows **Official, verified**. One without a signature but claiming to be official is refused. Everyone else shows **Community**.

## Turning one on

Every extension is installed **off**. Turn it on for one project at a time. Before it turns on you see what it asks for, in plain words, and you confirm. In the terminal view, `/extensions on NAME` shows the same list and tells you the short fingerprint to type to confirm.

If any file of an extension changes after you turned it on, it switches itself off until you look at it and turn it on again.

Three examples come with the source (folder `extensions/examples`) and one ships inside Trigami:

- **aurora** (inside Trigami): a green color theme.
- **midnight-skin**: a blue color theme.
- **text-stats**: a tool that counts lines, words and characters.
- **word-count** (inside Trigami): a small tool.

## What the safety rules still do

- **Every tool an extension adds asks you first**, like a tool server does.
- An extension can watch a run and add a stop or a question before a tool runs. It can never remove a stop or a question that your own rules added. If its watcher fails or takes too long, Trigami asks you.
- An isolated extension cannot call Trigami's tools. It returns data from its own tool.
- A model endpoint an extension offers is added only when you press the button and confirm.
- While the line "Protect Trigami's own settings, spending limits and activity record" is on (the default under Braveheart), an extension cannot change your policy, your safety level or the spending limit.

## Adding and removing

Put the extension's folder, with its `trigami-extension.toml` inside, in the `extensions` folder of your Trigami data folder (`%APPDATA%\trigami` on Windows, `~/.trigami` elsewhere). **Remove** in Settings deletes that folder and turns the extension off everywhere.

Code extensions need Python 3.9 or newer installed on the PC (python.org).

## Writing one

The full guide, the template and the manifest reference are in `docs/EXTENSIONS.md` in the source. The short version: a manifest names the extension and lists everything it does, and `main.py` has a `register(api)` function.

```toml
name = "text-stats"
version = "1.0.0"
author = "You"
api_version = 2
permissions = ["tools"]

[[tools]]
name = "stats"
description = "Count the lines, words and characters of a piece of text."
```

```python
def register(api):
    api.tool("stats", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
             lambda args: str(len(args["text"].split())))
```

Permissions: `tools`, `hooks`, `panels`, `theme`, `providers`, and the notes `files` and `network`. Everything the code registers must be in the manifest. A manifest for an extension API this Trigami does not speak is refused with a message.
