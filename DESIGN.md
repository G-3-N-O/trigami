# Trigami design

Trigami is a lightweight, model-agnostic, safe-by-default agent harness. Point it at any chat model (local or hosted), give it
a task and a project folder, and it runs a tool-using loop in which every tool call passes through one permission gate.

This is the public summary of the design. Section numbers match the "ARCHITECTURE 1.x" notes in code comments and tests,
so a note such as "ARCHITECTURE 1.21" in a docstring points at section 1.21 below. The user-facing details are in
[docs/REFERENCE.md](docs/REFERENCE.md), the in-app help pages and [SECURITY.md](SECURITY.md). The source lives at
https://github.com/G-3-N-O/trigami.

## Design stance

- **The gate is the only safety layer.** Local models may have refusals removed, and any model can be talked into anything
  by text it reads. So nothing safety-relevant lives in the prompt. Model output is data, never authority.
- **The gate never looks at which model is loaded.** The same rules, approvals and deny list apply to every model.
- **Simple by default.** Tuning runs automatically; the person sees at most one plain line, and every advanced knob lives
  under Settings > Advanced (1.18).
- **Small dependency set.** Python 3.12, `httpx`, the standard library and a few file-format libraries. No agent framework.

## 1. Layers

```
CLI / GUI / TUI / phone  ->  Agent loop  ->  Provider  ->  model endpoint
                                 |
                                 v
                             Executor --> policy.check() --> allow | confirm | deny
                                 |              (+ audit log of every decision)
                                 v
                   Tools (shell, files, web, Office, MCP servers, network machines)
```

### 1.1 Providers

One internal message format (OpenAI-style). Adapters translate at the edge: the OpenAI-compatible protocol (Ollama,
LM Studio, llama.cpp, vLLM, OpenAI and anything that speaks the same dialect), Anthropic Messages, and Ollama's native API.
Streaming is optional per run. Errors are normalized and never include request headers or keys. The model registry
(`models.toml`, see `models.example.toml`) holds the NAME of the environment variable for a key, never the key; a pasted key
is kept only in the operating system's secret store. Tool calls use the native tool API or a fenced-JSON text mode for
small models that cannot call tools reliably.

### 1.2 Tools

Built in: `shell`, `read_file`, `write_file`, `edit_file`, `fetch_url`, `web_search` (DuckDuckGo, no key), the internal
`plan` tool, and the Office tools that make and read Word, Excel and PowerPoint files. MCP tools (1.25) and network-machine
tools (1.21) go through the same executor and gate. `write_file` to an existing file needs a `read_file` of it in the same
run first, and the file must not have changed since.

### 1.3 The permission choke point

`policy.check(tool, args) -> Decision` with the verdict `allow`, `confirm` or `deny`. The executor calls it before every tool
call, with no exceptions and no bypass flag or environment variable. Tool code never decides its own permissions. A confirm
asks a person (dialog, terminal prompt or phone); when nobody can be asked, a confirm is a deny.

Evaluation order, always: (1) the **hard-deny set** by fully resolved path; (2) the **base rules** (allowed folders and
their read-only or read-write mode, huge writes, destructive commands); (3) **toggles and the profile**, which may turn a
remaining confirm into allow but never touch a deny or a locked confirm.

- **Files** are confined to the allowed folders after full resolution (`..`, symlinks, junctions, 8.3 names, case on
  Windows). UNC and device paths, drive-relative paths and alternate data streams are rejected.
- **Shell** commands are auto-allowed only when the whole string is a plain, allowlisted read inside the allowed folders;
  everything else asks. Destructive commands are denied token by token. Every token is run through the same path guard.
- **Web** fetches are GET-only by default, resolve the host once and connect to exactly that address (no DNS rebinding), never
  read proxy variables, and ask before reaching a local or private address.
- **Hard-deny** covers the config folder (settings, policy files, the audit log, the spend ledger), the model registry, the
  harness's own code and Python environment, and the credential folders of the official CLIs. It holds in every profile.
- **Braveheart** is the person's explicit "no rules" switch: one setting in the global config (never per project, never from
  the environment), a loud banner while it is on, and the audit log keeps recording.
- **Audit log**: one JSON line per decision, with contents and request bodies logged as sizes and secrets redacted.

### 1.4 Keeping a run on track

The goal is stored outside the chat history and re-anchored at the end of every request (never in the system message, so the
prompt prefix stays cacheable). The model keeps a plan through the `plan` tool. Loops, repeats and stalls are detected; a
denied or declined call repeated ends the run at once. A stuck run climbs a short ladder (re-anchor, split the step, switch
tool mode, optionally ask a stronger model) before it stops. Context is measured before every call and compacted when it
fills; compaction summaries are labeled untrusted.

### 1.6 Fallback to a stronger model

Off by default. When it is on, only the stuck step goes out, under a daily cap and a per-task limit kept in a ledger the
model cannot touch. Back ends: an API key, the person's own installed official CLI (Trigami never reads its credentials), or
a ChatGPT sign-in held only in the OS secret store. Private mode (1.30) scrubs what is sent.

### 1.7 Remote access

The GUI server binds to loopback by default and refuses a network bind without its token. Approvals can go to the person's
phone; a confirm is never approved by the transport on its own.

### 1.9 Extensions

Extensions are declared by a manifest that is read without running code, enabled per project after a confirm that lists their
permissions, and pinned by a digest (a changed file turns the extension off). Extension tools go through the same gate.

### 1.13 to 1.16 Models, engines and Rig Score

Find a model reads the hardware without admin rights and lists what fits; nothing is downloaded by the scan. Rig Score runs a
public set of coding tasks in a throwaway folder, only after the person confirms, and keeps results on this computer.

### 1.21 Network machines

The agent can work on machines the person added by hand over SSH: per-machine policy (read-only by default, every action asks
by default), host-key pinning, passwords and key files never visible to the model, and output treated as untrusted data.

### 1.23 The OS sandbox

Text checks on command lines are a speed bump; the sandbox is the enforcement. The shell and everything it starts run confined
by the operating system (a restricted token with a per-project SID, a desktop of its own and a job object on Windows;
bubblewrap on Linux), with no network by default. Writes work only in the project's read-write folders; the user profile,
credential stores and other projects stay out of reach. Turning the sandbox off is a flagged risky setting shown in the banner.

### 1.24 Sharing a model between your computers

One strong computer serves its model to the person's other computers over HTTPS, paired with a one-time code. The shared
computer only answers chat requests; it never runs the other computer's tools.

### 1.25 MCP tool connections

Off by default. A server runs only after the person approved its exact command (and again when it changes); its tools are
namespaced, every call asks unless the person marks a tool "always allow", and what it returns is untrusted data.

### 1.27 Trigami as a worker

`trigami serve-mcp` is a stdio MCP server, so Claude Code, Claude Desktop or Codex can hand a task to a local model under
Trigami's gate. The owner switches it on and chooses which callers may use it.

### 1.29 Memory, Wisdom and skills

Short notes, lessons and saved how-tos carry across chats. Each exists only because the person approved it (or let Trigami
approve safe ones). All of it reaches the model as data, never as instructions; it cannot change a rule or skip an approval.

### 1.30 Private mode

A per-project switch that scrubs names and private words from anything a fallback hand-off sends.

### 1.31 Long jobs

A **verification gate** decides whether a plan step counts as done: a step must show real tool work since it opened, a step that
says "write" or "fix" needs a changed file, and a step that says "test" needs a passing test. Long goals run as milestones with
git checkpoints, so a job can stop, resume and roll back.

## 2. Open core

The harness in this repository is the whole product and is MIT licensed. Pro is the signed build with automatic updates, the
phone console, full browsing, the administrator helper and support. Pro features are switched by
`trigami.licensing.allows(<feature>)`; without the private Pro package or a valid key they return False and the app runs as
Free. Safety features are never gated.

## 3. Non-goals

- No agent framework, no vector database, no hidden prompt-based safety.
- No silent fallback to another model and no auto-approval of a confirm by any transport.
- Nothing installs, downloads or connects until the person asks.
