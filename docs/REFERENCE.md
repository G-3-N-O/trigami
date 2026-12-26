# Trigami technical reference

This is the long technical reference that used to be the README. The in-app Help (F1) and [docs/guide](guide/README.md) are the current user documentation; where this page and the Help differ, the Help is right. Start at the [README](../README.md).

Trigami is a desktop assistant for working on code and files with an AI model of your choice, most often one that runs on your own computer. You describe a task, it makes a plan, works inside one project folder you choose, and asks before it does anything risky. Every action goes through one permission gate and is written to an audit log you can read.

**Who it is for:** a technical home user or developer on Windows (macOS and Linux work from source) who wants a local or low-cost coding assistant and wants to stay in control of what it touches. You bring a model; Trigami does not contain one.

## Install

Download `Trigami-Setup-<version>.exe` (per user, no administrator prompt) or the portable `trigami.exe`, then open **Trigami** from the Start menu. No Python is needed. How to build, sign, install and uninstall it, and what Windows SmartScreen shows for an unsigned file: docs/PACKAGING.md.

## Your first task, in about ten minutes

1. Open Trigami. The welcome window is a three-step checklist: **connect a model**, **choose a project folder**, **keep the safe setting**.
2. Press **Find a model for this PC**. Trigami reads your hardware, suggests an engine (the program that runs a model) and models that fit, and shows exactly what to download. It downloads nothing itself.
3. Install the engine and model, press **Register this model**, then **Check that it answers**.
4. Press **Fill in a first task**, then **Send**.

The exact clicks for Ollama, LM Studio, the llama.cpp server, Basalt and a cloud key, and how to run a first long project, are in **[docs/GETTING_STARTED.md](GETTING_STARTED.md)**. The same guide is in the app under Help (F1), and Ctrl+K searches every screen, setting and help page.

## What is inside

- Python 3.12, a few small libraries (`httpx`, `cryptography`, `pypdfium2`, and `XlsxWriter`, `python-docx` and `python-pptx` for Office files), no agent framework.
- OpenAI-compatible endpoints (Ollama, LM Studio, llama.cpp, OpenAI, other local servers) and Anthropic.
- Built-in tools: shell, read and write files, fetch a web page, web search, a real browser for pages that need one, a plan checklist, and tools for pictures, saved notes and skills, and asking the fallback model for help. A run that stops with open plan steps picks itself up again by itself.
- Long projects as **jobs**: milestones, an acceptance check for each, a git commit per good milestone, and optional pauses for your review. A job's limits can grow while its milestones pass their checks (see "Step and time limits that grow").
- A local-first design: the job planner is your own model by default, Claude API use has a monthly dollar cap, and a bigger model is only used as a backup when you allow it.
- A worker mode, so Claude Code, Claude Desktop or Codex can hand a small job to your local model ([guide](guide/worker-mode.md)).
- Per-model tool mode: `native` tool calling, or `text` mode (the model emits a fenced JSON block, Trigami parses it and retries on bad output).
- A run is kept on track: goal and plan re-anchored every step, loop and stall detection, a step budget, and automatic context compaction (see "Keeping a run on track").
- Design record and roadmap: [DESIGN.md](../DESIGN.md).

## Office files and OneDrive / SharePoint folders

Three built-in tools make real Office 365 files from a small JSON spec, so the model never writes its own spreadsheet or document code:
`make_spreadsheet` (.xlsx: sheets, header row, rows, column formats, formulas, a totals row, freeze panes, a filter, fitted widths and
bar, column, line, pie and scatter charts), `make_document` (.docx: title, headings, paragraphs with **bold** and *italic*, bullet and
numbered lists, tables, page breaks, a picture) and `make_slides` (.pptx, 16:9: title, bullet, table, native chart and picture slides).
Numbers written as text ("4,200", "$1,234.50") become numbers; dates become real dates; Excel recalculates every formula when it opens
the file; formulas may only use the safe worksheet functions the Microsoft 365 tools already use. A bad spec comes back as a plain error
the model can fix in one more call. Files say "Trigami" as creator and "G3NO SYSTEMS, LLC" as company. The design is in
designs/OFFICE_AND_365_1.22.0.md.

A file goes to a path inside the project (judged exactly like `write_file`) or to a **saved place**: a OneDrive or SharePoint folder that
the OneDrive app already syncs on this computer (found read-only from the OneDrive environment variables and the sync roots under
`HKCU\Software\SyncEngines\Providers\OneDrive` on Windows, `~/Library/CloudStorage/OneDrive-*` on a Mac). The model gets the short list
("OneDrive - Company", "SharePoint: Finance - Documents"); the list is empty when OneDrive is not synced. A place never replaces an
existing file ("Budget (2).xlsx" instead), and the first save into a SharePoint (shared) library in a session asks, saying that everyone
with access will see it; your own OneDrive does not ask. A OneDrive picture that is online-only is downloaded first (up to 30 seconds).

## Safety warnings (read these before you switch anything off)

- **This tool runs commands and writes files on your machine at a model's request.** Treat it like giving a stranger a terminal.
- **The permission gate is the only safety layer.** It lives in code (`trigami/policy.py`), not in the prompt. Local models may have refusals removed, and any model can be manipulated by text it reads (web pages, files, command output). Model output is treated as data.
- **Defaults:** file tools are confined to the allowed roots (by default just the workspace folder, read-write); only a short list of read-only shell commands runs without asking; fetch is GET-only with a size cap and timeout; anything unusual asks you first. If no terminal is available to ask, the answer is no.
- **Approve-everything exists only as Braveheart**, a deliberate switch (Settings > Safety, `/braveheart on`, `--braveheart`, or `braveheart = true` in `config.toml`) that shows a red badge while it is on and does not survive a restart of the app unless you wrote it in the settings file yourself. It is never a default and never in an example config. See "What braveheart risks".
- Run it in a disposable folder, a VM or a container if you are unsure. Do not point `--workspace` at a folder with data you cannot lose.
- The gate is not a sandbox. A command you approve runs with your full user rights. Read confirm prompts before answering `y`.
- Known limitations: commands you approve are not restricted further, and the shell runs as you. The shell lock (a command that touches a protected path, a read-only root, a location outside the roots, or builds a path with quotes or variables always asks, even under braveheart) is a speed bump on the command text, not a sandbox. Longer term, the shell should run as a separate low-rights operating system user, so that even an approved or obfuscated command cannot reach your files or the harness. Fetch resolves a host name once and connects to that exact address (no DNS rebinding window).
- Keys: the registry stores only the NAME of an environment variable (`api_key_env`). Never put a key in a file that is committed. The shell tool passes child processes only a short allowlist of environment variables (PATH, SYSTEMROOT, TEMP, HOME or USERPROFILE, LANG and similar); everything else, including every key and token, is left out.

## Policy: roots, profiles and per-project toggles

Policy files live in the harness config directory (`$TRIGAMI_HOME`, else `~/.trigami`), never inside a root:

- `config.toml`: global defaults
- `projects/<hash of the project path>.toml`: this project's policy; its keys override the global ones
- `audit.jsonl`: one line per policy decision (what ran, the verdict, whether it was automatic; no file contents, no secrets)

Settings are read once at startup. Nothing the model does can change them: the whole config directory, the model registry and the harness's own `.env` files are blocked for every profile, including braveheart. The harness's own code (the `trigami` package folder), `sys.prefix` and the site-packages folders can be read but never written, and no new file can be created there.

```
trigami --init-policy --workspace C:\work\proj     # write a default policy file for this project
trigami --show-policy --workspace C:\work\proj     # print its path and the effective settings
```

Example project file:

```
profile = "safe"            # or "trusted-machine" (every confirm becomes allow)
shell = "allowlist"         # allowlist | ask | allow-all
web = "public"              # public | ask | allow-all
web_methods = "deny"        # deny (GET only) | ask | allow  (POST and other methods)
local_network = "ask"       # ask | allow
mcp_default = "ask"         # ask | allow, plus an [mcp] table per server (used from M4)
escalation = false          # schema only until M5

[[roots]]
path = "C:/work/proj"
mode = "rw"
[[roots]]
path = "C:/work/reference"
mode = "ro"

[auto_allow]                # per-tool: turn that tool's confirms into allow
shell = false
write_file = false
```

Roots: each is `ro` or `rw`; the longest matching resolved path decides, and a write must land in an `rw` root. `path = "*"` means the whole machine (minus the protected files) and needs the `trusted-machine` profile. A link inside a root that points elsewhere is judged by where it really points.

Run-only overrides: `--profile`, and `--root PATH=ro|rw` (repeatable; replaces the roots from the files for that run).

## What braveheart risks

Braveheart means allow all. While it is on, the model can run any shell command with your full user rights, read and write files across the machine (including your project `.env` files, SSH keys and browser data), and make web requests to any host, with no questions except those the restriction lines keep. A web page, a file or command output the model reads can steer it into doing any of this.

Under Braveheart, eleven restriction lines (`braveheart-lines.json` in the config home) say what still asks and what stays blocked. Eight are ask lines: on means the card is shown and waits (approved after 60 seconds by default, or refused after 10 minutes, your choice), off means allowed at once. Three are protection lines, on by default on every install:

- **Protect Trigami's own settings, spending limits and activity record** (`protect_settings`). Blocks writes to every file in the config home (settings, the switches themselves, spending files, the audit log, the integrity file, the databases, logs), and shell commands that name the config home, including the two forms that used to slip past (`cd .trigami;` and a rooted wildcard path). This line is what keeps a run from changing these switches.
- **Protect Trigami's program files** (`protect_program`). Blocks writes into the package folder, the Python install and site-packages, the extension folder and the install folder.
- **Block commands that wipe a drive, and very large writes** (`protect_destructive`). Blocks mkfs, `format X:`, `dd` onto a device, recursive deletes of a drive, root, home or a parent of one, a fork bomb, and a single write over 1,000,000 bytes.

The three protections are checks on what a command or file path says, not a sandbox: a run that builds a path while it runs, or any run once "Protect Trigami's own settings" is off, can get around them. Under Braveheart a card whose line is on is approved after 60 seconds by default if nobody answers, on upgraded installs too; "Refuse after 10 minutes" brings back the old behavior. Turning Braveheart on and changing the lines works only at this computer's own screen; the phone console can turn Braveheart off but not on.

With every protection line off, a run can change its own settings, spending limits and activity record, rewrite Trigami's program files and run commands that wipe a drive. Every action a line-off lets through is written to the audit log with the line that was off, and a red PROTECTIONS OFF banner shows on every screen and at the start of every run while any protection is off.

Only a person at the computer's own screen can turn Braveheart on or change a line, the wait, Allow all or Restore the defaults. Turning it off works from anywhere. Always outside Braveheart: Windows' own administrator prompt, bot checks on websites, the Update now button, phone-only device approvals, the "Just me" install setting, the saved-logins master switch, project-state files (use the decide tool), device and share paths, and unknown tools. **The shell can still bypass path checks**: the harness cannot see inside a command, so a shell command can reach protected files by building the path at run time, and the "this command names a protected path" check is only a speed bump on the command text. Use braveheart only in a disposable VM or folder with nothing you cannot lose. Remote access refuses to start while auto-allow is on unless you set a separate explicit opt-in.

## Remote mode and phone approvals (M6)

Built. `trigami gui --host <address>` refuses to listen beyond this computer without an `auth_token` in `gui.json`, and
refuses (at launch and before every run) while auto-allow, the trusted-machine level or Braveheart is on, unless the
separate `remote_allow_auto = true` opt-in is set. Approval questions can also go to your phone through a Telegram bot you
make yourself (off by default; the token is kept in the OS secret store). The first choice for a phone is the console in its
browser: Settings > Phone shows a QR code (a one-time pairing link) over Tailscale, and the console can be added to the home
screen and can alert you while it is open. Setup, the Tailscale steps and what stays the same
are in the help page `trigami/ui/help/phone.md` (Help > Use Trigami from your phone); the design is DESIGN.md 1.7 and M6.

## Run from source (developers)

```
python -m venv .venv
.venv\Scripts\activate          # Windows;  source .venv/bin/activate elsewhere
pip install -e .
copy models.example.toml models.toml     # cp on macOS/Linux; then edit models.toml
```

Set the key for a hosted model in your environment (not in a file), for example `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`. Then:

```
python -m trigami --list-models
python -m trigami --model claude "list the files in the workspace and summarize a.txt"
```

Options:

| Flag | Meaning |
| --- | --- |
| `--model NAME` | model entry from the registry |
| `--models PATH` | registry file (default `./models.toml`, or `TRIGAMI_MODELS`) |
| `--workspace DIR` | folder the tools are confined to (default: the repo's `workspace/` folder) |
| `--max-steps N` (alias `--budget N`) | step budget: stop after N model calls (default 150) |
| `--compact-at PERCENT` | compact the history at this percent of the model's `context_window` (10 to 95; default: the registry's `compact_at`, else 80) |
| `--reasoning LEVEL` | `low`, `medium`, `high` or `default` for a model whose entry sets `reasoning` (see below; default: the model entry's setting, medium for models that declare reasoning) |
| `--max-output N` | characters of tool output kept (default 8000) |
| `--profile NAME` | `safe` or `trusted-machine` for this run |
| `--root PATH=ro\|rw` | allowed root for this run (repeatable) |
| `--braveheart` | no prompts for this run; asks you to type a phrase first |
| `--init-policy`, `--show-policy` | create or print this project's policy file |
| `--quiet` | hide the activity log (it goes to stderr; the final answer goes to stdout) |
| `--version` | print the version |

The registry (`models.toml`, git-ignored) maps a name to `base_url`, `protocol` (`openai` or `anthropic`), `tool_mode` (`native`, `text` or `auto`; default `text`), `model`, `api_key_env`, `timeout`, `max_tokens`, and optionally `context_window` (tokens) and `compact_at` (percent). Without `context_window`, compaction is off and a warning says so. The example file is never loaded as live config.

**Reasoning level.** Models that think before they answer (Qwen3 on Basalt, for example) are smarter with a big thinking budget and much slower, and a budget that fills the whole reply leaves no answer. An entry opts in with `reasoning = "budget_tokens"` (sends `reasoning_budget_tokens`, what Basalt reads) , `reasoning = "effort"` (sends the OpenAI-style `reasoning_effort`) or `reasoning = "both"` (sends the two together); the default `"none"` sends nothing, so other servers are unaffected. The Reasoning picker next to the model picker in the composer and `/reasoning low|medium|high|default` in the terminal view set the level of the model in use; each model keeps its own, and a level saved by an older version still counts for a model that has none: Low is 1,024 thinking tokens, Medium 4,096 (the default for models that opt in), High 16,384, and Model default sends no limit. With a budget, `max_tokens` is always raised to at least the budget plus 2,048 tokens for the answer. The active level shows in the tuning line. Only the `openai` protocol and models you reach directly can use it.

## The terminal view (`trigami tui`)

A fast full-screen terminal view of the same assistant, with replies that stream in as they are written. It is another front end for the same harness the app window uses: same models, folders, policy files, approvals and audit log, with nothing to set up twice.

```
pip install -e ".[tui]"            # the optional add-on (Textual); the core stays on httpx alone
trigami tui                        # or: python -m trigami tui
trigami tui --model NAME --workspace C:\work\proj
trigami tui --braveheart           # asks you to type the confirmation phrase first
```

Without the add-on, `trigami tui` prints how to install it and exits. The view needs an interactive terminal.

- **Simple by default:** the conversation, a plan bar, a status line (model, safety level, plan N/M, context percent) and approval cards. `/advanced` adds a side panel with every step and tool call.
- **Approvals:** a card names the exact call, why it is asking and which rule applies, and shows a diff for file changes. `Y` allows (it arms half a second after the card opens, so a key you were already typing cannot approve), `N` or `Esc` denies at once, `Enter` never allows, and no answer in time means deny. A red banner stays on screen for as long as braveheart or auto-allow is on.
- **Keys and commands:** `?` (empty box) or `F1` for the shortcut list, `Ctrl+K` to search commands, settings and help, `Esc` to stop a task. `/help [topic]`, `/settings`, `/model`, `/reasoning`, `/advanced`, `/sessions`, `/resume N`, `/branch N [turn]`, `/new`, `/folder`, `/usage` (work done locally, with tokens and dollars saved, as estimates) and `/rig`. Press `?` in the terminal view for the full list.
- **Saved conversations:** each finished task is saved (the question, the answer and the tool names, never file contents or tool output) under the config home, and can be resumed or branched.
- **Look:** deep navy with the Trigami gradient used sparingly; the font is your terminal's. For Windows Terminal, `docs/windows-terminal-trigami.json` has a matching color scheme and a "Trigami Terminal" profile (JetBrains Mono).

Approval card over a running task

More: `docs/screenshots/tui-*.svg` (help, shortcuts, settings, the advanced view, the braveheart banner).

## Find a model, My rig and the Rig Score (phase 1)

Models > **Find a model** (terminal view: `/setup`) reads your hardware (GPUs and VRAM, RAM, free disk and SSD or HDD, CPU, AVX2/AVX-512, OS, WSL2) with no admin rights and without starting anything, checks every entry of a bundled catalog against it (fits fully in GPU, GPU + RAM offload, streams from SSD, won't fit, with a labeled speed estimate and a context-length slider), recommends an engine with reasons, lists the models Ollama and LM Studio already downloaded (from their folders, never by starting them), and shows exactly what you would download (name, source, size, license, copyable steps). **Nothing is downloaded or installed by Find a model itself**: you fetch the model yourself (the one exception is the Basalt button on the Models screen, "Run Qwen3.8-Flash-Next on this PC with Basalt", which downloads and sets up that one model after you press it), then **Register this model** writes the models.toml entry after you confirm. Models > **My rig** (`/rig`) shows the model (head), engine (heart) and Trigami harness (body and hands) in one picture. Models > **Rig Score** (terminal view: `/rig score`) runs 21 public coding tasks in four difficulty tiers plus four long-context checks (8k to 128k tokens) in a throwaway folder (only after you confirm; local models only; the confirm shows the time for three runs and for a quick run) and gives three numbers, labeled "Score v2 (public suite)": a **Rig Score** (correct work per time; 1000 = the reference rig, no upper limit), **Brain** (0 to 100, harder tasks count more) and **Speed (your model)** (100 = the reference rig), with Reliability and the run-to-run spread shown beside them, and a "you vs your class" comparison against bundled reference entries labeled measured or estimate. **The reference rig (one RTX 4090 24 GB, Qwen3.6-27B Q4_K_M) has not been measured: the shipped calibration is a provisional reference, estimated**, kept in one data file so a measured one replaces it. Results are saved on this computer only; old Score v1 results stay readable but are never compared with v2. The code is in `trigami/setup/` and `trigami/rigscore/`; the routes are in `docs/GUI_API.md`. Real downloads with checksum checks, the signed catalog update, the measured reference rig, the fixed reference-model Speed, the hidden signed suite and the leaderboard are phase 2 (ARCHITECTURE 1.13, 1.16).

## Local previews in the dashboard

Turn on **Settings > General > Appearance and startup > Look and feel > Local answer previews**. The dashboard saves this choice for all connected devices. It starts off. After upgrading from 2.1.2, enable it once for the dashboard. Refresh open tabs. A browser-only preference cannot enable previews for other users. See the [preview guide](guide/local-answer-previews.md). With previews on, the dashboard delays preloading while a new draft could be a lookup. Other requests can still wake the model as you type. The first reply after Send may take longer. An already loaded model stays loaded.

In an empty chat, type an expression such as 0.1 + 0.2, Convert 1 ft to mm, or Which model is selected? The preview appears above the draft. Copy takes just the result. Send still submits the original request to the selected model. In an existing conversation, use Ctrl+K for the same lookup. Choose the result to copy it.

The browser checks one operation at a time and shows only exact decimals up to 12 decimal places. For division or subtraction with symbols, start with Calculate to distinguish arithmetic from dates and identifiers. The model name follows the picker for the next message. It does not indicate which models are currently loaded. No preview creates a chat turn or changes the model.

## Keeping a run on track

All of this lives in `trigami/track.py` and is called by the agent loop through a few hooks (`before_model_call`, `after_tool_call`, `on_compaction`). Hooks can stop a run or add a nudge; they never touch policy.

- **Goal and plan re-anchor.** Before each model call (from the second one) Trigami appends one extra user message at the very end of the request: the original task, the current plan with N/M progress, and the steps left. It is built at send time and never stored in the history, and the system message never changes, so a local server's prompt-prefix cache stays valid. The goal is the original task text, kept outside the history; the model cannot edit it.
- **The `plan` tool.** The model records a checklist with `plan` (`action: set` with one step per line, `action: done` with a step number). It goes through the same executor, policy check and audit log as every other tool, and it cannot change the goal, the budget or any setting.
- **Loop and stall detection.** The same call (tool name plus canonical arguments) 3 times in a row, an A-B-A-B alternation, the same denied or declined call twice, a repeated identical plan update, or no finished plan step for 6 steps each get one nudge in the next anchor. If it continues, the run stops cleanly with status `loop` (or `stall`).
- **Step budget.** `--max-steps` / `--budget` is the number of model calls (default 150). In the last two calls the anchor says to wrap up. When the budget is spent the run stops with status `budget`, with the plan progress (N/M) in the final text and no extra model call. A chat run near its limit, with plan steps still open, can earn a higher limit from evidence (see "Step and time limits that grow").
- **Compaction.** With `context_window` set in the registry, Trigami measures the context from the usage the endpoint reports (OpenAI `prompt_tokens`, Anthropic `input_tokens`), or characters divided by 4 when there is none. At or above the threshold (`--compact-at`, default 80 percent) it cuts old turns, never splitting a tool call from its result, and keeps the system message, the goal and the last 3 turns. The cut part is summarized by the model into a user message labeled as an untrusted summary (never the system role; the goal always comes from the stored copy). If the summary call fails, a clipped digest is used instead. The measure is the size of the previous request, so leave headroom (80 or lower).

Exit status is 0 only for `done`; the other statuses are `budget`, `loop`, `stall`, `parse_failed` and `provider_error`.

## Step and time limits that grow

Code: `trigami/growth.py`. A fixed limit suits a small task and starves a big one, so a run or job can earn a higher limit while it shows real progress. A raise lasts for that run or job only and nothing is written to settings. One setting, **Let big jobs grow** (Settings > Advanced > Runs; `grow_jobs` at the top level of `gui.json`), decides how far: **On** (the default; the old "Up to the ceiling" and "No ceiling" both mean On, and an explicit Off is kept) raises limits as below. On your own models (local or on your network, not paid or metered) there is no step ceiling for a chat run, a job run or a job; the job file format itself holds at most 20,000 steps and 7 days. Paid and hosted models keep the ceilings in the table. **Off** never raises a limit.

**What earns a raise.** Evidence, not the model's claim. Since the last raise, the run must show at least one hard signal: a check that passes and is new evidence (a test run or smoke check that passes after failing, or after project files changed, or with more passing tests), or a real change on disk (a project file whose content became something it never was before in the run). A plan step ticked off earns nothing on its own; a run that ran no check at all needs a file change and a ticked plan step. A run that repeats itself (the same command failing with the same output three times, or a file rewritten back to an earlier content) is refused until a check passes. Folders and files that change by themselves when a check runs (caches, coverage output, logs) never count.

| What | Starts at | Raise | Ceiling (paid or hosted model) | Ceiling (your own model) |
| --- | --- | --- | --- | --- |
| A chat run (needs plan steps still open) | Most steps per run (150) | Half the starting limit each time, at least 10 and at most 50 | 1,000 model calls | none |
| A job run | 40 steps | Same rule | 150 steps (never more than the job has left) | none (never more than the job has left) |
| A whole job | 800 steps, 480 minutes | Each milestone that passes its check adds 200 steps and 60 minutes; a failed try adds nothing | 3,000 steps, 24 hours | none (the job file holds at most 20,000 steps, 7 days) |

The job planner sizes milestones at about 60 tool steps each. For a job started in the app, the first time it grows you get one notice and the job card shows the new limits with one plain sentence saying why. A job started over MCP sends no notice; `job_status` carries the sentence.

**Stuck in an edit-and-test loop.** Any new edit used to count as progress, so a run that kept editing around one failing check never looked stuck. Now the same script or command failing 6 times in a row on the same plan step, with changes in between and no pass since, marks the run stuck (a debug script that only prints is not counted against the failing one). The run says so in one line and tries the help steps one per further failure: Wisdom lessons, a web search, the fallback model (if set up and allowed, else skipped with a note), a different or smaller approach, asking the user; when all are spent it stops with a report. Steps show under "Got stuck and tried". After an automatic resume the run starts with the next help step. The "nothing moved" minutes rule measures from the last real progress inside such a loop. No new settings.

**Speed figure.** "Last reply N tok/s" and the recorded decode time count from the first token of any kind (thinking included) to the last; a reply too short to measure shows no new number and impossible figures are never shown.

**File tools.** `edit_file` returns the changed lines with line numbers (a few lines around the change, at most about 30); `read_file` takes `start_line` and `end_line` and shows line numbers; `write_file` over an existing file reports lines added and removed. Step lists show "Edited game.py +10 -15".

**Worker mode (another program using Trigami over MCP).** A single task (`run_task`, `start_task`) uses the steps the caller asks for, never more than the owner's `max_steps_cap` (default 150, set in `worker.json`), and never grows. A job run starts at 40 steps (or `max_steps_cap` if lower) and may earn raises up to 150, never above `max_steps_cap`. Job totals grow with passed milestones as above. The owner's `max_minutes` timer (default 30) still applies to each task and to each run of a job. `job_status` reports the limits in force now (`caps.max_total_steps` and `caps.max_minutes`, after any growth) and, when a job has grown, a `growth_note` sentence. See [Worker mode](guide/worker-mode.md).

**Not affected.** The paid fallback model keeps its own limits (two short questions and one step per run, and the daily hand-off limit); a raise never lifts them.

## Using a model on another computer

A strong computer can share its local model with your other computers (`pip install -e ".[share]"`). On the strong one: Models > Share with my other computers, or `trigami share --model NAME --bind ADDRESS`. On the others: Models > Use a model on another computer, or `trigami pair ADDRESS`. The two are paired with a one-time 6-digit code; the shared computer only answers questions and never runs the AI's tools. See the in-app help page and ARCHITECTURE section 1.24. A step-by-step setup for a strong PC plus a second computer (browser access, read-only folder access) is in docs/TWO_COMPUTERS.md.

## Tool servers (MCP)

Connect Model Context Protocol servers in Settings > Connections (or the Connections tab of `/settings` in the terminal view). Nothing is connected by default. Each server is a program that runs as you, so you approve its exact command first (and again if it changes), every use of its tools asks first unless you mark a tool "always allow", its tools are named `server__tool`, and what it returns is treated as untrusted data. Two kinds of server work: a program on this computer that Trigami starts (stdio), and a remote server reached by an `https://` address (Streamable HTTP; the older SSE connection and browser sign-in (OAuth) are not supported). Both need no extra package. See the [guide](guide/mcp-tool-servers.md), the in-app help page and ARCHITECTURE section 1.25.

## Extensions

Extensions add tools or color themes (Settings > Extensions, or `/extensions` in the terminal view). **An extension is code running with your user rights; install only ones you trust.** Each is installed off, turned on per project after you see what it asks for, and switches itself off if its files change. Its tools still ask you first and go through the same safety rules, and Braveheart does not let an extension change your policy or the spending limit. Extension code runs in a separate process (Windows and Linux add OS confinement), and official extensions are signed. Nothing is downloaded or updated automatically. See the Extensions help page, `docs/EXTENSIONS.md` and the template in `extensions/template`. Plans and licensing: `docs/LICENSING.md`.

## Memory, Wisdom and skills

The model forgets everything when a chat ends, so Trigami keeps three kinds of saved advice on this computer, each apart from the others. **Memory** holds short notes (for every project or one project), an index of past chats the assistant can look back at, and a few reference pictures; add a note with `/remember` or in Settings > Wisdom and memory. **Wisdom** is a bank of short lessons ("this went wrong, this works") shown to the model only when they match. **Skills** are saved how-tos with steps. All of it is sent to the model as data and never as instructions: it cannot change a safety rule or skip an approval, anything that looks like a password, key or token is refused, and learning is off in Private mode. Lessons and skills the assistant writes wait for your OK unless you let Trigami approve safe ones itself. See [Skills and Wisdom](guide/skills-and-wisdom.md), the in-app Help pages Memory, Wisdom and Skills, and ARCHITECTURE section 1.29.

## Microsoft 365: files, mail, calendar and Teams

Settings > Connections > Microsoft 365. Off until you type your own app registration's client ID and tenant and sign in with a device code (Trigami ships no client ID; the steps are in `docs/designs/M365_GRAPH_DESIGN_1.22.0.md`). The sign-in is kept only in the OS secret store, and **Disconnect** deletes it. Delegated permissions only, so Trigami reaches only what you can.

| Area (Off, Read, Full) | Tools | Permissions asked |
|---|---|---|
| Files (always) | `graph_whoami`, `graph_files_list`, `graph_files_search`, `graph_file_info`, `graph_file_download`, `graph_excel_read`; with a write folder `graph_file_upload` (over 4 MB in pieces), `graph_excel_write`, `graph_share_link` | `Files.Read.All` or `Files.ReadWrite.All` (+ `Sites.*` for SharePoint) |
| Mail | Read: `mail_folders`, `mail_search`, `mail_read`. Full: `mail_draft`, `mail_send` | `Mail.Read`; Full: `Mail.ReadWrite`, `Mail.Send` |
| Calendar | Read: `calendar_list`, `calendar_free`. Full: `calendar_create`, `calendar_update`, `calendar_cancel` | `Calendars.Read`; Full: `Calendars.ReadWrite` |
| Teams | Read: `teams_list`, `teams_read`. Full: `teams_post` | `Chat.Read`, `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Read.All` (administrator consent); Full adds `ChatMessage.Send`, `ChannelMessage.Send` |

Rules you can rely on: `mail_send`, `calendar_update`, `calendar_cancel`, `calendar_create` with attendees, `teams_post` and `graph_share_link` always show a card with the full text, recipients and attachments (rule `m365.outward`, locked: no profile, auto-allow list or remembered answer waives it; `mail_draft` with attachments asks too); while Braveheart is on they are refused (rules `m365.braveheart`, `m365.worker`), and a call is also refused when it would go to people the card cannot show in full or the original message cannot be read (`m365.too_many`, `m365.lookup`) or an attachment is outside the workspace (`m365.attachment`). Braveheart cannot answer an `m365.outward` card even if switched on while it waits (one line in `ui/broker.py`). Everything read from mail, calendar and Teams is returned between `[UNTRUSTED MICROSOFT 365 ...]` labels as plain text. Bodies are sent as plain text; attachments come from the workspace (3 MB in all); a throttled POST is never repeated. There are no inbox-rule, forwarding, auto-reply, mailbox-setting or delete-mail tools. Live test list: `docs/designs/M365_LIVE_TEST_1.22.0.md`.

## Network machines

Open **Machines → Network machines** or use **/machines** in the terminal. Add each computer by name or IP address. Choose **Test**, compare the SSH fingerprint with the one on that computer, accept the matching fingerprint and turn the machine on.

While a machine is on, the assistant can run commands there, read, search and write files, and change part of a file (`remote_edit_file`, build 125) without sending the whole file again. A partial change follows the same rules as a full write, and its approval card shows the old and the new text. Steps and cards name the machine ("Ran a command on sandbox").

The assistant can also look at a picture there, for example a frame a camera program saved: `remote_read_file` on a jpg, png, webp, bmp or gif file of up to 10 MB shows it the picture (build 125). This needs a model that can see pictures, or a vision model set up for one that cannot. Pictures are not shown in Private mode or to a model in the cloud.

While a machine is on, the assistant is told the name of the computer it runs on, and results of local commands and file reads end with that name, which helps it keep two copies of the same files apart. This is left out in Private mode and for models in the cloud. When a task ends early, its notes go along with your next message in that chat, but only to a model on your own hardware, in Private mode too. A model in the cloud never gets them.

### A project on another machine

If the real files of a project are on another computer, open the project on the **Projects** screen. Under **Works on**, choose the machine and type the full folder path there. The machine must be on, and its settings must allow reading that folder.

- Every task in that project then works on that machine. The commands and file tools for this computer are off for the project, so the copy here is not read, changed or sent by mistake. Pictures you attach to the chat still work. Tools from extensions and tool servers are not covered by this: they can still work on this computer.
- A folder inside the project folder counts as part of the project. If you change **Works on** while a task runs, the task does not continue by itself.
- A change made there counts as tested only when the tests passed on that machine after it.
- If the machine is off or was removed, the task does not start and tells you what to do. It never falls back to this computer.
- Trigami does not run the tests again by itself at the end, does not look through the changed files itself, and has no undo for files on the other machine. The card at the end says which checks did not run.
- Multi-step jobs (`/job`) work only in projects on this computer.
- In Private mode, and with a model in the cloud, the assistant is not told the folder. Name it in your message.
- The setting gives the assistant no extra rights. The machine's own access level, folders and questions still decide.

Choose **Selected folders** to use a list of folders. An empty list turns file tools off. Choose **Whole computer** to use absolute paths across the drives or filesystem available to the SSH account. This may include personal files. Trigami keeps the selected folder list for switching back. It still blocks credential stores and Windows network share paths.

| Access | What Trigami can do |
| --- | --- |
| Read only | List, read and search files. Whole computer blocks shell commands and jobs too. Selected folders keeps the existing command approval rules. |
| Read and write | Use file tools and run commands with the SSH account’s rights. Folder limits only apply to file tools. |
| Administrator | Require an administrator login for read and write access. Easy setup supplies a command to run on the other computer. Manual setup requires an existing administrator account. |

Testing and turning on Administrator access checks the Windows session token or membership in the admin, sudo or wheel group on Mac or Linux. A group member may still need a password for sudo. Changing a Trigami setting does not remove administrator rights from an operating system account. For a lower privilege login, choose a separate account on the other computer.

If an administrator check fails on an active machine, Trigami switches that connection off. Test it again and turn it back on after correcting the login. Phone approval shows the access level and file scope. If you edit the machine while approval is pending, request approval again.

Grant wider access from the computer running Trigami. Check the machine card and turn it back on after changing scope. Approval and restart settings stay separate. This uses SSH and does not share the interactive desktop.

## Tests

```
python -m unittest discover -v
```

Run it from the repository root (the tests import each other as the `tests` package). Tests use a tiny fake model server on a random localhost port. They never contact a real model endpoint.

The terminal-view tests run headless with Textual's test driver (`pip install -e ".[tui]"` first; they are skipped without it). `python -m tests.tui_screenshots [OUT_DIR] [--png]` redraws the screenshots in `docs/screenshots/` the same way, with no window.

## License

MIT. See [LICENSE](../LICENSE).

Copyright (c) 2026 G3NO SYSTEMS, LLC.
