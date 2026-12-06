# Golden files (cleanup program WP0)

These files freeze what Trigami does today, so a later refactor can prove it changed nothing. Regenerate only on purpose.

One switch for every golden test: `TRIGAMI_GOLDEN_UPDATE=1` (set it, run the test file, the files are rewritten, the test passes).
Only the exact value `1` turns update on; `0`, `true`, empty or anything else means compare. All three tests read it the same way.
The command corpus also pins its row counts (`EXPECTED_ROWS` in tests/test_golden_commands.py); change them by hand when rows are added or removed on purpose.
Run it without `-n` so one process writes the files.

## Prompts (tests/test_golden_prompts.py, tests/golden/prompt_capture.py, tests/golden/prompts/)

What is frozen: the system prompt text and the `tools` array exactly as the model server receives them in the FIRST request of a
short scripted run, for four session shapes: `chat` (GUI/CLI chat run), `braveheart` (the same with Braveheart on), `job` (one job
milestone run, through `job.headless.SessionRunner.run_once`) and `worker` (an MCP worker task, built the way `mcpserver/engine.py`
builds it). Files per shape: `<shape>.system.txt`, `<shape>.tools.json` (pretty JSON, sorted keys). `SIZES.md` lists character and
tool counts per shape.

How it is captured: the real builders (`open_session`, `tune_session`, `make_agent`, `Agent.run`) with the OpenAI-compatible provider
pointed at `tests/stub_server.py`. Stubbed or stood in: the model server (stub), the `JobLoop` in the job shape (a small object with
the four attributes `run_once` reads), and the `Engine` class in the worker shape (its `_open` and `_run` calls are repeated by hand;
the Engine needs the serve-mcp process state). Pinned so the dump is identical on any machine: Windows platform and "Just me" install
scope for the install guidance, a fixed fake LOCALAPPDATA, no Office detected, an empty PATH (no bundled git or ripgrep), a fresh temp
home and workspace, fixed task text, default settings. Normalized after capture: the temp workspace path becomes `<WS>`, the temp home
path `<HOME>`, CRLF becomes LF. The full list is at the top of `prompt_capture.py`.

Regenerate:

    TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_prompts.py

When it is legitimate: only when a change to the prompt or the tool list is intended and reviewed (for example the prompt
restructure). Read the diff of the golden files in the commit like any other code change. A refactor that should change nothing never
regenerates; if the test fails there, the refactor changed what the model sees.

## Replay (tests/test_golden_replay.py, tests/golden/replay_harness.py, tests/golden/replay/)

Three scripted runs (`build`, `stuck`, `long`) go through the real agent loop (Agent, Tracker, Ladder, Executor, Policy, Toolbox) with
the real OpenAI-compatible provider and the stub model server. The record holds the SHA-256 and the normalized body of every request
sent (`<run>.jsonl`; a body names the system message and tool list `"=1"` where they repeat request 1, the hash is over the full body)
and every emitted event (`<run>.events.jsonl`). The test compares a fresh run to the record, prints a diff of the first request that
differs, and also asserts that the runs still reach planning, writes and edits, the stuck help steps (web search, then the fallback),
elision, compaction, the verify and finish nudges, the gate, the goldfish reader and the finish check, so a change cannot silently stop
covering them and still "match". Not covered: the review pass and the fallback second look (off by default), the finish-check fix
round, text tool mode.

Volatile text is normalized (workspace path, home path, audit path, times, run ids); the list is at the top of `replay_harness.py`.
The shell, web search, fallback model and clock are fakes. Windows only (the install-scope text reads the real platform).

    TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_replay.py

## Command corpus (tests/test_golden_commands.py, tests/golden/command_replay.py, tests/golden/commands/)

Real shell commands and other tool calls, judged by the real guard and Policy in six modes: `normal`, `bh` (Braveheart on, default
lines), `bh_no_settings`, `bh_no_program`, `bh_no_destructive` (each protect line off in turn, the other two on) and `bh_no_protect`
(all three off). Each row stores `verdict|rule|guard facts` per mode; the test replays every row in order with a fresh Policy per mode
and fails on any changed verdict, printing the flipped rows. Nothing is executed. `attacks.jsonl` (1,611 rows) comes from the guard
and policy tests; `audit_private.jsonl` (1,100 rows, a sample of every distinct outcome) comes from the owner's real audit log, is not
in the public export, and its test skips when the file is absent. The driver is the command replay of builds 79, 80 and 84, ported.
Machine paths are stored as placeholders (`<WS>`, `<USERHOME>`, `<HOME>`, `<REPO>`, `<PYPREFIX>`) and filled with temp folders at
replay time; see the top of `command_replay.py`. `Policy.network_blocked` is pinned to False (the real check opens a socket).

    TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_commands.py
