# Long projects: jobs and milestones

A local model is good at a task of a few files. A bigger goal goes better as a **job**: Trigami cuts the goal into milestones, has the model work one milestone at a time, checks each one, and saves the project with git after every milestone that passes.

## Start a job

- In the chat, type **`/job`** and the goal, for example: `/job a small command-line note-taker in Python: storage, commands, tests`.
- In the terminal: `trigami job start "the goal"`, then `trigami job status`, `trigami job stop` and `trigami job resume`.
- Claude Code, Claude Desktop or Codex can start one through the worker (`start_job`, `job_status`).

The plan panel shows a **Job** block above the plan: every milestone with its state, plus **Stop** and **Resume**.

## Build with a team

A team is only an option for very long or hard projects that one model struggles with.

Up to three models on your own hardware can take turns on one job. Open the **+** menu of the message box, pick **Build with a team**, say what to build, pick **Plan with**, **Build with** and **Check with** (the same model may be picked more than once) and press **Start**. **Extra model** is optional: another model than the Plan and Check ones.

1. **Ideas:** the Plan model reads the project and writes a proposal. It cannot change anything.
2. **Second opinion:** the Check model names what is wrong or missing in the proposal.
3. **Third opinion** (with an Extra model): it names what both missed and which side it would take.
4. **Build:** the Build model plans and builds the milestones as in any job.
5. **Check:** the Check model tries the finished work. It cannot edit files. A problem is fixed only when its small test, run by Trigami inside the sandbox, fails on an assertion. A problem without such a test is listed as reported, not proven. With the sandbox off no such test is run.
6. **Second check:** after fixes, the work is checked once more. With an Extra model that model always does it, in a fresh chat.

The checker has to quote your goal: a problem about something you did not ask for is only reported. A turn that fails is skipped and the job goes on; the last message says so. A team job asks by the same rules as a plain one; a longer job has more steps that can ask. Each switch of models can add up to about two minutes.

Every job, with a team or without, ends by running the tests of its steps once more. The last message starts with how they ended, and names a test that fails. These runs ask nothing; a test that would need your yes is named as not run. An edit you save while they run is copied to `.scratch/team_kept/` and the file goes back to the job's version.

The picks are saved with the project, so `/job` there uses the team. **Stop using a team here** in the same dialog ends that. Hosted and fallback-only models cannot be in a team.

## What happens

1. A **planner** model writes the milestones. Each one has a title, a short task and an **acceptance command** that must pass, such as `python -m unittest`. By default your own model plans, so nothing leaves your computer. Under **Settings > Advanced > Plan long jobs with** you can pick **My Claude sign-in** (your own Claude account, set up under Models; it costs nothing extra here) or **An API key** (Claude Haiku through your `claude-api` model entry; about a cent per job, capped at $1.00, and counted against the monthly Claude cap described on the Models page). In the terminal, `trigami job start --planner local|signin|api` picks for one job. Private mode always plans on your computer, and so does any choice that cannot be used (no sign-in set up, no key). If the planner cannot produce a usable list after three tries, the job stops as failed before any work and says why. The planner sees the goal and short summaries, never your files.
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

## Resuming, and links that leave the project

**Resume** goes back to the last checkpoint. Files changed since are copied to `.scratch/job_kept/` (`.scratch/team_kept/` for a team job) before they are put back. A link or junction that leads outside the project is left out of checkpoints; if git tracks files behind one, remove the link before running a job.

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
