# Worker mode: let Claude Code, Claude Desktop or Codex use Trigami

Worker mode lets another AI program hand a job to Trigami. The other program decides what to do. Trigami does the work on your own model, under your own safety settings, and sends back a short report. The other program spends less of its usage, and your files stay on your computer. It is off until you turn it on, and nothing runs unless the other program starts it. Trigami opens no network port for this.

## What the other program can and cannot do

- It can start a task in one of your Trigami projects, pick a model from your list, and ask for a number of steps (never more than your cap, below).
- It cannot change any safety setting. The task runs under the same saved settings as a task you start in the Trigami window.
- It cannot name a folder. Only projects you set up in Trigami can be used.
- A step that would ask you for approval is refused, written to the audit log and reported back. Nothing is approved for you.
- It reaches whatever your settings for that project reach: extra allowed folders, web access and any network machine you set to run without asking. Keep those narrow for projects you share.
- If Braveheart is on in your settings file, worker tasks are refused.
- Models that run in the cloud, or that need a key, are not offered unless you allow them.
- Only one task runs at a time. If a task is running (here or from another program), the next call is told Trigami is busy and can try again.
- Every task is written to the audit log with the name of the program that asked.

More on safety: [Safety settings and Braveheart](safety-and-braveheart.md).

## Turn it on

1. Open **Settings > Connections > Use Trigami as a worker**.
2. Switch on **Allow other AI tools to use Trigami** and confirm.
3. Under **Tools I allow**, tick the programs you use (Claude Code, Claude Desktop, Codex). The name is a label from the setup command, not a password: any program you run as yourself could use it.

You can do the same in a terminal with `trigami worker enable`, `trigami worker allow claude-code`, `trigami worker status` and `trigami worker setup`. Turning it on asks you to type yes, so a program cannot do it for you.

Other switches on the same panel:

- **When a step needs your approval**: "Refuse that step and keep going" or "Refuse it and stop the task".
- **Allow models that run in the cloud (they may cost money)**: off by default.
- **Allow the web browser (the browse tool)**: off by default. When on, a task browses at the level you chose under Settings > Safety > Web > Web browsing (Look only or Full; Off becomes Look only), always in Trigami's own clean profile. A password field and anything that may spend money are refused for a task, not asked. See [Web browsing](web-browsing.md).
- **Let those tasks browse in my own browser (the Trigami extension)**: off by default, needs the web browser switch above it. Read its warning before you turn it on: the program that started the task receives everything the task reads.
- **Say "busy" while this window is open**: off by default. Turn it on if you edit the same project in the Trigami window.

## Your caps

Two limits keep a worker task from running away. They are set in `worker.json` in the Trigami settings folder (`%USERPROFILE%\.trigami`), which the assistant cannot read or change. The Settings screen has no control for them.

| Setting in `worker.json` | Default | Allowed | What it limits |
| --- | --- | --- | --- |
| `max_steps_cap` | 150 | 1 to 500 | The most steps the other program can ask for in one task, and the most steps one job run can use. |
| `max_minutes` | 30 | 1 to 240 | How long one task, or one run of a job, may take. |

## Connect Claude Code

1. Open a terminal and paste the line below. **Settings > Connections > Use Trigami as a worker > Setup steps for each tool** shows the exact line for your computer. Use the full path of your Trigami program.
   `claude mcp add --transport stdio --scope user trigami -- C:\path\to\trigami.exe serve-mcp --caller claude-code`
2. Start Claude Code and type `/mcp`. It should show **trigami** as connected.
3. Ask it to use the worker, for example: "Use the trigami worker to write tests for parser.py."

Claude Code stops waiting on a tool after its own timeout. For long tasks set the environment variable `MCP_TOOL_TIMEOUT` (in milliseconds) to more than the longest wait you will ask for, for example `MCP_TOOL_TIMEOUT=1200000` for 20 minutes.

## Connect Claude Desktop

1. In Claude Desktop open **Settings**, then **Developer**, then **Edit Config**.
2. Add this entry (in JSON each backslash in a Windows path is written twice). If the file already has `mcpServers`, add only the `trigami` entry inside it.

```json
{
  "mcpServers": {
    "trigami": {
      "command": "C:\\path\\to\\trigami.exe",
      "args": ["serve-mcp", "--caller", "claude-desktop"]
    }
  }
}
```

3. Save, quit Claude Desktop completely, and start it again.

## Connect Codex

1. Run `codex mcp add trigami -- C:\path\to\trigami.exe serve-mcp --caller codex`, or add this block to `~/.codex/config.toml`. Codex stops a tool after 60 seconds unless you raise `tool_timeout_sec`, so keep that line.

```toml
[mcp_servers.trigami]
command = 'C:\path\to\trigami.exe'
args = ["serve-mcp", "--caller", "codex"]
startup_timeout_sec = 30
tool_timeout_sec = 900
```

2. Start Codex and type `/mcp` to check that **trigami** is listed.

## The tools the other program sees

| Tool | What it does |
| --- | --- |
| `run_task` | Runs a task and waits for the answer (45 seconds by default; `wait_seconds` asks for longer, up to your time limit). If it is not done by then it returns a task id. |
| `start_task`, `task_status`, `cancel_task` | The same task in two steps: start it, check it, stop it. |
| `start_job`, `job_status` | A long goal. Trigami's planner cuts it into milestones, the local model builds them one by one, each is checked and saved as a git commit. `cancel_task` stops it. |
| `list_projects`, `list_models` | What the other program may choose from. |

The planner is your local model unless the other program passes `planner` as `signin` or `api`. Those two work only if you allowed cloud models; otherwise your local model plans.

A reply is a short digest: the outcome, the number of steps, the names of changed files, a test result if tests ran, how many steps were refused, and the start of the final answer. The program can ask for the whole record with `detail: true`. The answer comes from a small local model, so the other program is told to check it.

## How many steps a task or job may use

- **A single task** (`run_task` or `start_task`) uses the steps the other program asks for, or your **Most steps per run** setting (Settings > Advanced > Runs, 150 by default) when it does not say. Either way it never goes above `max_steps_cap`. A single task never grows.
- **A job run** starts at 40 steps (or `max_steps_cap` if that is lower). When the run shows real progress, it may earn a raise, up to 150 steps, and never above `max_steps_cap`. Progress means a check that passes (a test run, for example) or a file that really changes. A plan step ticked off with nothing behind it earns nothing, and a run that repeats the same failing command is not raised.
- **A whole job** starts with 800 steps and 480 minutes. Each milestone that passes its check adds 200 steps and 60 minutes, up to 3,000 steps and 24 hours. A failed try adds nothing.
- **The time limit still applies.** `max_minutes` is a timer on each task and on each run of a job. A single task never gets more time. A job run that earned more steps also gets matching time: your per-run minutes times the raise, never past the job's remaining minutes. A run with no raise keeps your minutes exactly as before.
- **The "A job got more room" notice** is also sent for jobs started this way, on the channels you set up (ntfy, email, web push), and follows that notice's switch. See [Notifications](notifications.md).
- **The paid fallback model keeps its own limits.** A raise never lifts them. See [The fallback model](fallback-model.md).
- A raise lasts for that run or job only. Nothing in your settings changes.

**Let big jobs grow** (Settings > Advanced > Runs) decides how this works:

| Choice | Job runs | Whole jobs |
| --- | --- | --- |
| **Off** | Never raised. | Never raised. |
| **On** (default), paid or hosted model | Up to 150 steps. | Up to 3,000 steps and 24 hours. |
| **On** (default), your own model | No step ceiling while it earns room. | No ceiling, up to the job file's own limit of 20,000 steps and 7 days. |

If a job already has a larger cap of its own, Trigami keeps it. A job started over MCP sends no notice when it grows; read `job_status` (below) for the limits and the reason.

## Checking a job

`job_status` shows the state (planning, running, done, failed or stopped), the milestone table, what the job has spent against its limits, and the digest of the last milestone that passed. The limits it reports are the ones in force now, after any growth. When a job has grown, the reply also has `growth_note`: one plain sentence saying what was raised and why. The `notes` list holds the planner's own notes, not the growth sentence.

## If something is wrong

- **"Trigami's worker is turned off"**: switch it on above.
- **"has not allowed the caller"**: tick that program under **Tools I allow**, or the setup command has a different `--caller` name.
- **"busy"**: a task is running here or from another program. Try again when it finishes.
- **A step "needed approval"**: run the task in the Trigami window, or change your own safety settings if you decide the step is fine. The other program cannot do that for you.
- **A job stopped with a "failed" reason**: if the planner could not produce a milestone list after two tries, the job stops before any work. Ask again with a clearer goal.
- More fixes: [Troubleshooting](troubleshooting.md).
