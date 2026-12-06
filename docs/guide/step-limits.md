# Step limits and how they grow

**What this is.** Every chat run has a limit on how many times it may call the model, so a model that is lost cannot work forever. A run that is clearly getting somewhere does not need to stop at that limit, so Trigami raises it, a little at a time, but only while it can see real progress. This page explains the limit, what counts as progress, the one setting that controls it and what happens when a run stops anyway. For jobs, see [Jobs and milestones](jobs-and-milestones.md).

## The basics

- The limit is **Most steps per run**. The default is 150 model calls. You can set any number from 1 to 500.
- When a run reaches its limit with plan steps still open, it stops and says so (on your own models the limit alone never ends a run: see "A stated target" below). Say **continue**, or wait: Trigami may pick the work up again by itself (see "When a run stops anyway" below).
- A raise lasts for that one run. Nothing is written to your settings, and the next run starts again at **Most steps per run**.

## How a limit grows

When a run is about to reach its limit and it still has plan steps open, Trigami asks one question: since the last raise, did the run show real progress? If yes, the limit goes up. If no, it stays.

- **One raise adds half of Most steps per run**, but at least 10 and at most 50. With the default of 150, each raise adds 50.
- A run can earn as many raises as it keeps proving itself, up to the top for the model you use (see the setting below). On your own models there is no top.
- After each raise the run must show new progress before it earns the next one.

The chat tells you what happened, in plain words:

- "the step limit went from 150 to 200 model calls because a check that was failing now passes"
- "the step limit stays at 150 model calls: it is repeating itself (the same command failed the same way 3 times)"

The "stays" message appears once per run, the first time a raise is refused.

## What counts as progress

Trigami looks at what really happened, not at what the model says. A raise needs at least one of these since the last raise:

1. **A check that now passes, as new evidence.** A check is a test run, a test script, an import or smoke check, or any command whose output ends in a test summary. It counts when it:
   - passes after it failed before, or
   - passes after project files changed since it last ran, or
   - shows more passing tests than before, after files changed.
2. **Project files really changed on disk.** The file's content became something it never was earlier in this run, whether the model wrote it with the file tool or a command changed it. Logs, caches, build folders and similar files that change by themselves do not count.

Two more rules:

- **Ticking plan steps is not enough.** A plan step marked done earns nothing by itself.
- **A run that has run no check at all** needs both a real file change and a plan step ticked done since the last raise.

## When a run does not earn a raise

A run gets no raise while it is repeating itself:

- the same command failed the same way 3 times since the last raise, or
- a file was written back to a version it had earlier in the run.

The one exception is a check that passes after the repeat: that is real progress, and it clears the way.

## The setting: Let big jobs grow

1. Open Settings (the gear at the bottom of the sidebar, or Ctrl+,).
2. Open the **Advanced** tab, then the **Runs** fold.
3. Find **Let big jobs grow** and pick one:

| Choice | What it does for a chat run |
| --- | --- |
| **On** (the default) | On your own models (local, or on your network, not paid or metered) a run has no step ceiling. It keeps going while it earns more room with real progress, and ends when it finishes, stops earning room, gets stuck and goes through its help twice with nothing changing, or you press Stop. Paid and hosted models can still earn raises, up to 1,000 model calls for a chat run. |
| **Off** | The limit never goes up. A run stops at Most steps per run. |

Paid and hosted models also keep their daily and dollar caps. The same setting governs jobs, which have their own totals; see [Jobs and milestones](jobs-and-milestones.md). A quick way to find it: press Ctrl+K and type "grow".

If you upgraded and had chosen Off, it stays Off. The old choices "Up to the ceiling" and "No ceiling" are now On.

## A stated target

When the task states a number, such as "at least 98% pass" or "100,000 rows", Trigami compares it with what the checks the run ran actually showed. A plan step is not ticked done while its target is short, and a final answer with the target unmet is sent back. While the score keeps rising the run goes on; on your own models the step limit does not end it, and a final answer that comes at the last step still gets the end checks (the fresh-eyes review and the finish check). If the score stops rising the run gets help, and if it still cannot get there it ends as not finished with a first line like "Not finished: 97.6%, target 98%". Paid and hosted models keep their caps; a missed target at a cap is also reported as not finished, never as done.

## The end of a run: tests and notes

- **Failing tests at the end are fixed.** When the run says it is done and the project's tests fail, Trigami reruns the whole tests folder and sends the run back with the failing command, the end of its output and the names of the failing tests. The run must fix the code: deleting, skipping or weakening a test, or a pass with no code change, is not accepted. If it truly cannot, it ends as not finished and the first line says what was met and what was not, for example "Targets met: grade 98.8%, speed test 100,000 rows. Not finished: 4 of 19 project tests fail (transactions)."
- **No "wrap up" while more room will come.** While the step limit will be raised, the notes the model gets say to keep working and that more room will be given (said once per run). The "start wrapping up" wording is used only when the run really is about to end. A time limit cannot be raised, so its note stays honest about the minutes left.
- **A report step comes last.** A step such as "Write REPORT.md" cannot be ticked while steps before it are open; the model is told which ones to finish or tick first.

## When a run is stuck in a loop

Small edits around one failing check can look like progress, so Trigami also watches for this. When the same script or command has failed 6 times in a row on the same plan step, with changes in between and no pass since, the run is stuck. It says so in the chat in one line, then tries one help step per further failure: lessons from Wisdom (when there are any), a web search on the error (built from the failing check, not the plan step), asking the fallback model at once if the search did not help (only if one is set up and allowed; otherwise it says it skipped that), a different or smaller approach, then asking you. Each step shows under "Got stuck and tried". Help never runs out: each new problem gets the whole sequence again. A run stops only after two full rounds of help on the same failing output with nothing changing, and then it asks you a specific question; answer it or type "continue". A check that exits cleanly but prints a score below its target (or below 100% with no target) counts as failing too: three runs of it with edits in between and no better score make the run stuck. Trigami also makes one web search on its own after the second failure of the same check. The search words come from the error, the failing test or function and the file that changed; the plan step is added only when it fits. The chat line says what was searched and what was found. A check that passes now and then never triggers this, and a debug script that only prints is not counted against the failing one. After an automatic resume, the run starts with the next help step. See [The fallback model](fallback-model.md).

## Help steps at the limit

Separately from raises: when a run reaches its limit stuck, with plan steps open and help it has not tried yet, Trigami adds a few extra steps once (6 model calls) so the stuck-run help steps can run before the run ends. This happens at most once per run.

## When a run stops anyway

When a chat run stops with plan steps still open, Trigami can start the next run on its own, with a note of how many steps are left and which files were already written. This happens when the run ended because of:

- the step limit,
- a quiet or misread ending, such as a progress report instead of a result, or
- replies that could not be read.

It does not happen when:

- you canceled the run,
- you typed something for the next turn (your message replaces the automatic one),
- the model said it was finished, or asked you a question, or
- there is no plan to go on with.

Trigami stops resuming when:

- **Nothing moved twice in a row.** Two resumes in a row with no plan step finished, no project file changed and no check newly passing. The chat says it is stuck. Give it a new instruction or a hint.
- **It reached 10 automatic resumes for one task.** The chat says so. Type **continue** to let it go on.

## Other kinds of runs

- **Worker runs.** A program such as Claude Code or Codex that uses Trigami through the worker (MCP) connection keeps the step cap its owner set. Those runs never grow. A job started through the worker still grows its totals, but one run of it never goes past the owner's cap.
- **The paid fallback model** keeps its own limits.
- **Paid and hosted models** keep the old tops: 1,000 model calls per chat run, 150 steps per job run, and for a job 3,000 steps and 24 hours.

## Questions

**The run stopped and I want it to keep going.** Type **continue**.

**It stopped at 150 and never grew.** On your own model with **Let big jobs grow** On there is no ceiling, so this means it was not earning room. Read the chat line that starts "the step limit stays at": it says why. The usual reasons are that no check passed and no file changed, or that the run was repeating itself.

**I want a hard top.** Set **Let big jobs grow** to **Off** (on a paid model the tops above already hold), or lower **Most steps per run**.
