# Getting started with Trigami

Ten minutes from install to a first task that works. You need a Windows PC, an internet connection for the downloads, and about 10 GB of free disk for a small model (more for a big one).

Trigami is the assistant. It does not contain a model. A **model** is the AI itself, and an **engine** is the program that runs it on your computer. You pick one engine and one model, tell Trigami where they are, and give it a task. Everything it does stays inside a project folder you choose, and it asks before it does anything risky.

## The path

1. Install Trigami and open it from the Start menu.
2. Press **Find a model for this PC**. Trigami reads your hardware (nothing is started or sent anywhere) and shows which engine suits it and which models fit.
3. Install that engine and download a model (the section for your engine below has the exact clicks). Trigami shows the copyable steps; it never downloads for you.
4. Back in Trigami, press **Register this model**, then **Check that it answers**. A green light and "qwen3 answers" means it works.
5. Press **Fill in a first task** and then **Send**.

The welcome window is a checklist of these steps. If you closed it, press Ctrl+K and type "setup checklist", or look at the empty chat: the list stays there until every step is done and your first task has finished.

## 1. Install and look around

Run `Trigami-Setup-<version>.exe` (per user, no administrator prompt). Open **Trigami**. The sidebar shows Chat and Projects, and a button below them opens Machines, Models, Activity and Wisdom. The gear at the bottom is Settings, the question mark is Help, and the colored dot shows whether your model is reachable. **Ctrl+K** searches screens, settings and help from anywhere.

## 2. Pick your path

| If you... | Use | Why |
| --- | --- | --- |
| want the least work | **Ollama** or **LM Studio** | One installer, models are one command or one click away |
| have an NVIDIA RTX 50 card and 48 GB of RAM or more | **Basalt** | Built for that hardware; Find a model recommends it only when it fits |
| want the most control, or have an AMD or Intel card | **llama.cpp server** | Runs on almost anything |
| have no strong PC | **A cloud key**, or a model shared from another computer you own (Models > Use a model on another computer; Help > Sharing) | A cloud key needs nothing installed but costs money per use; a shared model uses a computer you already have |

Find a model puts its own pick at the top, with one line of reasoning. Take it unless you have a reason not to.

### Ollama

1. Download the Windows installer from ollama.com and run it. Ollama then runs in the background (look for its icon near the clock).
2. In Trigami: Models, **Find a model**, pick a model, press **What to download**. It shows a command such as `ollama pull qwen3:8b`.
3. Open **Windows Terminal** (or PowerShell), paste the command and press Enter. Wait until it says it is done. This is the long step: a few GB.
4. Back in Trigami press **Register this model** and confirm. You should see the model in the Models list.
5. Press **Check that it answers**. The first answer can take a minute while Ollama loads the model.

If you add it by hand instead (Models, Add a model): kind of server `ollama`, server address `http://127.0.0.1:11434`, model name the one you pulled (for example `qwen3:8b`).

### LM Studio

1. Download LM Studio from lmstudio.ai and install it.
2. In LM Studio search for a model, and press Download. Pick one that Trigami's list said fits.
3. Open LM Studio's **Developer** tab, load the model, and turn on **Start server**. It shows the address, normally `http://127.0.0.1:1234`.
4. In Trigami: Models, **Add a model**. Kind of server `openai`, server address `http://127.0.0.1:1234/v1`, model name as shown in LM Studio. Save.
5. Press **Check that it answers**.

### llama.cpp server

1. Download a Windows build of llama.cpp from its GitHub releases page (the CUDA build for NVIDIA, the Vulkan build for AMD or Intel). Unzip it.
2. Download a model file in GGUF format (Find a model's **What to download** gives the link and size).
3. Start the server in a terminal, in the folder you unzipped: `llama-server -m C:\models\your-model.gguf --port 8080`. Leave the window open.
4. In Trigami: Models, **Add a model**. Kind of server `openai`, server address `http://127.0.0.1:8080/v1`. Save, then **Check that it answers**.

### Basalt

Basalt needs an RTX 50-series card, a lot of RAM and WSL2 (the Linux layer in Windows). Trigami offers it only when the scan says your PC can run it. Follow the plan that **What to download** shows for the Basalt model; it lists every step, including the WSL memory setting. Then **Register this model** and check it as above.

### Your Claude or ChatGPT plan (no key needed)

Most people already pay for Claude or ChatGPT. Under Models, **Fallback model**, the first two cards use that plan:

1. **Claude (my sign-in):** press **Set up Claude**. Trigami installs Claude Code for your account if it is missing (it asks first, no administrator approval), opens Claude's sign-in page in your browser, and when you are signed in shows the terms notice once. Then it shows **Connected**.
2. **ChatGPT (my sign-in):** press **Continue with ChatGPT**, sign in in your browser, and it shows **Connected** when you come back.

Trigami never sees your password. No terminal is needed for either.

### A cloud key (Claude or OpenAI)

1. Make an API key on the provider's site (console.anthropic.com or platform.openai.com). A key is a secret: never paste it into a chat or a file you share.
2. Easiest: Models, **Fallback model**, pick the Claude (API key) or OpenAI (API key) card, paste the key and press its button. Trigami keeps the key in Windows' secure store and adds the model for you.
3. Or add it by hand: Add a model, kind of server `anthropic`, server address `https://api.anthropic.com`, name of the variable `ANTHROPIC_API_KEY`; set that variable in Windows (Settings, System, About, Advanced system settings, Environment Variables) and restart Trigami.
4. Claude calls are capped at $5.00 a month by default so a mistake cannot cost much. The card shows what you have used; you can change the cap there.

## 3. Your project folder

Trigami works only inside a project folder. A starter folder exists already (the welcome checklist names it). To use your own: Projects, **New project**, give it a name and choose the folder. Trigami can read and change files there and nowhere else, unless you add an extra folder on the project page.

## 4. Safe mode

Out of the box Trigami stays inside your project folder, asks before it replaces a file or runs anything it cannot tell is harmless, runs commands inside an operating-system sandbox, and reads public web pages only. Creating a new file inside the project does not need a question. You do not need to change anything. The one setting worth knowing is where to turn the questions off, in case you ever want that: Settings, Safety, **What it can do without asking**. Leave it alone for now.

### Browsing the web

For a simple lookup the assistant uses its web search and page fetch tools first (`web_search` and `fetch_url`). They are faster, cheaper and need no browser. It uses a real browser (your installed Microsoft Edge, else Google Chrome, running hidden) only for pages that need one, such as pages built with JavaScript.

**The level.** Settings, Safety, **Web**, **Web browsing**, "How much it may do in the browser":

- **Off** (the default): the assistant asks once per session. If you say yes, it browses at the Look only level until you close the app.
- **Look only**: open an address, read the page, follow links, scroll, go back and use a search box. It cannot click buttons, fill in forms or download anything.
- **Full**: Look only, plus click a numbered button or link, fill in and send forms, and download files.
- **Braveheart** turns the level to Full while it is on. Your own choice comes back when you turn Braveheart off.

**What always asks, at any level and even under Braveheart.** At the Full level, typing into a password field always shows you a card first. So does anything that may spend money: a form or button on a page with payment fields (card number, CVV, IBAN), or a button whose text says pay, buy, purchase, place order, checkout, subscribe, donate or confirm payment. The card says what the assistant wants to do and on which site. No setting, profile or "allow all" turns these cards into an automatic yes, and a worker task started by another AI tool is refused instead of asked.

**Downloads** (Full only). A downloaded file is saved only in the `downloads` folder of the project, under a cleaned-up file name (folders are removed from the name, and a name Trigami protects or that Windows or Python would run on its own gets an underscore in front or `.download` at the end). A file larger than 200 MB is canceled. Trigami never opens or runs a download.

**The page cap.** The browser stops opening pages after 30 in one run. Change it under Web browsing, "Most pages per run" (1 to 500).

**Which browser profile.** Each project chooses (Projects, the project, **Browser profile**), and the project's page shows it as "Browser: ...":

- **Trigami's own profile** (the default): a fresh, empty profile kept in Trigami's own folder and thrown away afterward. Nothing is signed in, there are no cookies, and no saved passwords.
- **My own Edge profile** or **My own Chrome profile**: the assistant uses your real browser profile, the one you are signed in with. Choosing it asks you to confirm. If that browser is open, the assistant tells you to close it first (it cannot share a profile that is in use). Trigami never copies the profile and never reads its saved passwords. A task started by another AI tool in worker mode always uses Trigami's own profile.

> **Warning about your own profile.** With your own profile the assistant can see and act in every site you are signed in to, such as your email, bank or work accounts. A web page can also hide text meant to trick the assistant (this is called prompt injection). Use your own profile only for a project you trust, and keep anything sensitive in a separate browser profile that you do not choose here. Password and payment cards still ask you every time, but the safest setting is Trigami's own profile.

## 5. Your first task

Press **Fill in a first task** on the checklist (or type your own) and press **Send**. For the suggested task you should see:

1. A plan appear ("make hello.txt", "list the folder").
2. `hello.txt` created in your project folder. (A new file inside the project needs no question; replacing one does.)
3. A short answer listing the folder, with `hello.txt` in it. If a card asks to approve a command, read the exact command on it and press **Allow** (or Y), or **Deny** (N).

If the plan does not move or the model answers in a strange way, a smaller or newer model usually fixes it. See Troubleshooting in Help.

## 6. Your first long project

A task is good for a few files. A bigger goal goes better as a **job**: Trigami splits it into milestones, works on one at a time, checks each one, and saves the project with git after each good one.

1. In the chat type `/job` and the goal in plain words, for example: `/job a small command-line note-taker in Python with commands to add, list and delete notes, and tests`.
2. A plan appears: a list of milestones, each with a check that must pass (for example "the tests run"). By default your own model writes the plan, so nothing leaves your computer.
3. Trigami works the first milestone. If the check passes, it saves the work as a git commit named after the milestone. If it fails, it undoes the work and tries again with a note about what went wrong, up to three times.
4. To look at every milestone before the next one starts, turn on Settings, Safety, the closed **Advanced** fold, Long jobs, **Pause between milestones**. The job then stops, shows what changed, and waits. Type **continue**, or type a note for the next milestone ("use argparse, not click").
5. **Stop** halts the job; **Resume** carries on from the last good commit. A job starts with room for 12 milestones, 800 steps and 8 hours, and each milestone that passes adds 200 steps and 60 minutes (up to 3,000 steps and 24 hours), so a big project is not cut off while it is making progress. Settings, Advanced, Runs, **Let big jobs grow** turns this off or removes the top. Details: docs/guide/jobs-and-milestones.md and docs/guide/step-limits.md.

The project folder gets a hidden `.trigami` folder with the plan and notes, and the assistant keeps throwaway files in a hidden `.scratch` folder (early versions used `.trigami\scratch`, which is left as it was). Trigami makes the folder a git repository if it is not one (git must be installed).

Programs such as Python, Git and Node usually live outside your project. Trigami lists their folders under Settings > Safety > Tools the sandbox may read; the sandbox may read and run them but never change them.

## When something does not work

- The dot in the sidebar is gray or red: Models, press the model's **Test** button and read the message. The usual cause is that the engine is not running.
- The first reply is very slow: the engine is loading the model. The first answer after the model has been idle can take a few minutes while it loads; Trigami says so in the chat.
- The model loops or ignores the task: try a different model, or cancel (Esc) and give a smaller task.
- Help (F1) has a Troubleshooting page, and Ctrl+K finds any setting by name.

## Where to go next

Help pages in the app (F1) cover each feature in a page: safety, using a model on another computer, using Trigami from your phone, tool servers, web search, memory between chats, and working as a helper for Claude Code or Codex. The design record is `DESIGN.md`.
