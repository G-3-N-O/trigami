# Jobs and milestones

**What this is.** A local model is good at a task of a few files. A bigger goal goes better as a **job**: Trigami cuts the goal into milestones, has the model work one milestone at a time, checks each one, and saves the project with git after every milestone that passes. A job has limits on steps and time, and those limits grow as milestones pass. This page covers starting a job, what happens, the limits and the files Trigami keeps.

## Start a job

- In the chat, type `/job` and the goal, for example `/job a small command-line note-taker in Python: storage, commands, tests`.
- In a terminal: `trigami job start "the goal"`, then `trigami job status`, `trigami job stop` and `trigami job resume`.
- Claude Code, Claude Desktop or Codex can start one through worker mode.

The plan panel shows a **Job** block with every milestone and its state, how many steps and minutes the job has used, plus **Stop** and **Resume**.

## What happens

1. A **planner** writes the milestones, sized for about 60 model steps each. Each milestone has a title, a short task and an **acceptance command** that must pass, such as `python -m unittest`. By default your own model plans, so nothing leaves your computer. To change that, open Settings, **Advanced**, **Plan long jobs with** and pick **This computer**, **My Claude sign-in** or **An API key** (an API plan costs about a cent and is capped).
2. Each milestone runs in fresh chats with the project's plan, decisions and file map handed to the model. A milestone gets up to 4 runs per try.
3. Trigami checks the work itself: a plan step only counts as done after real work; a "write" step needs a changed file; a "test" step needs a passing test; a second look at the changes can send steps back.
4. When the acceptance command passes, the project is committed with the milestone's title. When it fails, the folder goes back to the last good commit and the milestone is tried again with a note on what went wrong, up to 3 tries.

The project folder needs **git**. A folder that is not a repository yet gets one, with your current files as the first commit.

## The limits

Every job has its own limits. A new job starts with:

| Limit | Starts at |
| --- | --- |
| Milestones | 12 |
| Steps for the whole job | 800 |
| Minutes for the whole job | 480 (8 hours) |
| Steps for one run | 40 |
| Runs for one try at a milestone | 4 |
| Tries for one milestone | 3 |

A job stops on its own when it reaches the milestone, step or time limit, whichever comes first. A stopped job resumes from its last good commit.

### How the limits grow

A big project needs more room than a small one. So the limits grow as the job proves itself:

- **Each milestone that passes its check adds 200 steps and 60 minutes** to the job's totals.
- **The totals stop growing at 3,000 steps and 24 hours.** If you set a larger limit yourself, yours is kept.
- **A failed try adds nothing.** Only a milestone that really passed counts.
- **A single run can earn extra steps.** A run starts at 40 steps. Each time it shows real progress (a check that now passes, or project files that really changed) its limit goes up, to at most 150 steps. It never gets more than the job has left. The rules for what counts as progress are on [Step limits and how they grow](step-limits.md).
- **Nothing is saved to your settings.** A raise lasts for that job only.

The job card shows how much has been used, for example "120 of 1000 steps, 25 of 540 minutes", and a line saying why the limit moved, for example "The job's limit was raised from 800 to 1000 steps and from 8 hours to 9 hours because 1 milestone is done." The first time a job gets more room, you also get one notification, **A job got more room**. To turn that notice off, open Settings, **Phone and alerts**, and switch off **A job got more room**.

### Change how limits grow

1. Open Settings (the gear at the bottom of the sidebar, or Ctrl+,).
2. Open the **Advanced** tab, then the **Runs** fold.
3. Set **Let big jobs grow**:
   - **On** (the default): totals grow as above. On your own model (local or on your network, not paid or metered) there is no step ceiling for a run or the job; the job file itself holds at most 20,000 steps and 7 days. On a paid or hosted model a job tops out at 3,000 steps and 24 hours, and one run at 150 steps.
   - **Off**: the job keeps the limits it started with.

An upgrade keeps an explicit Off; the old "Up to the ceiling" and "No ceiling" choices become On.

The setting is read when a job starts or resumes.

### Jobs started from another program

A job started through worker mode grows its totals the same way. Each run of it still stays within the step cap its owner set.

## Pause between milestones

Open Settings, **Safety**, then the closed **Advanced** fold, **Long jobs**. Turn on **Pause between milestones** to stop the job after each milestone that passes. It shows what changed, pings your phone if one is paired, and waits.

- Type **continue** in the chat, or press **Continue** on the Job block, to carry on.
- Type anything else and it becomes a note for the next milestone.
- **Continue on its own after this many minutes (0 = wait for me)** carries on by itself. At 0 it waits for you.

This is a pause between milestones, never an approval prompt.

## Files Trigami keeps

In `.trigami/` inside the project (not committed, and the assistant cannot overwrite them with its file tool):

| File | What it holds |
| --- | --- |
| `JOB.json` | The job, its milestones and what it has earned |
| `PLAN.md` | The current plan |
| `DECISIONS.md` | Decisions with reasons |
| `MAP.md` | Every source file and its purpose |

Throwaway files (one-off check scripts, output dumps) go in `.scratch/` at the top of the project. It is not committed, the checks and the step-limit evidence ignore it, and the tidy-up moves leftovers there. An older `.trigami/scratch` folder from an earlier version is left as it was.

## Tips

- Say what "done" looks like, and name the language and test tool.
- Start in a new empty folder the first time.
- If a milestone keeps failing, read `DECISIONS.md` and the audit log, then stop the job and give a smaller goal.
- If a job stops at its limit and you want it to go on, press **Resume**, then check **Let big jobs grow**.
