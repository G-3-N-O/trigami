# Safety settings and Braveheart

Trigami lets an AI model run commands and change files on your computer. These pages explain how it keeps that under control, and how to loosen it on purpose.

## The idea

- The assistant works inside **one project folder** you choose, plus any extra folders you add.
- A **permission gate** decides every action. Harmless things run by themselves; anything else asks you first. If you do not answer, the answer is no.
- The rules live in the program, not in the prompt, and the model cannot change them.
- Everything is written to an **audit log** (Activity screen).

## Allowed folders

On a project's page, **Extra folders it may use** lists more folders the assistant may use. Each is either **rw** (read and write) or **ro** (read only). You are asked to confirm, and the change applies on the next run. A few places are always off limits, such as Trigami's own settings and your credential folders.

## Profiles

- **Safe** (the default). Stays inside the project folder. Runs only plainly harmless commands by itself. Creates new files in the project without asking, and asks before it replaces a file, runs any other command, or fetches from a risky place.
  - **The project rule.** A command runs without asking when every path it names is inside the project and it only runs the project's own files or its tests (for example `python app.py`, `python -m unittest`, `pytest`). It runs inside the command sandbox with its network blocked. Anything that names a path outside the project, reaches the network, or changes system settings still asks.
  - **Protected files.** Some files are run later by your own tools (`.git` hooks, editor folders such as `.vscode`, Python start-up files, virtual environments, `.env` files and similar). A command that runs without asking cannot change them. If one appears anyway, Trigami moves it to `.trigami/quarantine/` and tells you.
- **Trusted machine.** Stops asking for every tool and allows the whole computer except protected places. Use it only on a computer where you accept the risk.

## The switches

**Settings > Safety** is five rows that open in place, in this order: **What it can do without asking**, **Other devices**, **Web**, **Sandbox and folders** and **Braveheart (allow all)**. Each row shows its current state when it is closed. A closed fold, **More: private mode, long jobs**, sits below them. Two more sections follow at the bottom: **Saved logins** (see [Saved logins](saved-logins.md)) and **Computer control** (see [Computer control](desktop-control.md)).

**Other devices** holds **Trust devices on my home network** (see [Trusted home devices](trusted-home-devices.md)).

| Setting | Choices |
| --- | --- |
| Commands it runs | Allowlist (harmless commands run, others ask), Ask every time, Allow all |
| Reading the web | Public pages only, Ask every time, Allow all |
| Sending data to websites | Never, Ask every time, Allow |
| Reaching this PC and your network | Ask every time, Allow |
| Web browsing | Off (asks once per session), Look only, Full |

When any switch skips a question, a red banner stays across the top of the app so you cannot forget.

## The command sandbox

On Windows the operating system itself confines the commands the assistant runs, including scripts it writes and test runs. It is on by default. A confined command can write only to your project folders and a private temp folder, and cannot read your SSH keys, browser profiles or existing `.env` files. Blocking the network for those commands needs one administrator approval, once (see [Administrator prompts](admin-prompts-and-install.md)). On Linux it needs bubblewrap. On a Mac it is not built yet, so shell commands ask each time.

When something is blocked you see "Blocked by the sandbox", and you can allow it once or turn the sandbox off in Safety.

## Approval cards

A card shows exactly what the assistant wants to do and why it is asking. For file writes you see the changes line by line. Press **Y** to allow or **N** to deny. Two extras on most cards: **Don't ask again about this kind of action in this chat** and **Stop asking in this chat**. Both are forgotten when you start a new chat. A card waits ten minutes; no answer means no. To give yourself longer, raise **Seconds before a question counts as no** under **Settings > Advanced**.

Some cards are **locked**. One rule covers all of them: **Don't ask again**, **Stop asking in this chat**, a remembered answer and the per-tool auto-allow list never answer a locked card, so each one still waits for you. Answering a locked card with "don't ask again" ticked approves that one card and remembers nothing. Locked cards include: sending, replying, posting or sharing in Microsoft 365; saving a file to Microsoft 365 (the trusted-machine profile allows this one without a card, except after the assistant has read something from outside) or into a shared folder; using the system's credential store; anything that names Trigami's own files; a password, a payment, a post or a form in your own browser; opening a Word, Excel or PowerPoint file with Office; installing a toolchain; an administrator prompt; a saved login; desktop control; and a hand-off to a paid cloud model. Braveheart is the one exception: it can answer a locked card, according to its restriction lines (see the Braveheart section below). The phone-only cards (turning another device on, trusting a device) and the Microsoft 365 send card are never answered by Braveheart either.

**After the assistant reads something from outside.** Mail, Teams messages, OneDrive and SharePoint files, a downloaded file, a web page, search results and documents can carry instructions written by someone else. Once a task has read any of them, Trigami asks before anything that could send your data out: fetching a site you did not name in your request, fetching an address with more than about 64 characters after the site name, a very long web search (over about 200 characters), a command that names a web address or a network program (such as curl; this one is a best-effort check on the command's text, so the command sandbox stays the real limit), a tool-server (MCP) tool, a command on another machine, any request that sends data (POST and the like) and any upload to Microsoft 365 or a shared folder. Fetching a site you named, with a short address, or a page on this computer itself (such as a local test server), does not ask, so ordinary research is not interrupted at every step. The cards for fetches and searches, for commands, and for tool-server tools are not locked, and each has its own **Don't ask again**, so turning off one never turns off another. The card for sending data or uploading is locked. Reading a page in your own browser, or the screen, turns on the stricter browser rule instead, where every way out asks and the card is locked.

## Private mode

For projects with sensitive material. When a step is handed to a cloud fallback model (Claude or ChatGPT), only a short, scrubbed question leaves your computer, and you see the exact text first, every time. Paths, emails, addresses, keys, project names and your own list of private words become `[redacted]`. The scrubber catches patterns, not meaning, which is why the card you approve cannot be turned off.

## Braveheart

**Braveheart means "allow all."** Turn it on and Trigami stops asking you about most things. Under it, a list of **restriction lines** lets you decide, one line at a time, what still needs a question or stays blocked. So you can allow all, then restrict line by line.

With Braveheart on, the assistant can run commands, change files and send data out without asking, as you. A confused or misled model can do damage quickly, and a web page or file it reads can steer it. Use Braveheart only in a folder you can afford to lose, on a computer you can afford to lose, and turn it off when you are done.

### The restriction lines

The lines are in **Settings > Safety > Braveheart**, in four groups. A group can be opened or closed, and shows a count such as "2 of 3 restricted", "All allowed" or "All restricted". The switch on a group header turns all of its lines on or off. Trigami remembers which groups you left open on this device. A group opens by itself when one of its protections is off.

There are two kinds of line.

- **Ask lines.** **On** means Trigami shows the card and waits for you (see "If nobody answers a card" below). **Off** means the action is allowed at once, with no card.
- **Protection lines.** **On** means the action is blocked. **Off** means it is allowed. Every time a line that is off lets something through, the activity record says which line was off.

**This computer**
- **Ask before installing software.** Java, SDKs and language runtimes.
- **Ask before Trigami's administrator actions.** The administrator helper and the administrator card. Windows' own prompt still needs a person.
- **Ask before controlling the desktop.** Computer control cards.
- **Ask before opening an outside Office file in Office.** A file that is not from a trusted folder.

**Browser and sign-ins**
- **Ask before posting, sending, deleting or downloading in a browser (Trigami's browser and your own).** This also covers sending out what the assistant has just read from a page, and, after it has read something from outside (mail, Teams, files, a web page or search results), fetching unnamed sites, network commands, tool-server calls and uploads.
- **Ask before using a saved login.** On: each login's own setting applies as before, and a login card is never approved by the wait. Off: Braveheart may use any saved login without asking.

**Other machines and models**
- **Ask before risky actions on other machines (restart, password commands, deleting folders, .env files).**
- **Ask before sending text to a paid model (fallback and private mode).** The daily limit and the monthly dollar cap always hold.

**Trigami's own protections**
- **Protect Trigami's own settings, spending limits and activity record.** Turning this off lets a run change every switch on this page, the spending limits and the activity record. This line is what keeps a run from changing these switches.
- **Protect Trigami's program files.** Blocks writing into Trigami's own program folders.
- **Block commands that wipe a drive, and very large writes.** Blocks commands such as formatting a drive or deleting a whole drive, your home folder or a folder above it, and any single file write over about 1 MB.

### The defaults

- **A fresh install:** every ask line is off (allow all) and the three protection lines are on.
- **An install upgraded from an early version that asked before Braveheart's lines existed:** the ask lines are on, except "Ask before risky actions on other machines", which is off. That keeps each card working as it did before. If you had **Approve installs too** on, the install line starts off. The three protection lines start on.

Two buttons sit above the groups.

- **Allow all** turns every line off, protections included, after one warning: "Trigami can then change its own settings, spending limits and activity record, and run commands that wipe a drive."
- **Restore the defaults** puts back the fresh defaults: every ask line off, the three protection lines on.

Turning a protection line off (alone or with a group switch) shows the same warning. While Braveheart is off, the list is grayed out with "Braveheart is off: Trigami asks as usual." Nothing about normal mode changes. Your lines are kept when Braveheart goes off.

### What the protections are, and are not

The three protections are checks on what a command or a file path says. They are not a sandbox. A run that builds a path while it runs (for example by joining pieces of text into a folder name), or any run once **Protect Trigami's own settings** is off, can get around them.

### What happens with every protection off

With all three protection lines off, a run can change its own settings, spending limits and activity record, rewrite Trigami's program files, and run commands that wipe a drive. Leave them on unless you have a reason.

### If nobody answers a card

Below the lines, **If nobody answers a card** has two choices:

- **Approve after 60 seconds** (the default; you can set 10 to 600 seconds). A card whose ask line is on shows a countdown, "Approved in 0:42 if nobody answers (Braveheart)". Allow and Deny still work. The audit log marks these as "braveheart-wait".
- **Refuse after 10 minutes.** The card waits as long as it always did, and no answer means no.

This applies on upgraded installs too: a card whose line is on is approved after 60 seconds if nobody answers, unless you choose **Refuse after 10 minutes**, which brings back the old behavior.

One exception: a saved-login card is never approved by the wait. If nobody answers, the answer is no.

### Who can change them

Only a person at this computer's own screen can turn Braveheart on or change the lines. The phone console can turn Braveheart off but not on. Changing a line, the wait, **Allow all** and **Restore the defaults** are refused from a phone or another device. **Turning Braveheart on is now screen-only too**, so the phone console can no longer turn it on. It can still turn it off, from anywhere. A run cannot change these switches while "Protect Trigami's own settings" is on.

### What is outside Braveheart

Braveheart does not answer these:

- **Windows' own administrator prompt.** A person still has to answer it.
- **Bot checks on websites.** Trigami does not get past them.
- **The Update now button.** It works only at the computer's own screen.
- **Phone-only device approvals**, such as turning on a remote machine or approving lessons from a device that is not at the computer.
- **The "Just me" install setting.** A machine-wide install stays refused.
- **The Saved logins master switch** (Settings > Safety > Saved logins). It must be on for any login to be used, and a login is only typed into its own site.

Two other things hold under Braveheart: a tool that does not exist is refused, and files that hold project state are changed only with the decide tool.

### Braveheart and saved logins

The line **Ask before using a saved login** decides this. With the line on, saved logins work exactly as before: **Use saved logins in Braveheart runs**, **Use when nobody is watching**, each login's own level and the "may also post, send, delete and download when nobody is watching" tick all still apply, and a login card is never approved by the wait. With the line off, Braveheart may use any saved login without asking. Every fill is still written to the vault's activity record. Read [Saved logins](saved-logins.md) first: with Braveheart the command sandbox is off, so a command the assistant runs could read your saved passwords straight out of Windows.

### The paid fallback keeps its limits

Sending text to a paid model can be allowed without a card, but the daily limit and the monthly dollar cap always hold. In private mode the text is sent as shown, unedited.

### Ask before installing software

This line replaces the old **Approve installs too** checkbox. If you had that on, the line starts off after you upgrade. Turn the line off to let Trigami install Java, SDKs and language runtimes without asking, so a build such as an Android app can run unattended. A Windows administrator prompt still asks you.

### How to turn it on and off

1. **In the app:** **Settings > Safety**, open **Braveheart**, press **Turn Braveheart on**, and confirm **Turn it on**. This works only at this computer's own screen. To turn it off press **Turn Braveheart off**; that works from anywhere.
2. **In the terminal view:** `/braveheart on` and `/braveheart off`.
3. **From the command line:** `trigami --braveheart` (or `trigami tui --braveheart`).
4. **In the settings file:** add `braveheart = true` to `config.toml` in your Trigami folder (`%USERPROFILE%\.trigami`). Remove the line to turn it off.

While it is on, a red **Braveheart** badge shows at the top of the window. If any protection line is off, a red **PROTECTIONS OFF** banner names the lines on every screen and at the start of every run. It applies the moment you press the button; there is no Save. Turning it off brings your own settings back. Everything is still written to the audit log.

**When Trigami restarts.** Turned on in the app, Braveheart stays on after a restart or an update, and Trigami tells you at the start: "Braveheart is on from your last session." Turn it off under **Settings > Safety** if you do not want that. In the terminal view it ends when you close it. The settings-file line and the `--braveheart` flag keep it on every time you start that way.

**Worker mode.** Turning it on with the button does not change tasks that another AI tool hands over in worker mode. Those still follow your saved safety settings.

### Should I use it?

Use it for an unattended long job inside a disposable virtual machine or a throwaway folder on a spare computer. Do not use it on the computer that holds your only copy of anything, and do not use it while browsing with your own browser profile.

## Keys and tokens

Trigami stores only the **name** of the environment variable that holds a key. Keys you paste in the app go into your operating system's secret store. Never put a key into a file you share. Commands the assistant runs see only a short list of harmless environment variables.

## What the gate is not

The gate is not a sandbox against a command **you approve**. An approved command runs with your full user rights. Read the card before you answer yes.

## Network machines

1. Open **Machines > Network machines**. Add the other computer by name or IP address. Use Easy setup or supply an existing SSH login.
2. Choose **Selected folders** to limit file tools to the folders you list. An empty list disables those tools. **Whole computer** lets file tools reach drives and folders available to the login, including personal files. Credential stores and Windows network share paths stay blocked. Switching back restores the folder list.
3. Choose an access level. **Read only** lets file tools list, search and read. With Whole computer it also blocks commands and jobs. With Selected folders, command approvals still apply. **Read and write** allows changes and commands. Folder limits apply only to file tools. **Administrator** requires an administrator login. A switch cannot grant operating system rights or remove rights the login already has.
4. Choose **Test**, compare the SSH fingerprint with the one on the other computer and accept only a match. Turn the connection on. After expanding access, check the scope and turn it on again. Check the computer, scope and access level on phone approvals.

Administrator checks the Windows session token or the relevant group on Mac or Linux. A password may still be required for sudo. Use a separate restricted login when you need fewer privileges.
