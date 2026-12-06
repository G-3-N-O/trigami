# Long projects: jobs and milestones

A local model is good at a task of a few files. A bigger goal goes better as a **job**: Trigami cuts the goal into milestones, has the model work one milestone at a time, checks each one, and saves the project with git after every milestone that passes.

## Start a job

- In the chat, type **`/job`** and the goal, for example: `/job a small command-line note-taker in Python: storage, commands, tests`.
- In the terminal: `trigami job start "the goal"`, then `trigami job status`, `trigami job stop` and `trigami job resume`.
- Claude Code, Claude Desktop or Codex can start one through the worker (`start_job`, `job_status`).

The plan panel shows a **Job** block above the plan: every milestone with its state, plus **Stop** and **Resume**.

## What happens

1. A **planner** model writes the milestones. Each one has a title, a short task and an **acceptance command** that must pass, such as `python -m unittest`. By default your own model plans, so nothing leaves your computer. Under **Settings > Advanced > Plan long jobs with** you can pick **My Claude sign-in** (your own Claude account, set up under Models; it costs nothing extra here) or **An API key** (Claude Haiku through your `claude-api` model entry; about a cent per job, capped at $1.00, and counted against the monthly Claude cap described on the Models page). In the terminal, `trigami job start --planner local|signin|api` picks for one job. Private mode always plans on your computer, and so does any choice that cannot be used (no sign-in set up, no key). If the planner cannot produce a usable list after two tries, the job stops as failed before any work and says why. The planner sees the goal and short summaries, never your files.
2. Each milestone runs in fresh chats with the project's plan, decisions and file map handed to the model.
3. Trigami checks the work itself:
   - A plan step only counts as done after real work.
   - A "write" step needs a changed file, and a "test" step needs a passing test.
   - A second look at the changes can send steps back.
4. When the acceptance command passes, the project is committed with the milestone title. When it fails, the folder goes back to the last good commit and the milestone is tried again with a note on what went wrong, up to three times.

The project folder needs **git**. A folder that is not a git repository yet gets one, with your current files as the first commit.

## Pausing between milestones

Under **Settings, Safety, More, Long jobs**, **Pause between milestones** makes the job stop after each milestone that passes. It shows what changed, pings your phone if one is paired, and waits. Answer in the chat:

- **continue** carries on.
- Anything else is a note for the next milestone.

**Continue on its own after this many minutes** (0 means wait for you) carries on by itself after that long. This is a pause between milestones, never an approval prompt.

## Files Trigami keeps

These files live in `.trigami/` inside the project. They are not committed, and the assistant cannot overwrite them with its file tool.

| File | What it holds |
| --- | --- |
| `JOB.json` | The job and its milestones |
| `PLAN.md` | The current plan |
| `DECISIONS.md` | Decisions the model recorded with their reasons |
| `MAP.md` | Every source file with its purpose and its functions |

## Limits

A job stops on its own at 12 milestones, 800 model steps or 8 hours, whichever comes first. A stopped job resumes from its last good commit. When milestones pass their checks, the job's limits can grow (see **Let big jobs grow** in Settings > Advanced); the job card shows the new limits and one line saying why, and you get one notice the first time.
