# Savings and usage: how much ran free on your own computer

Trigami counts the work your own model did and shows what the same work would have cost on a hosted (cloud) model. Open **Activity**: the top card says it in one line, for example "This week: 2.1M tokens done locally, about $38 saved (estimate)." Click **Details**, or switch to the **Advanced** view, for the numbers behind it.

**Every dollar figure is an estimate, not a bill.** The prices come from a table you can edit, and each figure says so.

## What the details show

- **Done on this PC** and **Went to the cloud**: tokens and calls. Cloud calls are split by provider (Claude, OpenAI). The cloud is used only when you set up a fallback model or chose a cloud model yourself.
- **Frontier tokens saved** and **Dollars saved**: what the local tokens would have cost on the comparison model, minus what really went to the cloud, minus what the manager (Claude Code or Codex, when they send jobs here) spent, minus electricity.
- **Hand-off spend**: the cloud cost of the times the local model was stuck or down and a stronger model stepped in.
- **Jobs finished**, average time and retries, and how often the stuck-ladder steps were used.
- **Local speed**: how fast your model reads and writes, when the server reports it.
- A daily chart (teal is your PC, coral is the cloud) and a table you can group by model, project, caller or job. **Export CSV** saves the same table.

Pick **Today**, **This week** (Monday to Sunday) or **This month**.

The Usage card also shows one line, "Claude API this month: $x of $y": what Claude API key models have cost so far this month against your monthly cap (Settings, Models, next to the Claude key).

## Tokens for one project

On the chat screen, the button "Project 4.2M tokens" (bottom line) shows everything the open project has used: all its chats and jobs, all time. Hover for the full number. Each card on the Projects screen shows it too. Click the button for "Tokens for" and the project's name: tabs for Today, Last 7 days and All time; tokens read (of which cached), written, model calls and runs; what they were used for (Main work steps, Fallback help, Review pass, Finish check, Fresh-eyes check, Summaries, Skill drafting, Wisdom reviews, Job planning, Manager packets, Other); the models used, with "about $x (estimate)" for paid ones; and the top chats. **Open full usage** goes to Activity, grouped by project, for this month.

Numbers follow the project, not its name: a renamed project keeps its total, and two projects with the same name are counted apart. Records written by early versions have only the name, so they still count for the project that has that name now (after a rename, those older records stay with the old name). Runs from the command line count under the folder name. Summaries, skill drafts, Wisdom reviews and job planning are counted from 1.18.0 on; earlier ones were not recorded, so the totals on Activity rise a little from then on. Eyes cloud frames are not counted per project. To see what fills the current chat's memory, click the Context meter.

## Change the prices

Settings, **Advanced**, "Usage prices (estimates)". Prices are dollars per million tokens: input, output and cached input. Choose which model the savings are compared with, and set your own power draw (watts) and electricity price. The built-in values are dated; the Claude prices are the published API prices on that date and the OpenAI and electricity numbers are guesses. **Back to the built-in prices** undoes your edits.

## In the terminal view

`/usage` prints the one-line headline. `/usage details` (optionally with `day`, `week` or `month`, and `model`, `project`, `caller` or `job`) prints the numbers.

## Where the numbers live

Two files in your settings folder: `usage-ledger.jsonl` (counts and names, never your messages, files or task text) and `usage-prices.json`. Nothing is sent anywhere. The assistant cannot read or change either file, and Braveheart does not unlock them while the line "Protect Trigami's own settings, spending limits and activity record" is on (the default). To start over, close Trigami and delete the ledger file yourself.

Some counts are estimated from text length (about four characters to a token) when a server does not report them. Those figures are marked as estimated. Tiny jobs save very little: the savings come from long, mechanical work.
