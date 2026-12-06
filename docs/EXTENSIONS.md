# Extensions kit (extension API 2, build 39)

An extension is a folder with a manifest and (optionally) a Python file. It can add **tools**, watch **steps** with hooks, show a read-only **panel**, change the **colors** (a skin), or offer a **model endpoint** (provider) that the person can add. Extensions are free. The template is `extensions/template`, the examples are `extensions/examples/text-stats` (a tool) and `extensions/examples/midnight-skin` (a skin).

## What changed in API 2

- Extension code outside Trigami runs in **a separate process**, one process per call, and never in Trigami's own process. API 1 manifests still load, but their code is isolated too. The built-in examples that ship inside the program (`aurora`, `word-count`) are the only code that still runs in-process.
- New: `panels`, `providers`, `official`.
- An isolated extension cannot use `call_tools` (the manifest is refused with a message that says so): return data from your own tool instead.

## Install

Copy the folder into `<Trigami data folder>/extensions/<name>/` (`%APPDATA%\trigami` on Windows, `~/.trigami` elsewhere). Settings > Extensions lists it, **off**. Turn it on per project (the confirm card shows what it asks for and its fingerprint); **Remove** deletes the folder. Code extensions need Python 3.9 or newer on the PC.

## The manifest (`trigami-extension.toml`)

Read without running any code. Unknown keys are refused. See `extensions/template/trigami-extension.toml` for a commented example.

| Key | Meaning |
|---|---|
| `name`, `version`, `author`, `description` | `name` is lowercase letters, digits, hyphens (at most 40) |
| `api_version` | `1` or `2`. `panels`, `providers` and `official` need `2`. Anything else is refused with a plain message |
| `permissions` | any of `tools`, `hooks`, `panels`, `theme`, `providers`, `call_tools` (built-in extensions only), `files`, `network` |
| `hooks` | `on_start`, `before_model_call`, `after_model_call`, `before_tool_call`, `after_tool_call`, `on_plan_update`, `on_compaction` |
| `[[tools]]` | `name`, `description` (up to 20) |
| `[[panels]]` | `id`, `title` (up to 10) |
| `[[providers]]` | `name`, `protocol` (`openai`, `ollama`, `anthropic`), `base_url` (http or https), optional `model`, `description` |
| `[theme]` | `label`, `[theme.dark]`, `[theme.light]` with hex colors; keys are the names Trigami's window and terminal share |
| `entry` | the Python file with `register(api)`; default `main.py` |
| `official` | `true` claims to be an official Trigami extension: it loads only with a valid signature |

Declaring a feature without its permission is refused (`tools` needs `permissions = ["tools"]`, and so on), so the confirm card is the whole truth.

## The code (`main.py`)

```python
def register(api):
    api.tool("shout", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
             lambda args: args["text"].upper())
    api.hook("before_tool_call", lambda p: api.deny("no") if p["name"] == "shell" else None)
    api.panel("about", lambda: {"blocks": [{"type": "text", "text": "Hello"}]})
```

Trigami imports your file, calls `register(api)`, then runs the one thing it was asked to (a tool, a hook or a panel) and reads the last line your process prints. So keep `register` quick and do no work at import time. Anything you `print` goes to a log, not to the answer.

`api` has: `tool(name, parameters, func)`, `hook(event, func)`, `panel(id, func)`, `deny(reason)`, `confirm(reason)`, `log(text)`, `data_dir` (a folder only you may write), `name`, `version`. Tool parameter schemas are small: type `object`, properties of type `string` or `integer`, a `required` list. Everything registered must be declared in the manifest, or the extension does not load.

- **Tools** are shown to the model as `ext-NAME__tool`. Every call asks the person first. The result reaches the model labeled as data, not instructions.
- **Hooks** get a copy of the event data. `before_tool_call` may return `api.deny(why)` or `api.confirm(why)`; anything else it returns is ignored, so a hook can only add a stop. If the hook crashes or takes longer than 12 seconds, Trigami asks the person. Other hooks may return a short `nudge` text.
- **Panels** return plain data Trigami draws: blocks of `{"type": "text", "text": ...}`, `{"type": "list", "items": [...]}` and `{"type": "kv", "rows": [[label, value], ...]}`. No markup and no scripts ever reach the page.
- **Providers** are declarations only. The Extensions page shows an **Add model endpoint** button; the person confirms and Trigami adds an ordinary model entry named `ext-NAME-PROVIDER`. The extension sends nothing and gets nothing back.
- **Skins** are a `[theme]` table. No code.

Try your extension without Trigami: copy `trigami/extensions/sdk/trigami_sdk.py.txt` to `trigami_sdk.py` and run `python trigami_sdk.py main.py --describe`, or `... --tool NAME '{"text": "hi"}'`.

## What an extension can and cannot do

Each call runs as its own process:

- **No shared memory.** It never sees Trigami's settings, policy, audit log, secrets or **license**: none of those objects exist in its process, and its environment carries no `TRIGAMI_*` variable except its own name, version and data folder. Pro internals are never exposed; if a feature is Pro, Trigami decides before it ever calls the extension.
- **OS confinement where available** (Windows restricted token and Job object, Linux): it can read its own folder, write only its own data folder (`%LOCALAPPDATA%\Trigami\ext\data\<name>` on Windows, `~/.local/share/trigami/ext/data/<name>` elsewhere), and has no network unless it declared `network`. The Trigami data folder, where the license and the secrets live, is closed to it. On a PC where the sandbox cannot run, the process still runs with a scrubbed environment but is NOT confined, and `files` and `network` are then descriptions, not locks. **Known gap in 1.3.0: the Extensions page does not yet say which of the two applies on this PC** (a per-PC label is planned for build 40); treat every code extension as unconfined unless you know the sandbox is set up.
- Time limits: 25 s to describe, 40 s per tool call, 12 s per hook, 20 s per panel. A call that hangs, crashes or answers with garbage is an error for that call only.
- The built-in policy still applies to everything the model does with the tool's result.

Keep `TRIGAMI_HOME` under the user profile (the default). A data folder in a world-readable place such as `C:\lab` weakens the confinement, because the sandbox can read whatever the Users group can read.

The honest limit: without OS confinement, an extension is a program running as you. Install only what you trust.

## Official extensions and signatures

An extension is **official** when it ships inside Trigami (verified by the signed installer) or when its folder has a valid `trigami-extension.sig`. The signature is Ed25519 over the extension's digest (a hash of every file except the signature) made with the official extension key; the public key is embedded in the program (`EXTENSION_PUBLIC_KEYS`). Change any file and it stops matching.

An extension that **presents itself as official** (`official = true`, the author `Trigami`, or a name starting with `trigami-`) but has no valid signature is **refused**, not downgraded: it is listed with the reason and never loads. All other extensions are **Community**: unsigned is fine, with the usual confirm.

To sign (the owner, with the official key file; never put it in the repo):

```
python tools/extensions/sign_extension.py <extension folder> <extension-private.jwk.json>
```

## Layout of the code

`trigami/extensions/` : `manifest.py` (parse and validate), `discover.py` (find extensions, compute the digest, check signatures), `signing.py`, `process.py` (run a call in its own confined process), `sdk/trigami_sdk.py.txt` (the runner the child process executes; stored as data so the packaged program can write it out), `host.py` (loads enabled extensions, proxies, hook merging), `store.py` (which extension is on for which project). GUI routes are in `ui/extensions_api.py`.

## Tests

`tests/test_extension_process.py`: separate process and scrubbed environment, sandbox arguments (only the extension's own folders; network only when declared), license state invisible, undeclared registrations refused, `call_tools` refused, hang and crash contained, hook veto rules (deny, confirm, no allow, crash asks, hang asks), signatures (unsigned official refused, valid loads, tampered breaks, wrong key, copied signature), the template and both examples, remove, panels, providers. The older in-process tests (`tests/test_extensions.py`) still cover the policy gate and the hook semantics for built-in extensions.
