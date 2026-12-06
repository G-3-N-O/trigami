# Troubleshooting

## The model is not responding

1. Open Models in the sidebar and select Test next to the model. If it says it could not connect, the server is not running or the address is wrong.
2. Check that the address ends the way your server expects. Servers using the `openai` protocol usually end in `/v1`.
3. A local model may need a minute to load into memory the first time. Raise the timeout in the model entry if your model is slow.
4. For an online service, check that the key variable is set. Models whose key variable is missing show "key variable not set". Set it and restart the app.

## Nothing happens when I press Send

1. Look at the dot in the sidebar. "No model yet" means no model is added: open Models, then **Find a model for this PC**, or follow the welcome checklist (Ctrl+K, "Setup checklist").
2. A model that is added but not running looks the same as a wrong address. Start the engine (Ollama and LM Studio run in the background or in their own window; the llama.cpp server runs in a terminal window you leave open), then press Test again.

## Trigami cannot find my engine

Trigami never starts an engine and does not search for one by itself. Install it, start it, and add it with its address: Ollama `http://127.0.0.1:11434` (kind of server `ollama`), LM Studio `http://127.0.0.1:1234/v1` and the llama.cpp server `http://127.0.0.1:8080/v1` (kind of server `openai`). Find a model's **Register this model** fills these in for you.

## Settings says network blocking is not set up

Safe mode confines files from the first start. Blocking the network for commands the assistant runs needs one administrator approval on Windows, so it is off until you press the button in Settings, Safety, Sandbox and folders (Block network for sandboxed commands). Without it, commands can still reach the internet but cannot leave your project folder.

## The first reply takes a long time

A model that was idle may have been unloaded or put to sleep by its engine, or the computer sharing it may wake it on demand. The first question after a quiet spell can take 30 to 60 seconds while it loads. The first answer after the model has been idle can take a few minutes while it loads; Trigami says so in the chat. Nothing is wrong. Later replies are quick. If it never answers, see "The model is not responding" above.

## "Failed to fetch" in the browser

The page could not reach the Trigami program that serves it. Usually the browser tab has an old or wrong address: open the app again from the address Trigami printed when it started (it includes the `?t=` part), not from a saved tab. If the app runs on another computer, that computer may be off, asleep, or its firewall may be blocking the port; the Using a model on another computer page shows the firewall command.

## It loops or stalls

If the activity log shows the same step again and again, or the plan does not move:

- Select Cancel run (or press Esc), then send a smaller, clearer task.
- A small model may do better with tool mode `text`. Check this on the Models screen, under Edit.
- If the conversation is very long, set the context window on the model entry so older steps are summarized automatically.
- Open Advanced and read the Live work panel in Chat, or the Activity screen. Warnings there say what the app tried.

## A tool was denied, and why

Every denied or confirmed action says why, in the approval card or in the chat:

- **Outside the allowed folders.** Add the folder on the project's page (Projects, then the project, then Extra folders it may use), or move the files into the project.
- **A protected place.** Some places, such as the app's own settings and credential folders, are never allowed. No setting changes this.
- **The command is not on the allowlist.** Approve it once, or change Shell commands under Settings, Safety.
- **You did not answer in time.** A question with no answer counts as no. Run the task again and answer sooner.

The card names the rule and has a link straight to the setting that controls it. Changes apply on the next run.

## The red banner is showing

Something is set to skip questions: braveheart, a profile, or an automatic yes. The banner lists what. Turn those off in Settings, Safety to make the banner go away.

## The page says unauthorized

Open the app from its own window or from the link it printed. The link carries a one-time code that this launch needs.

## "The program files changed since they were last recorded"

At each start Trigami compares its own program files with a record it made for the same build (version and build number, shown in Settings, About). Installing a new build is not a change: the record is simply made again, and the audit log notes "program updated to build N". The warning appears only when files differ within the same build, which an update would not do. If you changed them yourself, delete `integrity.json` in the Trigami config folder and start again. If you did not, treat the computer as suspect and check what ran on it.
