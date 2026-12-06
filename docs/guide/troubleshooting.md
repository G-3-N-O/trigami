# Troubleshooting

Fixes for the problems people hit most, one short section each. Use Ctrl+F to find your symptom. For anything that is not here, see "Still stuck" at the end.

## The model is not responding

1. Open **Models** and press **Test** next to the model. "Could not connect" means the server is not running or the address is wrong.
2. Check the address ends the way your server expects. Servers using the `openai` protocol usually end in `/v1`.
3. A local model may need a minute to load into memory the first time. Raise the timeout in the model entry if yours is slow.
4. For an online service, check that the key variable is set. Models whose key variable is missing show "key variable not set". Set it and restart the app.

## Nothing happens when I press Send

Look at the dot in the sidebar. "No model yet" means no model is added: open Models, then **Find a model for this PC**, or follow the welcome checklist (Ctrl+K, "setup checklist"). A model that is added but not running looks the same as a wrong address: start the engine, then press Test again.

## Trigami cannot find my engine

Trigami never starts an engine and does not search for one by itself. Install it, start it, and add it with its address: Ollama `http://127.0.0.1:11434` (kind `ollama`), LM Studio `http://127.0.0.1:1234/v1` and the llama.cpp server `http://127.0.0.1:8080/v1` (kind `openai`). **Register this model** fills these in for you.

## Settings says network blocking is not set up

Safe mode confines files from the first start. Blocking the network for commands the assistant runs needs one administrator approval, so it is off until you press the button in Settings, Safety, Sandbox and folders. See [Administrator prompts](admin-prompts-and-install.md).

## The first reply takes a long time

An idle model may have been unloaded by its engine, or the computer sharing it may wake it on demand. The first answer after a quiet spell can take a few minutes. Trigami says so in the chat. Later replies are quick. If it never answers, see "The model is not responding".

## A run stops with "returned HTTP 500" or "sent no reply"

Trigami shows the engine's own words, so read the message first:

- **"chat template refused the order of the messages" / "roles must alternate"** (Mistral and Devstral models on llama.cpp). Trigami now sends the messages in a stricter order automatically and remembers it for the session. If you still see it, the model's template has another rule; start llama.cpp with `--jinja` and without a custom `--chat-template`.
- **"sent no reply within N s"**. The engine took longer than the timeout to start answering. The usual cause is a model that no longer fits in graphics memory: a context that is too large pushes part of the model into system memory, which can be five times slower (a 24B model went from 27 to 5.6 tokens per second). Lower the engine's context (llama.cpp `-c`, Ollama `num_ctx`) until the model fits, or pick a smaller model. **Find a model for this PC** suggests the largest context that fits. You can also raise the timeout on the model entry.
- **"no VRAM is left" / "out of memory"**. Another program (or another engine) is using the graphics card. Stop it, or use a smaller context.
- **"could not connect"**. The engine is not running, or the address or port in the model entry is wrong.

## "Failed to fetch" in the browser

The page could not reach the Trigami program that serves it. Open the app again from the address Trigami printed when it started (it includes the `?t=` part), not from a saved tab. If Trigami runs on another computer, that computer may be off, asleep, or its firewall may be blocking the port.

## It loops or stalls

If the activity log shows the same step again and again, or the plan does not move:

- Cancel the run (Esc) and send a smaller, clearer task.
- A stuck run goes through its help steps (web search, then the fallback model) for each new problem. It stops only after two full rounds on the same failing output with nothing changing, and then asks you a specific question. A run whose task states a number it cannot reach (such as at least 98% pass) ends as "Not finished" with the score, not as done. If the project's own tests still fail when the run says it is done, Trigami sends the run back to fix them first; if it cannot, the first line says what was met and what was not. Answer it, or type "continue".
- A small model may do better with tool mode `text` (Models, Edit).
- If the conversation is very long, set the context window on the model entry so older steps are summarized automatically.
- Open Advanced and read the Live work panel or the Activity screen. Warnings there say what Trigami tried.

## A tool was denied, and why

Every denied or confirmed action says why, in the approval card or in the chat:

- **Outside the allowed folders.** Add the folder on the project's page (Extra folders it may use) or move the files into the project.
- **A protected place.** Trigami's own settings and credential folders are never allowed.
- **The command is not on the allowlist.** Approve it once, or change Commands under Settings, Safety.
- **You did not answer in time.** No answer counts as no. Run the task again and answer sooner.
- **Blocked by the sandbox.** Allow it once or turn the sandbox off in Safety. The command may already have partly run.

## A run stopped because it ran out of steps

A run stops after a set number of steps and then picks itself up again if its plan is not finished. The number is **Most steps per run** in Settings, Advanced, Runs (150 by default). When a run or a long job shows real progress, such as a test that passes or a file that really changes, Trigami can raise its limit for that run or job only. That is **Let big jobs grow** in the same place: Off, Up to the ceiling (the default) or No ceiling. A run that repeats the same failing command is not raised. Cancel it (Esc) and send a smaller, clearer task, or read [Worker mode](worker-mode.md) for the limits that apply to jobs started by another program.

## The assistant never asked the stronger model for help

Check **Models > Fallback model**: a model must be chosen, the trigger you expect (**When my model is stuck**, **When my model is not sure**, **When my model is down or unreachable**) must be on, and **Hand-offs per day** must not be 0. The chat shows a warning if a hand-off failed. See [The fallback model](fallback-model.md).

## Another program cannot use Trigami as a worker

"Trigami's worker is turned off": switch on **Allow other AI tools to use Trigami** in Settings, Connections. "Has not allowed the caller": tick that program under **Tools I allow**. "Busy": a task is already running. Full list: [Worker mode](worker-mode.md).

## A picture is not understood

If your main model cannot see pictures and no vision model is set up, Trigami shows a card instead of failing. Add a vision model as described in [Pictures, vision models and the camera](pictures-and-models.md). Eyes says plainly when the model you picked cannot see; see [Eyes](eyes.md).

## The browser will not open a page

- At the Off level the assistant asks once per session; at Look only it cannot click or fill in forms. Check Settings, Safety, Web, Web browsing.
- A run stops opening pages after **Most pages per run** (30 by default).
- With your own Edge or Chrome profile, close that browser first. A profile cannot be shared while in use.
- At a bot check Trigami stops and tells you; it never solves CAPTCHAs.

More: [Web browsing](web-browsing.md).

## A tool server will not start

The card on Settings, Connections shows the real reason. "Not found" usually means Node.js or uv is missing; use the card's install button. See [Tool servers (MCP)](mcp-tool-servers.md).

## Lessons or skills are waiting for my OK

Open **Wisdom**. The first tab, **Waiting for your OK**, lists everything that needs you. Nothing waiting is used until you approve it. See [Skills and Wisdom](skills-and-wisdom.md).

## The red banner is showing

Something is set to skip questions: Braveheart, a profile, or an automatic yes. The banner lists what. Turn those off in Settings, Safety to make it go away.

## The page says unauthorized

Open the app from its own window or from the link it printed. The link carries a one-time code that this launch needs.

## "The program files changed since they were last recorded"

At each start Trigami compares its own program files with a record it made for the same build. Installing a new build is not a change. The warning appears only when files differ within the same build. If you changed them yourself, delete `integrity.json` in the Trigami settings folder and start again. If you did not, treat the computer as suspect and check what ran on it.

## Windows says "Windows protected your PC"

Windows has no reputation for a new file yet. Compare the SHA-256 of the file you downloaded with the one published beside the download. If they match, choose **More info**, then **Run anyway**.

## Where are the logs and settings?

In `%USERPROFILE%\.trigami` (set `TRIGAMI_HOME` to move it): settings, chats, the audit log (`audit.jsonl`), and your model list. Uninstalling asks whether to keep them. Your project folders are never touched.

## Still stuck

Search the Help (Ctrl+K), then open an issue on the project page with your Trigami build number (Settings, About), your Windows version, the engine and model, and what you did. Remove private text first. You can also email support@trigami.dev. For a security problem, follow SECURITY.md instead.
