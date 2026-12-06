# The terminal view

`trigami tui` runs the same assistant in a terminal window. It uses the same models, folders, safety settings and approvals as the app window, so nothing you set up has to be done twice. It needs a small add-on: `pip install "trigami[tui]"`.

## What you see

- **The conversation** in the middle. Your task starts with the arrow. Text from the assistant appears as it is written.
- **A plan bar** under it when the assistant has made a plan: a colored progress bar and the next step.
- **A status line** with the model, the safety level, the plan (N of M), how full the model's memory is, and whether it is working or waiting for you.
- **The prompt** at the bottom. Type a task and press Enter. Type `/` to see commands.

## Approvals

When the assistant wants to do something risky, a card opens. It shows exactly what it will do, why it is asking and which rule applies. For a file change it shows what will change.

- Press **Y** to allow it once. Allow only starts working about half a second after the card opens, so a letter you were already typing cannot approve it.
- Press **N** or **Esc** to say no. That works at once.
- **Enter never allows.** A stray key press cannot approve anything.
- If you do not answer in time, the answer is no.

A red bar across the top means braveheart or auto-allow is on, so some things will run without asking. Under Braveheart the restriction lines (set at this computer's own screen in the app window) still hold. It stays on screen, even over cards and settings, for as long as it is on. Braveheart can be turned on with `/braveheart on` in the terminal view (no phrase to type; the app window asks you to confirm with a click), or by starting with `trigami tui --braveheart`. Type `/braveheart off` to turn it off.

## Settings in the terminal view

The terminal view uses the same saved settings as the app window, so what you chose there applies here.

- **Web browsing.** `/settings`, then Safety, shows the level (off, look only or full) and the page cap. Change them in the app window under Settings, Safety, Web, Web browsing. A password field or anything that may spend money always opens an approval card; the card says what the assistant wants to do and never shows the text it would type.
- **Browser profile.** Each project picks Trigami's own clean profile or your own Edge or Chrome profile in the app window (Projects). The terminal view follows that choice.
- **Page pictures.** `view_page` and `browse` save pictures in the project's `.trigami/pages` folder. The terminal cannot draw them, so open the file to look.
- **Right tools.** When a goal needs a tool this computer lacks (Node.js for a website, .NET for a Windows app), a card asks once per project before anything is installed. Say no and it falls back to Python.
- **Protected files.** A command that runs without asking cannot change `.git`, editor folders, virtual environments and other files your own tools run later. If it makes one of those names, the output says it was moved to `.trigami/quarantine`.
- **Simple and Detailed.** The app window's Simple and Detailed activity views correspond to the terminal's plain view and `/advanced`.

## Commands

Type `/` and the command name. Press `?` (with an empty box) or F1 for the full list, or Ctrl+K to search commands, settings and help.

| Command | What it does |
| --- | --- |
| `/help` and `/help safety` | Open help, or one topic |
| `/settings` | Theme, safety summary, models, advanced numbers, About |
| `/model` and `/model NAME` | Show the models, or pick one for the next task |
| `/reasoning` and `/reasoning LEVEL` | Show or set how long a thinking model may think: low, medium, high or default (only for models set up for it) |
| `/advanced` | Show a side panel with every step and tool call, step counts and speed |
| `/sessions`, `/resume N`, `/branch N [turn]` | Saved conversations: list, continue, or fork from an earlier turn |
| `/new` | Start a fresh conversation |
| `/folder PATH` | Pick the project folder |
| `/cancel` or Esc | Stop the running task |
| `/sandbox on\|off` | Turn the OS sandbox on or off. `/sandbox network block\|allow` sets whether sandboxed commands get a network; `setup` and `remove` handle the Windows network block (asks for administrator approval once) |
| `/private on\|off` | Private mode: a fallback hand-off sends only a short, scrubbed question, after you approve the exact text |
| `/memory` and `/memory clear project\|global` | Show what the assistant remembers across chats, or clear one memory file |
| `/braveheart on\|off` | Allow all except the restriction lines you kept (Settings, Safety, Braveheart); the OS sandbox is off. Off brings your own settings back |
| `/setup` | Find a model and engine for this PC (nothing is downloaded). `/setup rescan`, `/setup N`, `/setup register N` and `/setup confirm` follow the steps |
| `/rig` | Your model, engine and harness, and this PC. `/rig score` shows the Rig Score |
| `/usage` | Work done locally, tokens and dollars saved (estimates). Add `details` and `day`, `week` or `month` |
| `/extensions` | List extra tools and colors, turn one on for this project (you see what it asks for first) |
| `/machines` | Other computers the model may reach over SSH: add, test, turn on |

## Saved conversations

Each finished task is saved in your configuration folder: what you asked, the final answer, and the names of the tools used. File contents and tool output are not saved. Resuming a conversation hands the earlier turns to the model as background notes, marked as untrusted, so they can never change the rules.

## Look

The terminal's own font is used, so choose a font you like in your terminal's settings (JetBrains Mono works well). The theme follows the Settings choice and is shared with the app window. A ready-made Windows Terminal color scheme is in `docs/windows-terminal-trigami.json`.
