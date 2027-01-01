# Safety

## How to turn on Braveheart (allow all, with restriction lines)

Braveheart means "allow all": Trigami stops asking about most things and runs commands as you, with the command sandbox off. A short list of **restriction lines** in Settings, Safety, Braveheart lets you keep the questions or blocks you want, one line at a time. With Braveheart on, a malicious web page or file could get the assistant to read or change anything on this computer that a line does not hold back. Turning Braveheart on, and every change to a line, works only at this computer's own screen. Pick one way to turn it on:

1. **In the app window:** Settings, then Safety, open the last row, "Braveheart (allow all)", press "Turn Braveheart on" and confirm the warning. Only at this computer's own screen.
2. **In the terminal screen (TUI):** type `/braveheart on` in the chat box. Type `/braveheart off` to turn it off.
3. **From the command line:** start with `trigami --braveheart` (or `trigami tui --braveheart`, or `trigami gui` and use step 1).
4. **In the settings file:** add the line `braveheart = true` to `config.toml` in your Trigami folder (`~/.trigami` unless you changed it). Remove the line to turn it off.

**The restriction lines.** There are eleven, in four groups: This computer, Browser and sign-ins, Other machines and models, and Trigami's own protections. An **ask line** that is on shows the card and waits; off means allowed at once. A **protection line** that is on blocks the action; off allows it. A fresh turn-on has every ask line off and the three protections on (settings, program files, wiping a drive or very large writes). On an upgrade from before 1.20.0 the ask lines match what 1.19.0 did. Turning protections off shows a warning first. The full list is in the Braveheart section below.

**If nobody answers.** A card whose ask line is on is, by default, approved after 60 seconds if nobody answers (you can set 10 to 600 seconds, or choose refusing after 10 minutes). This applies on upgraded installs too; "Refuse after 10 minutes" brings back the old behavior. A saved-login card is never approved this way. The phone console can turn Braveheart off but not on.

**Just me installs stay refused.** While Settings, Advanced, Install new tools for is Just me, Trigami refuses commands that install machine-wide (msiexec, .msi files, winget without --scope user, Chocolatey, run as administrator), even in Braveheart, and tells the model to use portable or per-user installs instead.

**Installs.** The line "Ask before installing software" replaces the old "Approve installs too" switch. Turn it off to let a build install toolchains (Java, the Android SDK, language runtimes) unattended. A Windows administrator prompt still needs a person.

**Honest limits.** The three protections are checks on what a command or file path says, not a sandbox: a run that builds a path while it runs, or any run once "Protect Trigami's own settings" is off, can get around them. With every line off, a run can change its own settings, spending limits and activity record, rewrite Trigami's program files and run commands that wipe a drive. Braveheart does not answer Windows' own administrator prompt, bot checks on websites, the Update now button, or approvals that only a phone can give (turning on a remote machine, approving lessons from another device).

While it is on, a red BRAVEHEART badge shows in the header (app) or the status line (terminal), and a red PROTECTIONS OFF line names any protection you turned off. Turning it off brings your own settings back. Everything is still written to the activity log. Network machines you added keep their own settings.

The assistant can only use the folders you allow, and it asks before anything risky. Safety settings only ever make it ask less if you say so. The model's own output can never change them.

## Allowed folders

A project's page (Projects, then the project) shows its folder, and under "Extra folders it may use" any more folders the assistant may use. Each one is either:

- **rw** (read and write): it can look at files and change them.
- **ro** (read only): it can look but not touch.

Add a folder from the folder browser, choose read and write or read only, then save. You are asked to confirm, and the change applies on the next run. A few places are always off limits, such as this app's own settings and your credential folders.

## Profiles

- **Safe** (the default): stays inside your project folder, runs only plainly harmless commands by itself, creates new files in the project without asking, and asks before it replaces a file, runs any other command, or fetches from risky places.

  **The project rule (Safe):** a command runs without asking when every path it names is inside the project folder and it only runs the project's own files or its tests (for example `python app.py`, `python -m unittest`, `pytest`, a `cd` into a project folder first). Anything that names a path outside the project, reaches the network, or changes system settings still asks; the project's own code runs inside the command sandbox with its network blocked, so while the sandbox is off, or its network is allowed or not set up yet, these commands ask too. A file the assistant created in this task (or an earlier step of the same job) may be rewritten without asking; a file that was already there still asks. The rule also covers plain text piped into the project's own program (`"3 * (1+2)" | python calc.py`, `echo 2+2 | python calc.py`, but not text read from a file; a list such as `"1+1","2*3" | python calc.py` or `@("1+1","2*3") | python calc.py` works too, and so do `$env:PYTHONPATH = "."` before a run and a variable that holds only quoted text; `python -c "..."` runs short inline code, but only with a Python that is inside the project, and never code that starts programs, reaches the network or deletes files) and deleting one file the assistant made in this task (`Remove-Item scratch.txt`; no wildcards, folders or files that were already there).

  **What stays protected from commands that run without asking.** Some files in a project are run later by your own tools, outside the sandbox. A command the project rule (or a job's own check) runs without asking cannot change, rename or delete these, and on Windows it cannot add a new folder at the top of the project: the `.git` folder (hooks and git settings), `.gitattributes` and `.gitmodules`, editor folders (`.vscode`, `.idea`, `.devcontainer`, `.fleet`, `.zed`) and `*.code-workspace` files, Python start-up files (`sitecustomize.py`, `usercustomize.py`, `*.pth`, `*._pth`), every virtual environment (a folder with `pyvenv.cfg`) and embedded Python in the project, `.envrc`, `.env`, `.npmrc`, `.yarnrc`, `.yarnrc.yml`, `.pnpmfile.cjs`, `.pre-commit-config.yaml`, `.hg`, and Trigami's own `.trigami` folder. If such a command creates one of these names anyway (a `.git` or `.vscode` folder further down, a new `sitecustomize.py`), Trigami moves it to `.trigami/quarantine/` when the command ends and says so. A command you approve with a click runs as before. Trigami's own git (job checkpoints, the task review) also refuses a project whose git settings name a program to run. Not covered: test files and other project code, which your tools run when you run the project's tests yourself.
- **Trusted machine**: stops asking for every tool and allows the whole computer except the protected places. Use it only on a computer where you accept the risk.

## The switches

Each of these is under Settings, Safety, and applies on the next run. The Safety tab is five short rows. Each opens in place and shows its current state when closed: **What it can do without asking** (how careful, commands, and every switch that skips a question; "Safe: asks before anything risky"), **Other devices** ("Home network trusted" or "Home network not trusted"), **Web** (reading the web, sending data, reaching your network, Web browsing and bot checks; "Reads public pages, sends nothing"), **Sandbox and folders** ("On", shown in coral when something needs attention, such as network blocking not set up), and **Braveheart** last. A closed **More** fold below holds private mode and long jobs. A row with a change you have not saved stays open until you press Save.

| Setting | Choices |
| --- | --- |
| Commands it runs | Allowlist (harmless commands run, others ask), Ask every time, Allow all |
| Reading the web | Public pages only, Ask every time, Allow all. This also governs web search: the assistant can search DuckDuckGo (or Keenable, when DuckDuckGo turns the search away) and read a result page, under the same rule |
| Sending data to websites | Never, Ask every time, Allow |
| Reaching this PC and your network | Ask every time, Allow |
| Ask before commands that change folders | Off (default) or on. Extra caution when a command changes into another folder and the project allows the whole machine. |
| Don't ask me before it can... | Per tool: run shell commands, read files, change or delete files, fetch web pages (under What it can do without asking) |
| Web browsing | Off (asks once per session), Look only, Full. See Browsing the web below |

When any of these skips a question, a red banner stays across the top of the app so you cannot forget.

## Trust devices on my home network

Settings, Safety, **Other devices**, **Trust devices on my home network** is off by default. The row also has buttons to **Phone and alerts** and **Wisdom and memory**, the places this switch unlocks. When it is on, a browser on your home network that has your private Trigami link can do what you can do at this computer, except for a short list that always stays at this computer's own screen: turning this switch on, accepting or deleting what the tamper check (tripwire) found, installing the admin helper, showing the private alert address, anything that opens a way in from outside your home network (the phone link and pairing a phone, Telegram tasks, remote machines and their passwords, letting outside devices approve lessons), pointing a saved key, password or tool server secret at a new address, and anything that widens how saved logins are used or deletes them all. Reading is limited too: a home device sees a page's data only where Trigami says it may. Leave it off if other people use your network or your link may have been shared. It can only be turned on at this computer; it can be turned off from anywhere. Requests that come through a proxy, a VPN or Tailscale, or from outside your home network, never count as home.

## Browsing the web

For a simple lookup the assistant uses its web search and page fetch tools first (`web_search` and `fetch_url`). They are faster, cheaper and need no browser. It uses a real browser (your installed Microsoft Edge, else Google Chrome, running hidden) only for pages that need one, such as pages built with JavaScript.

**The level.** Settings, Safety, **Web**, **Web browsing**, "How much it may do in the browser":

- **Off** (the default): the assistant asks once per session. If you say yes, it browses at the Look only level until you close the app.
- **Look only**: open an address, read the page, follow links, scroll, go back and use a search box. It cannot click buttons, fill in forms or download anything.
- **Full**: Look only, plus click a numbered button or link, fill in and send forms, and download files.
- **Braveheart** turns the level to Full while it is on. Your own choice comes back when you turn Braveheart off.

**What always asks, at any level.** Under Braveheart these cards follow the line "Ask before posting, sending, deleting or downloading in a browser": on, the card shows and waits; off, it is allowed at once. At the Full level, typing into a password field always shows you a card first. So does anything that may spend money: a form or button on a page with payment fields (card number, CVV, IBAN), or a button whose text says pay, buy, purchase, place order, checkout, subscribe, donate or confirm payment. The card says what the assistant wants to do and on which site. No setting, profile or "allow all" turns these cards into an automatic yes, and a worker task started by another AI tool is refused instead of asked. The same holds for a **model hand-off where the fallback model sees your conversation or does a step itself** (rule `fallback.step`): under Braveheart it follows the line "Ask before sending text to a paid model". Choosing "Do it automatically" in the Fallback panel is your own explicit choice and skips this card.

**Downloads** (Full only). A downloaded file is saved only in the `downloads` folder of the project, under a cleaned-up file name (folders are removed from the name, and a name Trigami protects or that Windows or Python would run on its own gets an underscore in front or `.download` at the end). A file larger than 200 MB is canceled. Trigami never opens or runs a download.

**The page cap.** The browser stops opening pages after 30 in one run. Change it under Web browsing, "Most pages per run" (1 to 500).

**Which browser profile.** Each project chooses (Projects, the project, **Browser profile**), and the project's page shows it as "Browser: ...":

- **Trigami's own profile** (the default): a fresh, empty profile kept in Trigami's own folder and thrown away afterward. Nothing is signed in, there are no cookies, and no saved passwords.
- **My own Edge profile** or **My own Chrome profile**: the assistant uses your real browser profile, the one you are signed in with. Choosing it asks you to confirm. If that browser is open, the assistant tells you to close it first (it cannot share a profile that is in use). Trigami never copies the profile and never reads its saved passwords. A task started by another AI tool in worker mode always uses Trigami's own profile.

- **My browser (extension)** (Pro): the assistant browses in your normal, signed-in Edge, Chrome, Brave, Vivaldi or Opera through the Trigami extension, in its own Trigami window and only on sites you allow there. Posting, sending, publishing, deleting, signing in, changing an account and anything that may spend money always ask (a locked question that no setting or Braveheart skips), and the assistant never types a password itself (a login you saved can be filled for you when you turn that on; see Saved logins). See **Browse in your own browser (the Trigami extension)**.

> **Warning about your own profile.** With your own profile the assistant can see and act in every site you are signed in to, such as your email, bank or work accounts. A web page can also hide text meant to trick the assistant (this is called prompt injection). Use your own profile only for a project you trust, and keep anything sensitive in a separate browser profile that you do not choose here. Password and payment cards still ask you every time, but the safest setting is Trigami's own profile.

## Command sandbox

The command sandbox (Settings, Safety, "Command sandbox", or `/sandbox on|off` in the terminal screen, or `sandbox = "off"` in the settings file) makes the operating system itself confine shell commands, including scripts the assistant writes and test runs. It is **on** by default.

- **On Windows**, a confined command can write only to your project folders and a private temp folder, and cannot read your SSH keys, browser profiles or `.env` files that already exist in the project. It runs on a desktop of its own, so it cannot see or type into your windows, and it cannot read the memory of Trigami itself. Each project gets its own pass, so one project's folders mean nothing to another's commands. The folder access is given back a minute and a half after the last command, when Trigami closes, and (after a crash) the next time it starts. System folders and installed programs still work.
- **Windows: does not work inside the sandbox:** a Node program cannot start another program and read what it prints, so `node --test` stops with `spawn EPERM`. `node file.test.js` runs one test file. Python programs can do this.
- **Windows: not covered:** your Windows registry settings (readable), folders that every Windows user can read, other programs you have running, the assistant's own file and web tools (those follow the rules above), and tool servers.
- **On Linux** the sandbox needs bubblewrap (`sudo apt install bubblewrap`). Commands see the system read-only, an empty home folder (your SSH keys and settings are hidden), and your project folders. With "Block network for sandboxed commands" on (the default), commands have no network at all. If bubblewrap is missing or cannot start, shell commands are blocked and you are asked each time; turn the sandbox off in Safety to run them normally.
- **On Mac** the sandbox is not built yet. With the sandbox on, shell commands are blocked and you are asked each time; turn the sandbox off in Safety to run them normally.
- **Block network for sandboxed commands** (Settings, Safety, or `/sandbox network block|allow` in the terminal screen, or `sandbox_network = "allow"` in the settings file; default **block** while the sandbox is on) keeps commands the assistant runs from reaching the internet or other computers. It is separate from "Reading the web", which governs the assistant's own web tool. Braveheart turns it off together with the sandbox. On Linux it is free. **On Windows it needs one administrator approval the first time** (Safety shows a button, or type `/sandbox network setup`; the terminal command `trigami sandbox-network install` does the same): Trigami then adds Windows Filtering Platform filters that match only commands run inside the sandbox. They do not touch your Windows Firewall rules, Remote Desktop or any other program, and a leftover filter can only ever affect a sandboxed command. Turn the switch off and use "Remove the network block from this PC" (or `trigami sandbox-network remove`, and run it before uninstalling Trigami) to take them away. Until it is set up, the Safety screen says plainly that the network is not blocked. **Windows: still open with the block on:** this PC's own services (127.0.0.1), and Windows helpers that act for a command, namely name lookups (DNS) and ping, so a determined command could leak a little data through them. Mac: not available yet.
- **Tools the sandbox may read** (Settings, Safety): Programs such as Python, Git and Node usually live outside your project. Trigami lists their folders under Settings > Safety > Tools the sandbox may read; the sandbox may read and run them but never change them. Trigami finds the common ones once, and the first time a command runs a program by its full path (for example `"C:/Program Files/Python312/python.exe"`) from a safe folder, that folder is added to the list. Commands may then run programs from these folders, and the sandbox may read them, but never change them; every other folder in the command is still checked as usual. Folders in your user profile, credential folders, network folders and Trigami's own folders are never added. Folders are added by themselves only below Program Files or your AppData\Local\Programs folder, and never a folder that holds one of your projects. Remove a folder with Remove (it stays removed, and the sandbox loses its access at once), add one with Add folder, or press Find tools again. Each automatic addition is written to the activity log. With the sandbox off, `python -m pip install` can still write into the folder of that Python itself, as before; with the sandbox on it cannot.
- **When something is blocked** you see "Blocked by the sandbox: the command tried to use ...". You can allow it once (it runs without the sandbox this time) or turn the sandbox off in Safety. The command may already have partly run.
- **Off** runs commands as you, with full access, like before. That is a fully supported choice; a red banner reminds you while it is on.

## Approval cards

When the assistant needs your yes, a card shows exactly what it wants to do and why it is asking. For file writes you see the changes line by line. The card names the rule behind the question and links to the setting that controls it. Press Y to allow or N to deny. If you do not answer before the countdown ends, the answer is no.

## Private mode

Private mode is for projects with sensitive material. When a step is handed to the fallback model (Claude or ChatGPT), only a short, scrubbed question leaves this computer, and you see the exact text first, every time.

Turn it on under Settings, Safety, More, Private mode (one switch per project), or type `/private on` in the terminal screen, or start with `trigami --private` for one run. To make it the default for every project, put `private_mode = true` in `config.toml`. Add customer names and codenames to the Private words box (one per line, or `private_words = ["Acme"]` in the settings file); they are always hidden.

**What leaves:** one question of at most 600 characters, with a fixed one-line instruction, and nothing else. When your model is stuck, Trigami asks your local model to write that question in general terms. When your model uses Ask for help, its own question is used. Either way the text is scrubbed first: file paths, email addresses, IP addresses, web addresses, anything that looks like a key or token, the project and folder names, this computer's name and every word on your list become `[redacted]`.

**What never leaves:** the chat, your files, tool output, the project name, folder paths, and the conversation history.

**The card cannot be turned off.** "Do it automatically" in the Fallback panel is ignored while private mode is on. The card shows the text that will be sent, a line such as "Scrubbed: 1 path, 2 private words", and the buttons Approve, Edit and No. Edit lets you change the text; it is scrubbed again before it goes. "Don't ask again for this chat" skips the card for the rest of that chat only; it ends when you start another chat or change the private mode switch.

**The honest limit:** the scrubber catches patterns and the words on your list. It cannot understand plain words ("the Hendersons owe us money" with no word list entry gets through). The card is what catches those, which is why it cannot be turned off. If your main model is down, nothing is sent, because the local model cannot write the question. Picking Claude or ChatGPT by hand as your main model sends the whole chat, as it always does; private mode only covers hand-offs from a local model. In the terminal screen the card shows the text but has no Edit button.

Every private hand-off is written to the audit log with the categories that were scrubbed and the number of characters sent, never the text, and it shows a small "private" chip on the Activity page.

## Braveheart

Braveheart is described at the top of this page. It allows everything except the **restriction lines** you keep, and the command sandbox is off. The lines are in Settings, Safety, Braveheart, in four collapsible groups that show a count such as "2 of 3 restricted". Only a person at this computer's own screen can turn Braveheart on or change a line; a phone or other device can only turn it off.

**Ask lines** (on: the card is shown and waits; off: allowed at once)
- This computer: installing software; Trigami's administrator actions; controlling the desktop; opening an outside Office file in Office.
- Browser and sign-ins: posting, sending, deleting or downloading in a browser (Trigami's and your own), including sending out what was just read; using a saved login.
- Other machines and models: risky actions on other machines (restart, password commands, deleting folders, .env files); sending text to a paid model (fallback and private mode). The daily limit and the monthly dollar cap always hold.

**Protection lines** (on: blocked; off: allowed, and the activity record names the line)
- Protect Trigami's own settings, spending limits and activity record. Turning it off lets a run change every switch on that page, the spending limits and the activity record.
- Protect Trigami's program files.
- Block commands that wipe a drive, and very large writes (over about 1 MB for one file).

**Defaults.** A fresh turn-on: every ask line off, the three protections on. An upgrade: the ask lines match how the earlier version asked, and the protections are on. **Allow all** turns every line off after one warning; **Restore the defaults** puts the fresh defaults back. While Braveheart is off the list is grayed out and your lines are kept.

**If nobody answers a card.** Approve after 60 seconds (default; 10 to 600), or refuse after 10 minutes. Allow and Deny still work, and the card shows "Approved in 0:42 if nobody answers (Braveheart)". A saved-login card is never approved by the wait.

**What Braveheart does not answer.** Windows' own administrator prompt, bot checks on websites, the Update now button, phone-only device approvals, the "Just me" install setting, and the Saved logins master switch. A tool that does not exist is still refused, and files that hold project state are changed only with the decide tool.

The assistant's `edit_file` tool (changes part of an existing file) is checked exactly like `write_file`: wherever `write_file` is refused or asks, `edit_file` is refused or asks the same way, and switching `write_file` off switches `edit_file` off.

It is never saved by the Safety screen, and turning it off puts your own settings back. In the app and the terminal screen it ends when you close them; a `braveheart = true` line in `config.toml` or the `--braveheart` flag keeps it on every time you start that way.

The risks are real. With the protections off, a run can change this app's own settings, spending limits and activity record, and run commands that wipe a drive. Even with them on, everything else the assistant decides to try runs as you: deleting files in your folders, running programs, sending data out over your network, and using any key in your environment. Use it in a folder you can afford to lose, on a machine you can afford to lose, and turn it off when you are done.

## Fewer questions

Every approval card has two extra choices besides Allow and Deny. **Don't ask again about this kind of action in this chat** answers yes to that one rule for the rest of the chat (the rule name is on the card). **Stop asking in this chat** answers yes to every question in this chat that is not locked, after one confirmation. Neither ever answers a **locked** card: it says "Locked: this question always needs your answer" and waits for you every time. Answering a locked card approves that one card and remembers nothing. Locked cards include installs, administrator prompts, sensitive browser steps, sending out what was read, uploads after the assistant read mail, files or a page, saving to Microsoft 365 or a shared folder, the system's credential store, anything that names Trigami's own files, risky actions on another machine (such as a reboot or a command that reads credentials), saved logins, model hand-offs that share your conversation, computer control, turning another machine on, and approving lessons from another device. Braveheart answers most of these through its restriction lines; turning on a remote machine and approving lessons from another device are phone-only and stay outside it. Both choices are forgotten when you start a new chat, and nothing is saved to your settings. A card waits ten minutes for you; no answer still means no.

**After the assistant reads something from outside** (mail, Teams, OneDrive or SharePoint files, a downloaded file, a web page, search results or a document), it asks before anything that could send your data out: fetching a site you did not name in your request, an address with more than about 64 characters after the site name, a very long web search (over about 200 characters), a command that reaches the network, a tool-server tool, a command on another machine, and any upload or request that sends data. Fetching a site you named, with a short address, or a page on this computer itself (such as a local test server), does not ask. The upload card is locked; the others each have their own "Don't ask again".

**Braveheart means allow all, with restriction lines.** When it is on, a question is answered yes at once unless its restriction line is on (then the card waits, and is approved after 60 seconds if nobody answers, by default). This holds on this computer and on your network machines (a machine's own deny rules and read-only folders still hold). Turning Braveheart on while a run is going takes effect at once, but only at this computer's own screen. In the app window, Braveheart and your lines come back after a restart or an update, and the page tells you "Braveheart is on from your last session" so you can turn it off. The terminal screen does not bring it back: it starts with Braveheart off unless you start it with `--braveheart`.

## Network machines

1. Open **Machines > Network machines**. Add the other computer by name or IP address. Use Easy setup or supply an existing SSH login.
2. Choose **Selected folders** to limit file tools to the folders you list. An empty list disables those tools. **Whole computer** lets file tools reach drives and folders available to the login, including personal files. Credential stores and Windows network share paths stay blocked. Switching back restores the folder list.
3. Choose an access level. **Read only** lets file tools list, search and read. With Whole computer it also blocks commands and jobs. With Selected folders, command approvals still apply. **Read and write** allows changes and commands. Folder limits apply only to file tools. **Administrator** requires an administrator login. A switch cannot grant operating system rights or remove rights the login already has.
4. Choose **Test**, compare the SSH fingerprint with the one on the other computer and accept only a match. Turn the connection on. After expanding access, check the scope and turn it on again. Check the computer, scope and access level on phone approvals.

**A project on another machine.** If a project's real files are on another computer, open the project, choose that machine under **Works on** and type the full folder path there. Tasks in the project then work on that machine only, and the copy on this computer is left alone. Tools from extensions and tool servers are not covered by this: they can still work on this computer. If the machine is off, the task does not start and tells you what to do. Trigami does not run the tests again by itself at the end there and has no undo for those files; the card at the end says so. Multi-step jobs work only in projects on this computer. In Private mode, and with a model in the cloud, the assistant is not told the folder, so name it in your message. If you change **Works on** while a task runs, the task does not continue by itself. The setting gives no extra rights: the machine's own access level, folders and questions still decide.

The assistant's `remote_edit_file` tool changes part of a file on another computer. It is checked exactly like `remote_write_file`, and its approval card shows the old text and the new text. The new version is uploaded beside the file and copied over it on that computer, so a connection lost during the upload leaves the file as it was. A save that has begun is finished even after Stop. If the connection drops at the moment of the copy, Trigami tells you that the file may have changed and where the new version is. Older SSH versions (before OpenSSH 9.0) and `.env` files are written directly instead; if that is cut short, the file may be damaged, and Trigami says so.

The assistant can look at a picture on another computer, for example a camera frame. It needs a model that can see pictures, or a vision model. The same folder limits apply. The picture goes to the model once and is not kept in the chat; for a vision model a smaller copy is saved in the project's `.trigami/pages` folder. In Private mode, and with a model in the cloud, no picture is shown.

Administrator checks the Windows session token or the relevant group on Mac or Linux. A password may still be required for sudo. Use a separate restricted login when you need fewer privileges.
