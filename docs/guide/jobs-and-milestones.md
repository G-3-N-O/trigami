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

### How a job ends

When every milestone is done, Trigami runs the milestones' tests once more, because a later step can break what an earlier one built. The last message starts with the result: **All 7 tests pass.**, or which one does not. A job with a failing test is still done, and it says so and names the step; the notification says **Done, but a test fails**.

- No model is used and nothing is asked. A test that would need your yes is not run and is named as not run, for example when your shell setting is **ask**.
- What a test changes in the project is put back. So is an edit you save yourself while these tests run: your version is copied to `.scratch/team_kept/` first, and the file goes back to the job's version.
- Each test keeps its own time limit, and all of them together get 10 minutes, or less when the job has less time left.

## Build with a team

A team is only an option for very long or hard projects that one model struggles with.

Up to three models on your own hardware can take turns on one job. One drafts a proposal, a second one gives its opinion on it, one builds, and one checks the finished work. An optional **Extra model** gives a third opinion and checks the finished work a second time.

1. Open the **+** menu of the message box and pick **Build with a team**.
2. Say what to build. What you already typed is filled in.
3. Pick **Plan with**, **Build with** and **Check with**. The same model may be picked more than once, so a team is one, two or three models.
4. If you like, pick an **Extra model**. It has to be another model than the ones under **Plan with** and **Check with**, and it may be the Build model.
5. Press **Start**.

Only models on your own hardware are listed, on this computer or on a paired one. Hosted models and fallback-only models are not offered.

The picks are saved with the project. From then on `/job` in that project uses the team, and its **Build with** model is used even when another model is picked in the message box. Ordinary messages always use the picked model. To go back, open the dialog and press **Stop using a team here**.

The same from a terminal: `trigami job start "the goal" --model BUILDER --plan-with PLANNER --check-with CHECKER`, and `--extra NAME` for the Extra model.

### The turns

Each model finishes its whole turn before the next one is loaded. The Job block has a line for each turn, and every message says which model is working.

1. **Ideas** (Plan with). It reads the project, searches the web where the project allows it, and writes a proposal. It cannot write files or run commands. In Private mode it has no web.
2. **Second opinion** (Check with, when it is not the same model as Plan with). It reads the proposal and names what is wrong or missing.
3. **Third opinion** (Extra model, when you picked one). It reads the proposal and the second opinion and names what both missed, where it disagrees and which side it would take.
4. **Build** (Build with). It plans the milestones and builds them as in any job. It gets the proposal and the opinion of the Extra model as information, not as instructions. The goal stays yours: neither adds to what the work is checked against.
5. **Check** (Check with). Before it, the tests of the finished milestones run once; one that no longer passes is told to the checker. It reads the files and runs the program. It cannot edit files. Nothing is asked in this turn: a command that would need your yes is declined. For each problem it names it writes a small Python or JavaScript test. Trigami runs that test itself, only inside the sandbox. With the sandbox off the test is not run, and the problem is listed as **Reported, not proven**.
   - A test that fails on its assertion becomes a **Fix:** step. The builder gets two tries. A fix that still fails is undone and listed as **Not fixed**.
   - The checker has to quote the words of your goal that the problem rests on, at least two words in a row. A problem about something you did not ask for is listed as **Reported, not proven**, and nothing is changed for it.
   - A problem with no test that could be run is listed as **Reported, not proven**.
   - A test that passes, or breaks for another reason, is dropped.

6. **Second check.** After fixes the check runs once more. With an Extra model that model does it, in a fresh chat, also when the first check found nothing. There are never more than two checks. A fix only counts when its own test passes and it breaks nothing: the tests that passed before the check, and those of the earlier fixes, have to keep passing.

A turn that fails (the model does not answer, runs out of steps or says nothing usable) is skipped and the job goes on. The last message says what was skipped, and it never says the work was checked when it was not.

### Good to know

- A team job asks by the same rules as a plain one; a longer job has more steps that can ask. What would need your yes in the ideas turn, the check turn or a checker's test is declined instead. A step's check command runs by the same rule as in any job, although its planner has read the proposal, which may come from web pages.
- When the first turn read the web, the building steps also decline, without asking, a web address long enough to carry data if it goes to a site that your goal and your note do not name. Braveheart is as before.
- If the builder's model is gone or may not be used any more, the job does not start again with another one. Start a new job, or use `trigami job resume --model NAME`.
- Switching models can add up to about two minutes each time, mostly while a model loads.
- Trigami stops a model engine it can stop before the next one loads, and lets go of the team's engines when the job ends unless your picked model uses them. An engine that will not stop is waited for up to a minute. A pinned engine, or a model server Trigami did not set up to start and stop, stays loaded, so make sure the computer has room for it.
- The turns count toward the job's steps and minutes.
- When a command of the checker changes project files, they are put back and a copy of what was found is kept in `.scratch/team_kept/`. Files that git ignores are not put back, and neither is a repository inside the project; the job says so.
- Worker mode, Telegram and scheduled tasks do not use a team. A stopped team job is resumed in the window or with `trigami job resume`.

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

## Checkpoints, links and resuming

- A job saves and rolls back with git. A link or junction in the project that leads outside it is left out, and the job says so once. If git already tracks files behind such a link, the job does not run until the link is removed (remove the link, not what it points to). It also stops when a folder with tracked files cannot be listed, for example while another program holds it open. The same goes for a `.git` folder with a `commondir` file.
- **Resume** goes back to the last checkpoint. Files you changed since are put back, and a copy of each is kept in `.scratch/job_kept/` (`.scratch/team_kept/` for a team job). The job names the folder. If a file cannot be copied, nothing is put back and the job stops.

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
