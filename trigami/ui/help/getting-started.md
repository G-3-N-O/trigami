# Getting started

Trigami is an assistant that works on your computer, inside one folder you choose, using a model you choose. It asks before it does anything risky. You can be working in about ten minutes.

## The welcome checklist

The first time you open Trigami a window shows three steps. Each has a mark (a check when it is done), one sentence, and one button. The same list stays on the empty chat until every step is done and your first task has finished, and Ctrl+K, "Setup checklist" opens it again.

1. **Connect a model.** A model is the AI itself. Trigami does not include one, so you install one. Press **Find a model for this PC**: Trigami looks at your hardware (it starts nothing and sends nothing), says which engine suits it, and lists models that fit. An engine is the program that runs the model. Install the engine and download the model (the steps are shown and can be copied), press **Register this model**, then **Check that it answers**. The check wakes the model, so the first answer can take a minute.
2. **Choose a project folder.** A starter folder is already chosen and named on the checklist. To use your own, open Projects, press New project, give it a name and pick the folder. Trigami can read and change files in that folder and nowhere else, unless you add an extra folder on the project page.
3. **Keep the safe setting.** Safe mode is the default: Trigami stays inside your folder and asks before it replaces a file or runs anything it cannot tell is harmless. Leave it on. If something relaxed it, the step turns into a warning with a button to review.

When steps 1 and 2 are done, **Fill in a first task** puts a small task in the message box. Nothing runs until you press Send (or Ctrl+Enter).

A longer, click-by-click guide for each engine (Ollama, LM Studio, llama.cpp, Basalt and a cloud key) is `docs/GETTING_STARTED.md` in the Trigami source folder.

## What you will see while it works

- **Chat** shows your task, the assistant's replies, and a short line for each tool it uses.
- **Plan** shows the steps it intends to take, as N of M done. The step shown as current is the one the work is on (judged from the files that changed lately), and a step is never drawn as done until it is.
- **Approval cards** appear when it wants to do something that needs your yes. Each one says why it is asking and which setting controls it. If you do not answer in time, the answer is no.
- **A run that stops early picks itself up.** If it hits the step limit (on your own models the limit alone never ends a run while a number the task states is unmet), or ends without a word, or with only a progress report (not a question to you), or when its replies could not be read, while its plan still has open steps, Trigami resumes it on its own (the chat shows "resuming on its own") and keeps going until the plan is done. It stops for good only when two resumes in a row finish no plan step and change no project file, when the task states a number (such as at least 98% pass) that it cannot reach, which it reports as "Not finished" instead of done (the first line names the plan step that is still open, or the target that is short), when it has resumed 10 times for one task (type continue to let it go on), when you cancel, or when the model is going in circles; then it tells you the real reason and waits for a new instruction. If the engine stops answering, Trigami waits for it and sends the same request again; the wait does not count against the run.
- **The tuning line** above the conversation, such as "Tuned for your model: 32k context, text tool mode", is the app adjusting itself to your model. You do not need to do anything. Select Details to see more.
- **Web search.** When it needs to look something up, such as an error message, it can search the web on its own and read a page. This follows the Web access setting in Settings, Safety.

## Your first long project

A task is good for a few files. For a bigger goal, type `/job` and the goal in the chat, for example `/job a small note-taking tool in Python with tests`. Trigami splits it into milestones, does one at a time, checks each, and saves the project after every good one. To look at each milestone before the next starts, turn on Settings, Safety, **Pause between milestones**: the job stops, shows what changed, and waits for you to type **continue** or a note. See the Long projects page.

## The progress line

While a run works, the bottom line of the chat screen reads like this: "Step 142 of 150 · Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min) · Last reply 41 tok/s · Context 40% · Project 4.2M tokens".

- **Step 142 of 150** is how many times the run has called the model and its current limit. The limit grows when the run earns more room (the chat says why). The number turns the warning color in the last 2 steps. In a job, the job block's own "N of M steps" is shown instead.
- **Files** counts what the run has changed in your project and how much it grew (on a phone it is shorter, "Files: 2 · 16.7 KB · +16.7 KB / 5 min"; a screen reader still hears the full wording). If the run is still working but nothing has changed on disk for 3 minutes, it turns amber: "No file changes for 6 min". Click it for the live list (name, size, lines, growth, newest first; "just changed" for 10 seconds).
- **Project 4.2M tokens** is what the project has used so far. Click it for the breakdown (see Savings and usage).

On a phone the line wraps instead of running off the side.

## Simple and Advanced

The sidebar has five screens: Chat, Projects, Machines, Models and Activity. Settings (the gear), Help (the question mark) and a status light sit at the bottom of the sidebar. Press Ctrl+K from anywhere to search screens, settings and commands.

The app opens in the Simple view, which shows the few things most people use. The **Show live work** switch at the top (the Advanced view) opens every "Advanced" section and adds a live work panel to Chat: tool-call details, switches for each tool and tuning health. It is remembered for next time.

To let Trigami use your own signed-in browser (Edge, Chrome, Brave), open **Settings > Connections** and press **Set up my browser**; the Quick start in the Browse in your own browser help page walks through it in about a minute.

## Where things are saved

Settings are saved in your per-user configuration folder. Model entries never contain your key, only the name of the environment variable that holds it (or, for a key you paste under Fallback model, Windows' secure store).
