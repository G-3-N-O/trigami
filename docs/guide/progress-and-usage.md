# The progress line, project tokens and live files

While a run works, the bottom line of the chat screen tells you where it is, how much it has written and what the project has used so far. (In the classic layout the same line sits in the chat header.) It looks like this:

`Step 142 of 150 · Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min) · Last reply 41 tok/s · Context 40% · Project 4.2M tokens`

On a phone the line wraps onto short lines and never runs off the side.

## Step 142 of 150

"Step 142 of 150" is how many times the run has called the model and the run's current limit. The limit changes when the run earns more room ("Step 151 of 200", with the note saying why; see [Step limits](step-limits.md)). In the last 2 steps before wrap-up the counter turns the warning color. During a job, the job block's own "N of M steps" is shown instead. The finished card also shows the count, for example "in 16 s, 4 steps". If you open Trigami on your phone or in a second window in the middle of a run, the step and the files show at once, and the page shows the run so far: your task, the steps and the notices.

"Last reply 41 tok/s" is how fast the model wrote its last reply, counted from its first token of any kind (thinking included) to its last. A reply too short to measure shows no new number.

## Files: how a long run is doing

"Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min)" counts the files the run has made or changed in your project and how much they grew. The same line sits under the open plan step in "Steps and details". On a phone the files part is shorter ("Files: 2 · 16.7 KB · +16.7 KB / 5 min"), which saves a line and sits on its own row under the plan; a screen reader still hears the full wording. On a computer the "Files: N changed, X KB" phrase stays on one line.

If the run is still working but nothing has changed on disk for 3 minutes, the line turns amber: "No file changes for 6 min". That is not always a problem (the run may be thinking or running a long test), but it is the quickest way to tell a stuck run from a busy one. While a command is still running the line never says "No changes", and it refreshes during long commands.

In the step lists (Simple and Detailed) and on the finished card, an edit shows its size, for example "Edited game.py +10 -15".

Click the line to see the live list: each file's name, size, lines, how much it grew since the run started (or "new"), newest first. A file that changed in the last 10 seconds is marked "just changed". Trigami looks at your project after each write or command, at most every 2 seconds. It skips `.git`, `.scratch`, `.trigami`, `node_modules`, `__pycache__` and virtual environments, looks at no more than 5,000 files and lists up to 200. Databases and other large data files are listed as "data" but left out of the total and the growth. When one output file passes 1 GB, a plain "Large file" line appears.

## Project tokens

The button "Project 4.2M tokens" is everything the open project has used: all its chats and jobs, all time. Hover for the full number. It updates when the chat screen shows, when you change project, when a run ends and every 30 seconds while a run works. Each card on the Projects screen shows the same number.

Click it to open "Tokens for <project>":

- Tabs for **Today**, **Last 7 days** and **All time**.
- **Read** (of which cached), **Written**, **Model calls** and **Runs**.
- **What they were used for**: Main work steps, Fallback help, Review pass, Finish check, Fresh-eyes check, Summaries, Skill drafting, Wisdom reviews, Job planning, Manager packets and Other. Hover a label for what it means.
- **By model**: your own models, and for paid models "about $x (estimate)", worked out from the prices in Settings > Advanced > Usage prices. Dollar figures are estimates, not a bill.
- **Top chats** in the project.
- A pointer to the **Context meter**: click it to see what fills the current chat's memory right now.
- **Open full usage** goes to Activity > Usage for this month, grouped by project (the Activity page has no filter for one project).

### Good to know

- Summaries, skill drafts, Wisdom reviews and job planning are counted too; very early versions did not record them, so totals from those versions are a little lower.
- The numbers follow the project itself, not its name: a renamed project keeps its total, and two projects with the same name are counted apart. Records written by early versions have only the name, so they still count for the project that has that name now (after a rename, those older records stay with the old name). A run from the command line counts under its folder name.
- Screen-watching (Eyes) cloud frames are not counted per project.

See also [Notifications and the end-of-run card](notifications.md) and [Step limits](step-limits.md).
