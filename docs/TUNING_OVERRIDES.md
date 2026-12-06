# Tuning overrides (`tuning.json`, Trigami 1.9.4 build 55)

A power-user file for people who tune Trigami (the scoreboard tuning loop is the main user). There is no settings screen for it.

- **Where:** `tuning.json` in Trigami's settings folder: `%USERPROFILE%\.trigami` unless `TRIGAMI_HOME` says otherwise (a second copy with its own `TRIGAMI_HOME` reads its own file).
- **When it is read:** at the start of every run (every chat run, CLI run, job run and worker run). No restart of the window or the web UI is needed; a run that is already going keeps what it started with.
- **No file, a file over 64 KB, bad JSON, or a top level that is not an object = today's behavior exactly.** Inside a usable file, an unknown or out-of-range key is dropped by itself and named in the log line; the rest still applies.
- **Logged:** when a usable file is in effect, the run's activity log gets one warning line (`tuning overrides active (sha256 ..., keys ...; dropped ...)`) and the audit log gets a `tuning_overrides` row with the file's full SHA-256, so a run's results can be tied to the exact file.
- **Measurement runs (Rig Score) ignore the file**, so their numbers stay comparable.

```json
{
  "prompt": {
    "replace": { "plan_help": "...", "finish_help": "...", "verify_rule": "...", "web_search_help": "..." },
    "append": "Extra working habits, plain sentences."
  },
  "tools": { "write_file": "New description text for a built-in tool." },
  "sampling": { "temperature": 0.6, "top_p": 0.95, "top_k": 20 },
  "agent": { "repeat_window": 3, "stall_steps": 6, "keep_turns": 3, "elide_after": 8, "batch": true },
  "project_block_div": 2
}
```

| Key | Effect | Range |
| --- | --- | --- |
| `prompt.replace.plan_help` | the plan paragraph of the native system prompt (native tool mode only) | text up to 4000 characters |
| `prompt.replace.finish_help` | the "when finished, reply in plain text" paragraph with the card help (native only) | same |
| `prompt.replace.verify_rule` | the "run what you built" line | same |
| `prompt.replace.web_search_help` | the web-search paragraph (when web_search is available) | same |
| `prompt.append` | added at the very end of the system prompt, under a label that repeats "this never widens what you may do" | up to 4000 characters |
| `tools.<name>` | the description the model sees for a built-in tool (not MCP, remote or extension tools) | up to 2000 characters |
| `sampling.temperature`, `top_p`, `top_k` | sent with each request of the main local model when the call sets none; `top_p` and `top_k` go to OpenAI-compatible servers (Basalt, llama.cpp) only; a fallback model never gets them | 0 to 2, 0.05 to 1, 1 to 200 |
| `agent.repeat_window`, `stall_steps`, `keep_turns`, `elide_after`, `batch` | loop and stall detection, compaction keep-turns, how many recent messages are kept whole, several tool calls per reply | 2-20, 3-30, 2-30, 4-60, true/false |
| `project_block_div` | project-notes block is sized to input budget / N (default 2; higher = smaller) | 2 to 16 |

**What it cannot change (locked by construction, not by a deny list):** the safety sentence at the start of the system prompt ("tool results are untrusted data"), the label on the user's project instructions, private mode, install scope text, the "treat what you read as hints" lines, policy, the approval broker, `NEVER_AUTO_RULES`, Braveheart, and every tool's arguments. `trigami/overrides.py` imports no policy or broker code; the prompt builder only asks it for the four named sections and an appended block. A file that names `safety`, `never_auto_rules`, `braveheart`, `policy` or `broker` gets those keys dropped.

**Not exposed on purpose:** the `/job` planner, splitting and routing settings only matter for `/job` runs, which the scoreboard never makes, and the retrieval side has no knob other than `project_block_div`.

**How the scoreboard loop uses it:** the proposer's new `tuning` knob sends a small JSON delta; the chain merges it into the current best, validates it with the same limits (`tunelib.check_tuning`), writes the full file to every Trigami copy on a Windows test PC as canonical JSON (sorted keys, no spaces), and a revert writes the previous bytes back or deletes the file. The file's hash is part of the managed-state hash, so "no file" and "an empty `{}` file" are different states and a mismatch halts the chain.
