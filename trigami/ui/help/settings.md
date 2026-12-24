# Settings at a glance

Open Settings with the gear at the bottom of the sidebar, or press Ctrl+,. On the Quick settings page, expand **Advanced** and choose **All settings** to see the tabs below. Press **Ctrl+K** and type a word (theme, sandbox, steps, phone) to jump to any setting. Every control has one plain sentence under it. Most people change nothing here.

| Tab | What is in it |
| --- | --- |
| **General** | Theme and text size, Local answer previews, how long the model may think, **Always show live work** (opens Trigami in the Advanced view), and **Launch when I sign in**. |
| **Safety** | **Braveheart**, **What it can do without asking** (How careful should it be?, Commands it runs, the automatic yes switches), **Web** (Reading the web, Sending data to websites, Web browsing), **Sandbox and folders** (the command sandbox, the network block, tools the sandbox may read), and a closed **Advanced** fold (Reaching this PC and your network, Private mode, Long jobs). |
| **Phone and alerts** | **Open on your phone** (the QR code), then **Alerts**: in Trigami, web push to a phone or browser, ntfy, Telegram (set up the bot and its alerts in one panel) and email. Each has a Test button. |
| **Connections** | Optional links, none connected until you turn them on: **Use my own browser** (the Trigami extension, Pro), tool servers (MCP), Trigami as a worker for Claude or Codex, and **Extensions** (add-ons that bring tools or color themes; install only ones you trust). |
| **Wisdom and memory** | **Wisdom** (Use Wisdom, Let Trigami approve its own lessons, Lessons to keep, Allow approving lessons from other devices, Draft skills), then **Memory notes** (the short notes Trigami keeps between chats, with **Edit all notes as plain text** folded away), then **Pictures** and trusted cameras. |
| **Advanced** | Expert settings in three folds. **Runs**: most steps per run, **Let big jobs grow** (On or Off: when a run or job shows real progress, such as checks passing or files changing, its step limit goes up for that run or job only; On is the default, and on your own models, local or on your network, it has no step ceiling, while paid and hosted models top out at 1,000 model calls for a chat run, 150 steps for a job run and 3,000 steps and 24 hours for a job; Off never raises a limit), when long runs are trimmed, how long a question waits, who plans long jobs. **Installing tools and logs**: who new tools are installed for, the optional admin helper, and **Keep full logs** (off by default): when on, Trigami keeps, in full and only on this computer, what it asked the fallback model and the answers, the instruction and reply of a step hand-off, every web search with its results and every address it fetched. **View full log** shows them; **Empty the full log** deletes them. The log can contain code and file contents. Keys and tokens are still hidden. **Usage prices and tuning details** hold the price estimates and the tuning numbers. The defaults suit almost everyone. |
| **About** | The version and build number, Open help, and your **License**. |

Models, Projects and Machines have their own screens in the sidebar, because you use them more often than Settings.

## Local answer previews

1. Open **Settings > General > Appearance and startup > Look and feel**. Turn on **Local answer previews**. You can also press Ctrl+K and search for Local answer previews.
2. Start a new chat and type **0.1 + 0.2**. Look for **0.3** above the message box. Try **Convert 1 ft to mm** or **Which model is selected?** The model name tells you which model Send will use. It can still be asleep.
3. Choose **Copy** for just the answer. The browser calculates the preview without submitting your draft. **Send** always sends your original message to the selected model.
4. In an existing chat, use Ctrl+K for a separate lookup. Choose its result to copy it. Chat follow-ups and drafts with attachments use the normal Send path.

The switch starts off. Once saved, it stays on across restarts and applies to every browser and phone using this Trigami dashboard. Only the setting is shared. A different Trigami installation has its own setting. If you enabled previews in 2.1.2, turn them on once here after upgrading. Refresh any tabs left open during the upgrade.

Trigami delays model preloading for possible lookups, so a first reply after Send can take longer. Reasoning level is separate. Models without a configurable reasoning level can still show previews.

## What skips a question

Everything that skips a question normally asked of you is under **What it can do without asking** (the automatic yes switches: run commands, read files, change or delete files, fetch web pages) and the **Braveheart** card at the top, which allows everything except the restriction lines you keep. A red banner shows across the app while any of them is on. The safe choice is to leave them all off. The Safety page explains each one.

## Where the settings are stored

Safety settings are saved per project, so a careful setting for one folder does not follow you into another. Everything else is saved once for you. Nothing here is ever changed by the model.
