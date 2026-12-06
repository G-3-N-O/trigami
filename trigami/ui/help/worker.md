# Use Trigami as a worker for Claude or Codex

Claude Code, Claude Desktop and Codex can hand a small, bounded job to Trigami, such as "write tests for parser.py" or "summarize these logs". Trigami does the work on your own local model and sends back the answer, so the other tool spends less of its usage. It is the "worker bee" arrangement: the other tool decides what to do, and Trigami does the legwork.

**It is off until you turn it on, and it only runs when the other tool starts it.** Trigami opens no network port for this.

## What the other tool can and cannot do

- It can start a task in one of **your Trigami projects**, pick a model from your list, and ask for a number of steps (up to a limit you control).
- It **cannot** change any safety setting. There is no way to turn the OS sandbox, Braveheart, the shell, web or folder rules off from there. The task runs under the same saved settings as a task you start in this window.
- It **cannot** name a folder. Only projects you set up in Trigami can be used.
- A step that would ask you for approval is **refused**, written to the audit log, and reported back so the other tool can tell you. Nothing is approved for you. Steps your own settings already allow (for example when Braveheart is on in your settings file) run as they would for you.
- The project rule (Settings, Safety) applies here as in the app: a command that only runs the project's own files or tests, with every path inside the project folder, runs without asking, and a file the task created may be rewritten. Anything that names a path outside the project, reaches the network or changes system settings would ask, so it is refused. A locked rule or a deny always wins.
- It reaches whatever **your settings for that project** reach: extra allowed folders, web access and any network machine you set to run without asking. Keep those narrow for projects you share with another tool.
- If **Braveheart** is on in your settings file, worker tasks are refused.
- Models that run in the cloud, or that need a key, are not offered unless you allow them. A task also stops after the time limit you set (30 minutes unless you change it). A job run that earns more steps also gets matching time (your per-run minutes times the raise, never past the job's remaining minutes); a run with no raise keeps your minutes. A job that gets more room sends the "A job got more room" notice on the channels you set up, if that notice is on.
- Every task is written to the audit log with the name of the tool that asked.

Only one task runs at a time, here or from another tool. If you are running one in this window, the other tool is told Trigami is busy and can try again. Tasks that edit files in a project you are also working on in this window can collide, so use a project you are not editing, or turn on "Say busy while this window is open".

Trigami will not run a worker task that was itself started by a Claude or Codex hand-off from Trigami, so two tools can never hand work back and forth forever.

## The web browser for tasks

Under **Allow the web browser (the browse tool)** on the same page, a switch decides whether a task may use a real browser. It is **off** by default, and turning it on asks you to confirm. When it is on, a task browses at the level you chose under Settings, Safety, Web, Web browsing (Look only or Full; Off becomes Look only) and always with Trigami's own clean browser profile, never yours. Typing into a password field and anything that may spend money are refused for a task, not asked.

## Turn it on

1. Open **Settings > Connections > Use Trigami as a worker**.
2. Switch on **Allow other AI tools to use Trigami** and confirm.
3. Tick the tools you use. The name is a label from the setup command, not a password: any program you run as yourself could use it.

The same switches are available from a terminal you type in: `trigami worker enable`, `trigami worker allow claude-code`, `trigami worker status`, `trigami worker setup`. Turning it on asks you to type yes, so a program cannot do it for you.

## Connect Claude Code

1. Open a terminal and paste the line below (the exact line for your computer is shown in Settings). Use the full path of your Trigami program.
   `claude mcp add --transport stdio --scope user trigami -- C:\path\to\trigami.exe serve-mcp --caller claude-code`
2. Start Claude Code and type `/mcp`. It should show **trigami** as connected.
3. Ask Claude Code to use it, for example: "Use the trigami worker to write tests for parser.py."

**Long tasks.** `run_task` can wait for the whole task, so one call usually returns the finished answer. Claude Code stops waiting on a tool after its own timeout, so set the environment variable `MCP_TOOL_TIMEOUT` (in milliseconds) to more than the longest wait you will ask for, for example `MCP_TOOL_TIMEOUT=1200000` for 20 minutes. Set it in the shell that starts Claude Code, or under `"env"` in its `settings.json`.

To share the setup with one project instead, put this in a file named `.mcp.json` in the project folder:

```json
{
  "mcpServers": {
    "trigami": {
      "command": "C:\\path\\to\\trigami.exe",
      "args": ["serve-mcp", "--caller", "claude-code"]
    }
  }
}
```

If you run Trigami from a Python checkout, the command is your Python program with `-m trigami serve-mcp --caller claude-code` after it.

## Connect Claude Desktop

1. In Claude Desktop open **Settings**, then **Developer**, then **Edit Config**. The file is `%APPDATA%\Claude\claude_desktop_config.json` on Windows and `~/Library/Application Support/Claude/claude_desktop_config.json` on a Mac.
2. Add this. If the file already has `mcpServers`, add only the `trigami` entry inside it. In JSON each backslash in a Windows path is written twice.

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

3. Save, then quit Claude Desktop completely and start it again. Trigami appears in the tools list.

## Connect Codex

1. Either run `codex mcp add trigami -- C:\path\to\trigami.exe serve-mcp --caller codex`, or open `~/.codex/config.toml` and add the block below. Codex stops a tool after 60 seconds unless you raise the limit (`tool_timeout_sec`, in seconds, must be longer than the wait you ask for), and a local model can take longer, so keep the timeout line.

```toml
[mcp_servers.trigami]
command = 'C:\path\to\trigami.exe'
args = ["serve-mcp", "--caller", "codex"]
startup_timeout_sec = 30
tool_timeout_sec = 900
```

2. Start Codex and type `/mcp` to check that **trigami** is listed.

In TOML, single quotes keep a Windows path's backslashes as they are.

## The tools the other tool sees

- `run_task`: runs a task and waits for the answer (45 seconds by default; the other tool can ask for longer with `wait_seconds`, up to the time limit you set for a task). If it is not done by then it returns a task id, and `task_status` can wait again.
- `start_task`, `task_status`, `cancel_task`: for longer jobs.
- `start_job`, `job_status`: a long goal. Trigami's planner cuts it into milestones, the local model builds them one by one, each is checked and saved as a git commit, and `job_status` shows the milestone table and what the job has spent. `cancel_task` stops it. Your local model plans by default. Pass `planner` (`local`, `signin` or `api`) to plan with your Claude sign-in or your Claude API key instead; that works only if you allowed cloud models, otherwise your local model plans. If the planner cannot produce a milestone list after two tries, the job stops as failed before any work.
- `list_projects`, `list_models`: what it may choose from.

The reply is a short digest: the outcome, the number of steps, the names of the files that changed, a test result if the task ran tests, how many steps were refused (one line each), and the first part of the final answer. The other tool can ask for the whole record with `detail: true`. The answer comes from a small local model, so the other tool is told to check it.

## If something is wrong

- **"Trigami's worker is turned off"**: switch it on above.
- **"has not allowed the caller"**: tick that tool in the list above, or the setup command has a different `--caller` name.
- **"busy"**: a task is running here or from another tool. Try again when it finishes.
- **A step "needed approval"**: run the task in this window, or change your own safety settings if you decide the step is fine. The other tool cannot do that for you.
