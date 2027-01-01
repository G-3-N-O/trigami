# Changelog

Trigami's version number is shared by every way it is delivered, and the build number counts every build handed out. This changelog is written in plain words for people who use the app. Earlier internal development builds are summarized under 1.3.0, because they were never released to the public as separate versions.

## 2.4.0 build 127 (2026-12-31)

### Build with a team
- A new item in the + menu, "Build with a team": up to three models on your own hardware take turns on one job. One drafts a proposal, one gives its opinion on it, one builds, and one checks the finished work. The same model may be picked more than once. An optional extra model gives a third opinion on the plan and checks the finished work a second time.
- It is off unless you pick it for a project. It is only for very long or hard projects that one model struggles with, and it takes longer than one model, because each switch can add up to about two minutes.
- A problem the check names is fixed only when Trigami itself sees its small test fail. A team job asks by the same rules as a plain job, and a longer job has more steps that can ask. What would need your yes in the planning and checking turns is declined instead.
- From a terminal: `trigami job start "the goal" --model BUILDER --plan-with PLANNER --check-with CHECKER`, and `--extra NAME` for the extra model.

### Jobs
- Every job, also with one model, runs its steps' tests once more at the end and says which one does not pass. These runs ask nothing; a test that would need your yes is not run and is named.
- The planner is told how long a step's test may be and gets three tries instead of two.
- A step's test that Windows PowerShell cannot read no longer ends the job. The work is kept and the planner is asked for another test.
- After a step is undone and tried again, the job can still edit the files it made itself.
- A link or folder link in the project that leads outside it is left out of saving and undo. If Git already tracks files behind it, the job does not run and says which folder. Files you changed are copied aside before a resumed job puts the project back.

### Windows sandbox
- Python tests that use temporary folders work. Before, they could fail or never end.
- A Python program can read what another program it starts prints. Node programs still cannot in the sandbox.

### Safety
- Fewer false alarms: quoted text that is only compared or printed, such as "mean: 2.67", is no longer read as a file name in the common cases.
- The project's Git folder and editor settings folders are better protected.

## 2.3.1 build 126 (2026-12-27)

### Work on another computer
- A task no longer starts when the project's folder is not on the other computer. Trigami looks for it first, which takes about a second the first time, and tells you what to correct. Before, the model could spend minutes looking for the folder. If the other computer does not answer, the task starts as before.
- When starting a task takes longer than a moment, the Cancel button is there from the start.

### Windows administrator
- The question "Start the network dashboard as administrator?" has a new tick box, "Don't ask again on this computer". It is off until you tick it, it can only be ticked on that computer's own screen, and it counts only together with Yes. Trigami then starts as administrator after every restart and update without asking, so anyone who can sign in to the dashboard could change the whole computer. The question comes back when the Windows user, the Trigami folder or the address changes, after a No, and after you turn off Braveheart or the administrator option. Only a numeric address can be remembered, not a computer name. To undo it, choose "Ask again next time" under Settings > Safety.
- The question now shows the address and the Trigami folder it is about.

### Pictures
- When you ask what is in a picture and the model looked at it, the answer is no longer listed as "Not verified", and the model no longer spends extra steps on trying to prove it. A picture never counts as proof that code works or that a file is right.

## 2.3.0 build 125 (2026-12-26)

### Work on another computer
- A project can now be on another computer. Open the project, choose a network machine under "Works on" and give the folder there. Tasks then work on that machine only, and the copy on this computer is left alone. If the machine is off, the task does not start and tells you what to do.
- In such a project Trigami does not run the tests again by itself at the end and does not look through the changed files itself. The card at the end says so. Multi-step jobs work only in projects on this computer.
- The model can now change part of a file on another computer instead of sending the whole file again. It asks in the same cases as before, and the card shows the old and the new text. The new version is sent first and then copied over the file on that computer, so a connection lost while sending leaves the file as it was. If Trigami cannot tell how a save ended, it says so.
- The model can look at a picture on another computer, for example a frame from a camera there. It needs a model that can see pictures, or a vision model. In Private mode, or with a model in the cloud, no picture is shown.
- The model is told which computer it is on, which helps it keep two copies of the same files apart. Nothing extra is said in Private mode or to a model in the cloud.
- Work on another computer now counts like work here: a failed command there is seen as failed, a changed file as progress, and a change on another computer counts as tested only when the tests passed on that computer.
- Steps, cards and the activity log name the machine, for example "Ran a command on sandbox".

### Long jobs
- What the model learned early in a long job is kept when the conversation is shortened again and again. If a long job stops before it is done, your next message starts with what it had learned. A model in the cloud does not get these notes.

### Privacy
- When a job is stuck and Trigami searches the web for the error, it leaves out the names of your other computers, your accounts there and this computer's name.

### If you go back to an older version
- An older version forgets "Works on" the next time it saves the project list. A project that was on another computer then works on the copy on this computer.

## 2.2.3 build 124 (2026-12-25)

### Fixes
- A long job no longer stops with "the conversation no longer fits the model's memory" when the model opens several long files or logs in a row. Trigami now leaves out the middle of the longest results, the ones the model has already seen first, tells the model what is missing, and goes on.

## 2.2.2 build 123 (2026-12-24)

### Fixes
- Web search works again when DuckDuckGo turns Trigami away. It then uses a second search service, Keenable, by itself; there is nothing to set up. Your search words go to that service in that case.
- A shared model now says "Ready" only when it is really loaded, and shows "Waking the model" until then, also when a message woke it. Update both computers.
- On Windows, the model can no longer search the entire computer through Git Bash, which could crash Windows. It is told to search a named folder and goes on.

## 2.2.1 build 122 (2026-12-24)

### Checking finished work
- Fresh eyes is now on unless you choose another setting: the model looks at its finished work again from the start and may only object with a test that fails. It adds a few seconds at the end of bigger jobs. If you chose Off or Standard, that stays. You change it on the Models screen under "Check finished work".
- In JavaScript projects, fresh eyes no longer misses some mistakes in how the code reports an error.

## 2.2.0 build 121 (2026-12-24)

### Help when a local model gets stuck
- A local model that gets stuck now gets help instead of ending the job: another tool format, a web search, one short question to your fallback model, then a question to you. Your local model still does the work.
- Jobs whose checks passed in the end are no longer marked as failed. A check that still fails still counts.

### Models and sharing
- Models can have plain names in the picker, and each model keeps its own reasoning level, set next to the message box.
- Shared models: picking another model switches at once, and never in the middle of a job. The tool format is set by itself when you pair. Update both computers.

### Simpler settings
- One choice, "Check finished work" (Off, Standard, Fresh eyes), replaces three controls. The reasoning level is in one place.
- Fresh eyes: the model looks at its finished work again from the start and may only object with a test that fails. It is new, and off unless you choose it.

### If you go back to 2.1.4
- Version 2.1.4 cannot read a models file that uses a display name or the new `reasoning = "both"`.

## 2.1.4 build 120 (2026-12-22)

### Faster coding on your own models
- Coding jobs on local models finished about twice as fast as in 2.1.3 in our own tests (1.75 to 2.6 times as fast, depending on the model). Your results depend on the model, the computer and the job. Trigami keeps a local model's reasoning for the length of one run, so the engine can reuse what it has already read. If your model runs on another computer, update Trigami on both computers to get the full speedup.
- Checking now fits the job. A small change with passing tests ends sooner. Longer or harder work, and the last milestone of a big job, still gets a full review.
- If a local model server can't read the model's reply, Trigami asks again up to twice instead of stopping.

### Files and finishing
- Files on this computer keep their Windows line endings and byte order mark when Trigami rewrites them.
- If your task says that one named function calls another, Trigami checks that the code does it.
- If plan steps are still open when the tests pass, Trigami asks the model whether that work is done before the run ends.
- A finished run that is stopped for repeating itself now ends with a closing message.

## 2.1.3 build 119 (2026-12-20)

### Shared previews and clearer settings
- Save Local answer previews once for all browsers and phones on this dashboard. Choose Settings > General > Appearance and startup > Thinking. Previews start off. If you used browser previews in 2.1.2, enable them once after updating.
- Preview math, conversions and your selected model locally. Copy takes the answer. Send still asks the selected model.
- The Quick settings button stays visible above the tabs. F1 Help and the user guide now explain previews and network computer access.

## 2.1.2 build 118 (2026-12-20)

### Network machines and local previews
- Choose Selected folders or Whole computer on each SSH machine. Pick Read only, Read and write or Administrator. Existing machines keep their settings and saved folders.
- Whole computer with Read only blocks writes, shell commands and background jobs. Administrator checks the remote account when you test or turn it on. Commands use the remote account's permissions. Changing a setting does not change the account's operating system privileges.
- Phone approvals show the access level and scope. Trigami rejects stale approvals after a machine changes and switches off a connection if its administrator check fails.
- Optional local previews show exact calculations, conversions and your selected model in an empty chat or Ctrl+K. Enable them in Settings > General > Thinking. Copy takes the answer without submitting. Send still asks the model.

## 2.1.1 build 117 (2026-12-20)

### Coding and verification
- Trigami can work directly on a focused coding change and group plan updates for work it has already checked. You can still ask for a checklist.
- Final review checks the format of small JSON, CSV and TOML files and looks for assignments to JavaScript constants. A format check alone cannot verify that the contents are correct.
- Review can run up to two explicitly requested, unchanged project checks and use a short error description or numeric example for one targeted repair. It rechecks the result and warns when the same action fails twice without progress.
- If a model server rejects a malformed native reply during coding, Trigami can request a replacement once within the existing output retry budget.
- Improved Windows protection for recursive delete commands aimed at protected paths containing spaces.

## 2.1.0 build 116 (2026-12-19)

### Quick settings
- Open Settings for a compact overview with Permissions, Memory & logs, Models, General and Advanced. Search and the detailed controls are still available.
- Choose Safe, Automatic or Braveheart, or open Custom for the individual rules. Braveheart requests Windows administrator access and its standard preset retains three core protections.
- Pick Off, Basic, Detailed, Full or Custom logging on the host. Full turns on Run review, Detailed logging and Full logs. These logs can contain sensitive information.
- Save quick presets for this project in your browser. Restore access and logging separately with confirmation. Existing settings stay as you left them until you choose a change.

## 2.0.9 build 115 (2026-12-19)

### Coding checks and output recovery
- Coding tasks now review the final edits and check for stale test results after late changes. When a check finds a specific problem, Trigami can try one repair within the existing permissions and budget.
- Focused single-function requests can skip unrelated descriptions while retaining shared requirements and dependencies.
- When a supported provider reports an output limit, Trigami discards the interrupted coding response before running its tools. It can ask once for a shorter replacement and reports a persistent cutoff.
- Your model choices, Braveheart, logging and other settings stay as configured.

## 2.0.8 build 114 (2026-12-18)

### Local run review
- Turn on Track run outcomes under Settings > Advanced > Installing tools and logs. This optional feature starts off.
- Open Activity > Run review on the host computer to review repeated failures, test evidence, model changes and corrections. Confirm an outcome yourself or dismiss a false alarm.
- Filter by period, model and issue. Review data stays on this computer. Choose 7, 30 or 90 days of history, up to 500 runs, or delete records anytime.
- Detailed logging and Full logs remain separate. The new review feature does not upload examples or train a model.

## 2.0.7 build 113 (2026-12-16)

### Dashboard
- Active Windows administrator access now appears in the header as a compact Admin indicator. With Braveheart on, both statuses share one badge.
- The full-width alert still warns when a protection is off or when a restart is needed to change access.
- The Windows approval rules introduced in 2.0.6 are unchanged. Braveheart requires administrator access for new Windows GUI tasks. Elevated network startup requires approval at the host PC. For unattended standard startup, turn both Braveheart and Windows administrator access off.

## 2.0.6 build 112 (2026-12-16)

### Windows administrator access
- On Windows, Braveheart now requires administrator access for new tasks in the GUI. If you already use Braveheart, restart Trigami as administrator or turn Braveheart off to keep running with standard rights.
- Settings > Safety now has a separate Windows administrator switch. With Braveheart off, this lets you keep your normal approval rules and sandbox settings. Turning Braveheart off restores your previous choice.
- A banner reports whether Windows has granted access. New tasks wait if the app needs to restart to change privileges. Existing tasks keep their current privileges.
- For network dashboards, approve elevated startup on the host PC. Anyone authorized to use an elevated dashboard could change the whole PC. For unattended standard startup, turn both options off.

## 2.0.5 build 111 (2026-12-15)

### Why
Spend fewer steps on small coding tasks and give a clearer account of what the tests covered.

### Changes
- Group independent reads in supported text mode and reuse unchanged messages when estimating context size.
- Reject incomplete or ambiguous text-mode tool requests before taking action.
- Keep verification code separate from requested changes. Check that test results apply to the current files and the intended tests.
- Keep verification gaps visible and ask for help when the user needs to take action.

## 2.0.4 build 110 (2026-12-14)

### Why
Make lesson sharing work on its own again, as in 2.0.1.

### Changes
- **Automatic sending.** With sharing on, scrubbed eligible lessons are sent automatically in small batches within a daily limit. The review step before each batch is gone.
- **Still in your hands.** What was sent, Stop sharing and Delete what I sent remain in Settings.
- **Unchanged from 2.0.3:** the region-based default and the strict clean-run rule for shell tasks.

## 2.0.3 build 109 (2026-12-14)

### Why
Put lesson sharing back the way it worked in 2.0.1, keeping the review step added in 2.0.2.

### Changes
- **Region-based default restored.** Sharing starts on for new installations outside the EU/EEA, the UK and Switzerland, and off there and in unknown regions. The installer shows the choice again.
- **Review stays.** Scrubbed lessons are still reviewed on the host computer before they are sent.
- **Clean shell runs can be shared again.** A task that used the shell counts only when every command passed the strict check from 2.0.1. A shell call that could not be read keeps the task private.

## 2.0.2 build 108 (2026-12-14)

### Why
Follow the work live from any screen, answer simple file questions from your phone, and make lesson sharing strictly opt-in.

### Changes
- **Live dashboard.** The browser dashboard shows the current step, elapsed time, speed, context use and recent actions. Reconnecting restores the reply in progress, and past chats stay separate from the running task.
- **File questions from other devices.** Ordinary file confirmations, such as overwriting a file, can be answered from another signed-in device on your network. Shared-lesson review and Braveheart stay on the host computer.
- **Lesson sharing starts off.** QuantLink sharing starts off on every new installation, in every region. You review scrubbed lessons on the host before they are sent, and runs that used the shell or have incomplete evidence stay private.
- **Clearer run summaries.** Real file changes are listed apart from read-only checks.
- **Faster lesson selection** with large lesson libraries.
- **Account refresh fix.** A late refresh no longer replaces newer license details.

## 2.0.1 build 106 (2026-12-08)

### Why
Safer and wider lesson sharing: more of your work can help build the lessons library, and only work that can be checked is counted.

### Changes
- **More lessons can be shared, safely.** A task that ran a small Python script from your project folder, or `python -m unittest`, used to be marked unsafe to learn from. Now it counts as local only when every Python file involved passes a strict check: it uses a short list of built-in modules, reads only files inside the project, starts no programs, touches no network or remote path, and nothing about it changed while the run went on. If Trigami is unsure, the task stays private.
- **Other test runners stay private.** Runs of pytest, jest, vitest, npm/yarn/pnpm test, go, cargo, dotnet, gradle and maven tests, and Python modules such as `timeit` that run code from their arguments, no longer count as safe to learn from, because their test code cannot be checked file by file.
- **Stricter rule for what counts as local.** Build tools and linters (make, cmake, ninja, msbuild, `npm/yarn/pnpm run`, cargo, dotnet, go, gradle, maven, tsc, eslint, prettier, mypy, flake8), `python -c`, `python -m` with any module other than unittest (such as `json.tool` or `compileall`), and Python started by a path (such as `tools\python.exe`) no longer count as safe to learn from: they can run code the check never reads. Only a plain `python` or `python3` counts; the `py` launcher does not, because it follows a script's `#!` line, and a script with a `#!` line does not count either. PowerShell `( )`, `[ ]` and `@` outside quotes, and provider paths such as `function:`, `alias:` or `env:`, make a command not count. `python -m unittest` counts only in its plain form (`python -m unittest` or `python -m unittest discover`, with `-v` or `-q`), every folder of the project is checked including hidden ones and `node_modules`, and a project module counts only when it sits at the top of the project folder and its name is not also a Python or installed module. A checked script may no longer use names that start with an underscore, read a name it never defines (other than plain built-ins such as `print` or `len`), define hooks such as `__setattr__`, or use `functools.wraps`, `update_wrapper`, argparse actions or `namespace=`.
- **What no longer counts as safe to learn from.** Build tools and linters (npm, yarn or pnpm run, make, cmake, cargo build, gradle, maven, eslint, prettier, mypy), `python -c`, `python -m` modules other than unittest, programs started by a path, `py`, and PowerShell subexpressions and provider paths. `python -m unittest` counts only in its plain form, in a project whose every Python file passes the check.
- **QuantLink seed tool.** The tool that prepares a first lessons pack now follows exactly the same rule as the app's sharing, instead of an older one. A new option lets it read a copy of a lessons database made on another account; the app itself always checks every lesson's signature.

## 2.0.0 build 103 (2026-12-03)

### Why
Trigami's public launch: plans, licensing, a safer default around untrusted content, and a smoother first run.

### Changes
- **Free and Pro plans.** Pro is $49 once, includes all updates and works on up to 3 PCs. Licenses are handled through Stripe.
- **Open core.** Pro features live in a private package. A source build runs as Free.
- **Safer sends.** After Trigami reads mail, Teams, files or web pages, any send to a site you did not name asks first. Locked questions always ask.
- **First run.** Trigami finds a running Ollama or LM Studio and offers "Use it". A clear "can't reach the model" card replaces vague errors, and waking the engine shows progress.
- **Chat box.** Enter sends and Shift+Enter adds a new line. Long paths wrap. The Settings tabs no longer flash.
- **File tools.** `read_file` records only the part it showed. `edit_file` tolerates whitespace-only differences when exactly one place matches.
- **Speed.** A smaller thinking budget after a step that worked, only the tools a task needs, and fewer end-of-task checks.
- **Updates and website.** Updates fall back to GitHub Releases. The new website is trigami.dev. Source install is fixed, and Windows CI is in place.
- **PC sync (Pro).** Skills, lessons, memory facts and a short list of settings stay the same on your PCs through a folder you pick (OneDrive, Dropbox, a network share). No server, no account. Approvals, safety settings, keys and your license are never synced.
- **QuantLink sharing.** Scrubbed lessons from coding and file tasks are shared to build a lessons library that is coming to Pro. On by default (installer checkbox), off by default in the EU/EEA, UK and Switzerland, with a one-time notice before anything is sent when you skip the installer page. Turn it off or choose "Delete what I sent" in Settings > Wisdom and memory > QuantLink. The privacy page and terms explain it.
- **Pro list.** Phone console, full browsing, admin helper, model catalog updates, PC sync, and QuantLink lessons (coming).
- Questions or problems: support@trigami.dev

- Upgrade note: opening Trigami from another computer still works on Free, as in 1.22.1. Pairing a phone by QR code (the phone console) is now part of Pro: start the 14-day trial or enter a Pro key. Telegram approvals stay free.
## 1.22.1 build 101 (2026-12-02)

### Why
In the 1.22.0 test, the local model got every number right but skipped the new spreadsheet tool: the built-in "office-documents" skill still told it to write its own openpyxl code.

### Changes
- **The office-documents skill now says: use `make_spreadsheet`, `make_document` or `make_slides` first** for every new Excel, Word or PowerPoint file. Your model's own library code is only the fallback: when a tool error could not be fixed in one more try, or when the file needs something the spec cannot express (pivot tables, macros, conditional formatting, editing an existing file in place). The fallback now points at XlsxWriter, python-docx and python-pptx, with openpyxl only for changing an existing workbook.
- The one-line Office hint at the start of a document task names the three tools first.

## 1.22.0 build 100 (2026-12-02)

### Why
People ask Trigami for spreadsheets, reports and slide decks, and a small local model wrote long, fragile library code to make them, or saved a CSV and called it a spreadsheet. The files also need to land where people keep their work: OneDrive and SharePoint.

### Changes
- **New tools: `make_spreadsheet`, `make_document`, `make_slides`.** The model describes the file in a short JSON spec and Trigami builds a real Excel, Word or PowerPoint file that opens in Microsoft 365 without a repair prompt: formulas recalculated on open, real dates and number formats, native charts, creator "Trigami" and company "G3NO SYSTEMS, LLC". Mistakes in the spec come back as one plain sentence.
- **OneDrive and SharePoint folders.** Trigami finds the folders the OneDrive app already syncs and offers them as saved places. It asks before the first save into a shared SharePoint library, never replaces an existing file ("Name (2).xlsx" instead), and waits for an online-only picture to download.
- Safety rules, Braveheart and the restricted-shell rules are unchanged; the new tools are judged as file writes.

## 1.22.0 build 100, continued: Microsoft 365 mail, calendar and Teams

### Why
Trigami could already read and write OneDrive and SharePoint files. This adds the rest of the daily Microsoft 365 work: email, the calendar and Teams, as the signed-in person and with the smallest permissions each needs. It is off until you turn each area on.

### Changes
- **Outlook mail.** Search, read a message or a whole conversation (plain text; attachment names only), list folders, save a draft (new, reply or forward), and send, reply or forward. Attachments come from the workspace folder (up to 3 MB in all). A draft with attachments asks first, because it uploads your files.
- **Outlook calendar.** List events, find free time in your own calendar, create events, and change or cancel them (with invitations when people are invited).
- **Teams.** List chats, teams and channels, read recent messages and replies, and post a message or a reply. Reading channel messages needs your administrator's consent.
- **Share link and big files.** A new tool makes an organization-only link for a file in your write folder. Files over 4 MB (up to 250 MB) now upload in pieces.
- **Settings.** Settings > Connections > Microsoft 365 has Off, Read only or Full for mail, calendar and Teams. Each choice asks Microsoft for only the permissions it needs, and you sign in again when it changes.

### Safety
- **Every send, reply, forward, invitation, change or cancellation of an event with guests, Teams post and share link asks you first**, shows the full text, the recipients and the attachments, and cannot be approved by the trusted-machine profile, the auto-allow list, an "allow all" answer or a remembered answer. A reply card says where the reply really goes (including a different Reply-To address); a reply to everyone that cannot be shown in full is refused. While Braveheart is on these actions are refused instead of asked. A background worker cannot do them.
- **Mail, calendar and Teams text is labeled as other people's data** and cannot imitate Trigami's own labels. Nothing written in a message can send anything: tests make a model that obeys "forward all invoices to x@y.com" and show nothing goes out unless you say yes.
- **Nothing is ever sent twice** after a busy answer from Microsoft. There are no inbox rules, forwarding rules, auto-replies or mailbox settings in Trigami, and no tool can reach them.
- The sign-in token stays in the computer's secure store only; tokens and upload addresses are removed from logs and errors.

### Unchanged
- Braveheart's rules, its restriction lines (`bhlines.py`) and the restricted-shell rules are as before. One small addition in `ui/broker.py`: Braveheart can never answer the new Microsoft 365 send card (without it, turning Braveheart on while a send card was waiting would have approved it). Every other card behaves exactly as before.

## 1.21.3 build 88 (2026-11-21)

### Why
On the 1.21.2 test run of the same long task, the run reached both of its goals (98.8% and the 100,000-row speed test) but took 586 steps and ended flagged as failed, because four tests the model wrote in its last minutes did not pass and the run stopped there instead of fixing them. The records also showed a plan box that named the wrong step for half an hour, web searches built from that stale step, "wrap up" notes sent to a run that was given more room every time, a report step ticked with nothing built, a backup model hand-over that left out the failing command, and a phone screen with text drawn over other text.

### Changes
- **Failing end tests are fixed, not the end of the run.** When the run says it is done and the project's tests fail, Trigami sends it back with the failing command, the end of its output and the names of the failing tests, and asks it to fix the code (not delete or weaken a test). It reruns the whole tests folder, so the count is real ("4 of 19"). A pass that comes only from fewer tests, or with no code file changed, is not accepted. If the run truly cannot fix them, it ends honestly.
- **A run that ends unfinished says what was met and what was not.** The first line and the card now read like "Targets met: grade 98.8%, speed test 100,000 rows. Not finished: 4 of 19 project tests fail (transactions)." instead of a bare failure.
- **Help searches use what is failing, not the plan box.** The search words now come from the failing check: the error type and message, the failing test or function name and the source file that changed. The plan step is added only when it agrees with those. The search at the start of a plan step is gone (it fired after the work had moved on, twice in the test run). The chat line says what was searched and what was found. A pytest summary such as "4 failed, 15 passed" is no longer used as the error, and the last script that is not a throwaway patch script is the one named.
- **The plan box follows the work.** Trigami looks at which files changed lately and shows the plan step the work is on (phone line, Simple view group, checklist highlight, files line). The checkboxes stay honest: a step is never drawn as done until it is. When the work is two or more steps past the first open step, the model is asked once in a while which steps are really finished, so it ticks them. Stuck notes, searches, the backup model and the advisor name that step too.
- **No "wrap up" pressure while more room will be given.** On your own models the step limit is raised while the work goes on, so the near-limit note now says more room will come and to keep working, once per run. On a stated time limit the note says to keep working and not to write the final report yet (see NEXT_BUILD item 248 (h)). The old wrap-up wording is kept when the run really is about to end, and while the end tests are failing the run is not told to wrap up either.
- **A report step cannot be ticked before the steps before it.** Marking "Write REPORT.md" done while steps 2 to 6 are open is refused, with the open steps named and a way to fix it in one call.
- **The backup model always gets the failing command, its output and the code.** The hand-over holds the whole failing command, the last 70 lines of its output and the function that holds the error (or the last changed one), about 3,000 to 3,600 characters instead of 8,000. When no check is failing it sends the last shell command and its output. A "no help" answer is logged with a reason.
- **Phone layout fixed during long runs.** The plan sheet is capped above the message box so the status lines clear the bottom bar, the files line sits on its own row instead of over a checklist item, and on desktop the "Files: N changed, X KB" phrase no longer breaks in the middle.

### Unchanged
- Braveheart and the safety rules are exactly as before (guard, policy, broker and bhlines are byte-identical). There are no new settings.
- Paid and hosted models keep their step, daily and dollar caps.

## 1.21.2 build 87 (2026-11-21)

### Why
On the 1.21.1 test run of the same long task, the run ended "done" at its step limit with a score of 97.57% when the task said at least 98%, and it also never asked for help, because a check that exits cleanly and only prints a score never looked like a failure.

### Changes
- **A run no longer ends "done" while a number the task states is unmet.** If the task says "at least 98% pass" or "100,000 rows" and the checks the run ran show less (a score of 97.57%, a speed test of 5,000 rows), the run is sent back to fix it. A plan step is not ticked done while its stated target is short. If the score keeps rising, the run keeps going. If the score stops rising it gets help, and if it truly cannot get there it ends honestly with a first line such as "Not finished: 97.6%, target 98%" instead of "done".
- **A score that stops rising counts as stuck.** A check that exits cleanly but prints a score below its target, run three times with edits in between and no better score, now starts the help steps: Wisdom, a web search, then the fallback model. Before, only a failing exit code or a test summary counted.
- **Trigami searches the web on its own earlier.** It makes one search after the second failure of the same check, and one when a plan step names a technique, so help no longer waits for the sixth failure.
- **On your own models the step limit never ends a run by itself.** If the final answer comes at the last step with a target unmet or end checks still owed, the run gets a raise instead of skipping them. The end checks (the fresh-eyes review and the finish check) still run when the final answer comes at the last step.
- **A reply that is only too long gets another try.** A whole file in one write used to end the run after three cuts. The run now gets one more try with a higher cap and a hint to write the file in parts (write_file with append) instead.

### Unchanged
- Paid and hosted models keep their step, daily and dollar caps. A target miss at a cap ends the run as not finished, never as done.
- Braveheart and the safety rules are exactly as before. There are no new settings.

## 1.21.1 build 86 (2026-11-21)

### Why
On long jobs the local model did worse on 1.18.0 to 1.21.0 than on 1.17.1. The records of three runs of the same task showed the model and the engine settings were unchanged; two changes in how Trigami feeds the model had hurt, and the stuck handling of 1.21.0 stopped a run that was still making progress.

### Changes
- **The model keeps a steadier memory of its own work again.** Trimming old file text from the conversation is back to how 1.17.1 did it: a small trim about every dozen steps once the conversation is half full. Since 1.18.0 it waited until the conversation was full and then trimmed in bursts, which made the model lose track of code it had just written and threw away the engine's cache each time.
- **The model is no longer told to prefer edit_file.** edit_file is still there, with its view of the changed lines, and read_file can still read a line range. The model again chooses between editing and rewriting a file on its own, as on 1.17.1.
- **Help never runs out.** When a run is stuck, each new problem gets the whole help sequence again: a web search first, then the fallback model at once if the search did not help. Help that solved an earlier problem no longer uses anything up. A run stops only after going through all the help twice on the same failing output with nothing changing; it then asks you a specific question, and you can answer it or type "continue".
- **The model searches the web on its own.** The search tool now tells the model to look things up when it is unsure how something is done, before it builds an algorithm it does not know well, and when an error is not understood after one honest look, writing the question as a description of the problem. There is no limit on searches; the same question twice in one run reuses the first answer. Each search shows in the step list with its question and how many results it found.
- **Each help step shows as one line in the chat,** for example "Searched the web: nothing useful." or "Asked Claude: ...". If the fallback model's daily limit is used up, the chat says so plainly.
- **The fallback model gets what it needs:** the failing command, the end of its output and the code files the run wrote or edited (the same file rules as before; Private mode sends no file text).

### Fixes
- A long command no longer counts as "nothing has moved". The 1.21.0 test run was stopped because its own 8-minute speed test used up the 9-minute clock.
- A command that Trigami ended because it printed nothing or ran out of time is no longer searched on the web (the search used Trigami's own message). The model is told plainly what happened and to measure a smaller case first.
- Web searches no longer paste raw error output (long lists of numbers) as the question.
- A failing check that starts passing only because the test itself was edited no longer counts as progress, unless the model says why the test was wrong.
- A big test suite fixed one test at a time is no longer called stuck.
- A page opened in the middle of a run (your phone, or a second window) now shows the run so far: your task, the steps and the notices.
- Chat text no longer draws over itself on a phone after a long run.
- The files line no longer counts databases and other big data files as progress; a plain "Large file" line appears when one output file passes 1 GB. It no longer says "No changes" while a command is still running, and it refreshes during long commands.
- "Running a command" no longer stays on screen after the command has finished.

### Unchanged
- Braveheart and the safety rules are exactly as before. The daily limit and the monthly dollar cap for paid models always hold.
- The engine settings (reply length, thinking budget, temperature) were not changed and are the same as on 1.17.1.

## 1.21.0 build 85 (2026-11-21)

### Changes
- **Stuck runs get help sooner.** Before, any new edit counted as progress, so a run that kept making small edits around one failing test never looked stuck and never searched the web or asked the fallback model. Now, when the same script or command has failed 6 times in a row on the same plan step, with changes in between and no pass since, the run says so in the chat in one line and tries the help steps one at a time, one per further failure: lessons from Wisdom (when there are any), a web search on the plan step and the error, asking the fallback model with the failing output and the code (only if one is set up and allowed; otherwise it says it skipped that), a different or smaller approach for that step, then asking you. If all are spent, the run stops with an honest report. Each step shows under "Got stuck and tried". A run whose check passes now and then never triggers this, and a debug script that only prints is not counted against the failing one. After an automatic resume, the run starts with the next help step instead of repeating the same approach. The 8-minute "nothing moved" rule now measures from the last real progress inside such a loop, so edits alone no longer reset it. No new settings.
- **No step ceiling on your own models.** **Let big jobs grow** is now **On** (the default) or **Off**. On, a chat run, a job run or a job on your own model (local or on your network, not paid or metered) has no step ceiling: it keeps going while it earns more room with real progress (a check that passes after a change, or real file changes with checks run) and ends when it finishes, stops earning room, gets stuck and spends its help steps, or you press Stop. Paid and hosted models keep the old limits (1,000 model calls per chat run, 150 steps per job run, 3,000 steps and 24 hours per job) and their daily and dollar caps. A job file still holds at most 20,000 steps and 7 days. Off means limits never grow. An upgrade keeps an explicit Off; the old choices "Up to the ceiling" and "No ceiling" become On.
- **edit_file shows what changed.** After an edit, the reply shows the changed lines with line numbers (a few lines around the change, at most about 30), so the model does not need another look. `read_file` can read a line range (`start_line`, `end_line`), shown with line numbers, and `write_file` over an existing file says how many lines were added and removed.
- **Edit sizes in the step list.** Steps read "Edited game.py +10 -15" in the Simple and Detailed step lists and in the file list on the finished card.

### Fixes
- **The speed figure is no longer too high.** "Last reply N tok/s" and the run's recorded writing time now count the whole time the model is producing tokens, its thinking included, from the first token of any kind to the last. Before, thinking was counted as waiting, and the figure could read 1,241 tok/s when the engine was doing about 150. A reply too short to measure shows no new number, and impossible figures are never shown.

### Unchanged
- The safety rules and Braveheart are exactly as before. The daily limit and the monthly dollar cap for paid models always hold.
- The plan checklist (item 215) was checked on the failed run and did not lag: the model never tried to tick a step, and step 1 really was unfinished. Nothing changed.

## 1.20.0 build 84 (2026-11-20)

### Changes
- **Braveheart now means "allow all," with restriction lines under it.** In Settings > Safety > Braveheart there are eleven lines in four groups you can open and close: This computer, Browser and sign-ins, Other machines and models, and Trigami's own protections. An ask line that is on shows its card and waits. One that is off allows the action at once. The three protection lines block things when on and allow them when off. **Allow all** turns every line off after one warning, and **Restore the defaults** puts the fresh defaults back. The old **Approve installs too** box is now the line "Ask before installing software".
- **Defaults.** A fresh install allows everything except the three protections, which start on. An install upgraded from before 1.20.0 keeps every card it had (the ask lines start on), so nothing you relied on changes until you turn a line off.
- **Cards approve themselves after a wait.** Under Braveheart, a card whose ask line is on is approved after 60 seconds if nobody answers, with a countdown on the card. You can change the 60 seconds (10 to 600), or choose to refuse after 10 minutes instead. A saved-login card is never approved by the wait.
- **Turning Braveheart on works only at this computer's own screen.** The phone console can no longer turn it on, only off. Changing a line, the wait, Allow all and Restore the defaults are screen-only too.
- **A red PROTECTIONS OFF banner** shows on every screen and at the start of every run while Braveheart is on and any protection line is off, and the activity record says which line let each action through.
- **Job runs send phone alerts**, and Telegram alerts are no longer blocked by Braveheart alone.

### Fixes
- **Two gaps in the settings-folder protection are closed.** `cd .trigami;` with a semicolon, pipe or ampersand right after the folder name, and a drive-less rooted wildcard path to the settings file, no longer slip past the check.

### New
- **Newly protected under Braveheart** (the protection lines are on by default): every file in Trigami's settings folder (the activity record, the integrity file, the databases, the license and logs, not only the settings and spending files), Trigami's own program files, commands that wipe a drive (formatting, deleting a whole drive, your home folder or a folder above it), and single writes over about 1 MB.
- The help and the guide now say plainly what Braveheart answers and what stays outside it: Windows' own administrator prompt, bot checks on websites, the Update now button, phone-only device approvals, the "Just me" install setting and the saved-logins master switch.

### Unchanged
- The daily limit and the monthly dollar cap for paid models always hold. With Braveheart off, nothing changes.

## 1.19.0 build 83 (2026-11-20)

### New
- **Updates from inside Trigami.** Trigami checks trigami.dev for a newer version shortly after it starts and then once a day while it is open. When one is out, a notice says "Trigami x.y.z is available" with its release notes and three buttons: **Update now**, **Later** (hides it for a day) and **Skip this version**.
- **Update now** downloads the new installer, checks that it is exactly the file trigami.dev listed, that it is signed by G3NO SYSTEMS, LLC (Trigami's publisher), that it is a Trigami installer and that it is newer than yours, then installs it keeping all your settings and opens Trigami again. If any check fails, nothing is installed and the notice says why.
- **Only you, at this computer.** Update now works only at the computer's own screen, never from a phone or another device, never while a task is running or waiting ("Ask me again when the task ends" brings the notice back afterward), and never by itself. The model has no way to start an update.
- **Settings > About** has a **Check for updates** switch (on by default), a **Check now** button and a line saying when the last check ran and what it found. With the switch off, Trigami asks trigami.dev only when you press Check now.
- Nothing is published on trigami.dev yet, so for now the check finds nothing.

### Changes
- **A tidier Settings screen.** Settings is one centered column; tabs, choice buttons (like Theme and Layout), buttons and the small "?" help buttons now look and size the same everywhere; the text size value sits beside its slider. The Project tokens and context panels on the chat screen no longer cover the Send button.
- The Remote access help now says correctly that phone alerts arrive even when Trigami is closed on the phone (web push on an iPhone is not yet tested on a real iPhone).

### For developers
- The release build writes `dist/latest.json` for the website; `docs/PACKAGING.md` has the steps to publish an update. The lab supervisor script `packaging/lab/run-gui.ps1` pauses its restart while an update installs.

### Unchanged
- The safety rules are exactly as before. Braveheart is unchanged.
- Settings still shows the version and build (1.19.0, build 83).

## 1.18.1 build 82 (2026-11-20)

### Fixes
- **The saved-login card has the right heading.** The card that asks to fill a saved login now says "Sign in with a saved login?" It wrongly said "Windows will ask for administrator approval". Cards drawn by the admin screen now get a heading that matches what they ask.
- **Faster clicks and searches in your own browser.** With the browser extension, a click or a search that does not load a new page now returns in about 2 seconds (it waited about 26 to 38 seconds before). A click that loads a page returns when the page has loaded. The extension is now version 1.18.1 (build 82): after updating Trigami, press **Save the extension to a folder** again in Settings > Connections, then press **Reload** on the Trigami extension in your browser's extensions page.
- **Saved-login one-time codes.** Filling the same sign-in code several times within 30 seconds no longer fails on the fifth fill (a fix in how recent codes are kept out of logs).
- **Jobs started over MCP (worker mode) get matching time.** A job run that earned more steps now also gets more time: your per-run minutes times the raise, never past the job's remaining minutes. A run with no raise keeps your minutes exactly as before.
- **Those jobs now send "A job got more room".** The notice goes out on the channels you set up (ntfy, email, web push) and follows that notice's switch. Nothing else is sent from the worker.
- **Project tokens follow the project, not its name.** A renamed project keeps its total from 1.18.1 on, and two projects with the same name are counted apart. Records written before 1.18.1 have only the name, so they still count for the project that has that name now (after a rename, those older records stay with the old name).
- **A shorter files line on a phone.** The progress line shows "Files: 2 · 16.7 KB · +16.7 KB / 5 min", which saves a line. Screen readers still hear the full wording.

### Changes
- **A fuller speed summary.** For each model call the run's speed summary now records the time to the first piece of the answer, to the last word and to the end, and splits the "other" time into waiting before the first word and the tail after the last. Nothing in Basalt changed.

### For developers
- Tests clean up after themselves, and the lab's weekly cleanup removes old Trigami sandbox temp folders. Some tests were added for the items above (205).

### Unchanged
- The safety rules are exactly as before. Braveheart is unchanged.
- Settings still shows the version and build (1.18.1, build 82).

## 1.18.0 build 81 (2026-11-20)

### New
- **Project tokens.** The chat screen's bottom line now has a button such as "Project 4.2M tokens": everything the open project has used, all its chats and jobs, all time (the full number is in the tooltip). It updates when the chat screen shows, when you change project, when a run ends, and every 30 seconds while a run works. Each card on the Projects screen shows the same figure.
- **A panel for those tokens.** Click the button for "Tokens for <project>", with tabs for Today, Last 7 days and All time. It shows tokens read (of which cached), written, model calls and runs; "What they were used for" (Main work steps, Fallback help, Review pass, Finish check, Fresh-eyes check, Summaries, Skill drafting, Wisdom reviews, Job planning, Manager packets, Other); the models used, with "about $x (estimate)" for paid ones, from the prices in Settings > Advanced > Usage prices; and the top chats. "Open full usage" goes to Activity > Usage, grouped by project, for this month.
- **Live file sizes while a run works.** The progress line says, for example, "Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min)", and the same line sits under the open plan step in "Steps and details". After 3 minutes with no change on disk while the run is still working it turns amber: "No file changes for 6 min". Click it for the live list: name, size, lines, growth since the run started (or "new"), newest first, with "just changed" for 10 seconds. It looks at your project folder after each write or command (at most every 2 seconds), skips `.git`, `.scratch`, `.trigami`, `node_modules`, `__pycache__` and virtual environments, looks at no more than 5,000 files and lists up to 200.
- **A step counter.** "Step 142 of 150" starts the progress line while a chat run works. The second number is the run's current limit and changes when a run earns more room ("Step 151 of 200", with the usual note saying why). It turns the warning color in the last 2 steps before wrap-up. During a job, the job block's own "N of M steps" is used. A page opened in the middle of a run (your phone, for example) shows the step and the files at once.
- **One progress line** on the chat screen: `Step 142 of 150 · Files: ... · speed · Context 40% · Project 4.2M tokens`. It wraps on a phone (three short lines at 360 px with Text size 120%) and never runs off the side.
- **A new tool for the assistant, `edit_file`.** It changes part of an existing file: the exact old text becomes the new text (or every match with "replace all"). It says which lines changed ("Edited x: lines 40-52"), keeps the file's encoding and line endings, and fails with the nearest lines when the old text is not found, or with the match count when it is found more than once. It refuses binary files and files that do not exist (new files still use `write_file`). Before, on a long run the assistant rewrote whole files or wrote small patch scripts and one-line `python -c` replacements, and many of those failed.

### Changes
- **`edit_file` is checked exactly like `write_file`.** Wherever `write_file` is refused or asks you, `edit_file` is refused or asks the same way. Switching `write_file` off switches `edit_file` off. An existing file must have been read first, as for `write_file`. Approval cards show the whole-file change, and the content checks read the whole file as the edit would leave it, not just the new text. It is not offered to models with a context window of 8k tokens or less, to keep their prompt small. The activity record keeps the sizes of the old and new text, not the text.
- **The finished card shows the step count**, for example "in 16 s, 4 steps".
- **Fewer prompt re-reads.** Old file writes in the conversation are now shortened in bigger, rarer batches, so the model server can reuse more of what it already read: about 5% fewer re-read tokens on a 64k-token model, little change on a 32k one. Nothing the model needs at that moment is hidden, and the conversation's peak size does not rise.
- **Commands finish sooner.** Trigami now notices the moment a command ends instead of checking every 0.2 seconds, and the sandbox no longer starts about 20 permission-check programs for every command. On this PC a typical command step went from about 0.23 to 0.20 seconds (0.62 to 0.19 seconds in the sandbox). Every command still starts in a fresh PowerShell in your project folder, exactly as before; a pre-started PowerShell was tried and left out because it could not behave identically.

### Fixes
- Side calls that were never counted are now recorded: summaries of older steps, skill drafting, Wisdom reviews and job planning. They are counted from 1.18.0 on; earlier ones were not recorded.

### Unchanged
- Step limits, how a run earns more room, and the safety rules are exactly as before. Braveheart is unchanged.
- Settings still shows the version and build (1.18.0, build 81).

### Notes
- Project numbers go by the project's name. A renamed project starts fresh in these numbers, two projects with the same name share one total, and runs from the command line count under the folder name. Screen-watching (Eyes) cloud frames are not counted per project.
- Because the side calls above are now counted, the totals on Activity (local tokens and the "saved" estimate) rise a little from 1.18.0 on. Nothing about your work changed.
- New for programs that talk to the app: `GET /api/usage/projects` and `GET /api/usage/project`, plus the `progress` field in `/api/state` and the `files_live` and `step` events (see docs/GUI_API.md).
- The "other" time in the speed summary (about 2 s per call) was looked into: under 3% of it is Trigami's own work, so nothing changed in the app. A note for the engine was filed.

## 1.17.1 build 80 (2026-11-20)

### Fixes
- **Scratch work no longer trips Braveheart's settings-folder check.** The assistant's throwaway files (one-off check scripts, output dumps) now go in a hidden `.scratch` folder at the top of your project instead of `.trigami\scratch`. The old name matched Trigami's own settings folder (`~\.trigami`), so a command such as `cd .trigami\scratch\minisql; python -c "..."` was refused under Braveheart and a run could end in a loop. The tidy-up moves leftovers to `.scratch`, the end-of-run card counts files in both places, and `.scratch` is kept out of git, the checks and the step-limit evidence, like the old folder.
- A command that starts with `cd` into the project's own `.trigami\scratch` folder and then only works there (runs a script, makes folders, lists files, `python -c`) is no longer refused, so old habits and old folders still work. Anything that could reach the real settings folder is still refused, exactly as before.
- When such a command is refused, the message now tells the assistant what works: run the script by its full path without `cd`, or keep scratch work in `.scratch`.

### Unchanged
- Existing `.trigami\scratch` folders are not moved or deleted; files there still work by their path.
- Trigami's own settings folder is protected exactly as before.

### New
- **Long work gets more room when it shows real progress.** When a chat run nears its step limit, Trigami raises the limit for that run only if it has seen evidence since the last raise: a check that now passes, more tests passing, or files really changed on disk. Ticking off plan steps alone no longer counts, and a run that repeats itself (the same error over and over, or a file switched back and forth) gets no more room. A chat run can grow up to 1,000 model calls.
- **Jobs grow too.** Each job run starts at 40 steps and can earn up to 150. Each milestone that passes its check adds 200 steps and 1 hour to the job's limits, up to 3,000 steps and 24 hours. A milestone that keeps failing still stops at the usual limits (800 steps, 8 hours).
- **A new setting, "Let big jobs grow"** (Settings, Advanced, under Runs): Up to the ceiling (the default), No ceiling, or Off. A raise lasts only for that run or job; your saved limits never change.
- **You see why.** The job card shows the limits in use and says why they went up, for example "The job's limit was raised from 800 to 1000 steps and from 8 hours to 9 hours because 1 milestone is done." A notification ("A job got more room", which you can switch off in the notification settings) goes out the first time a job grows.
- **Smaller milestones.** The job planner now plans milestones of about 60 steps each.

### Unchanged
- The paid fallback model keeps its own limits; a raise never lifts them.
- Runs started by other programs through the worker connection keep the owner's step cap.

## 1.16.1 build 78 (2026-11-18)

### Fixes
- **Signing in with a saved login in your own Chrome or Edge now finishes on its own.** Before, after Trigami typed the password, pressing "Sign in" asked you again, and a scheduled run waited 10 minutes for an answer nobody could give and then stopped. Now the sign-in step Trigami just filled goes ahead when that login's setting allows it. Anything else on the page that sends a form, deletes, closes or moves money still asks you, as before.
- Screen watching no longer pauses on unrelated programs while a visible Trigami browser window is signed in.
- Trigami no longer says "Saved logins are used only on secure (https) pages." on a secure page right after your browser asked you to allow a site.
- Approval cards for web pages now say what they ask, for example "Send this sign-in form?" or "Press this on the page?", instead of always "Open this page in a browser?".
- A password box that Trigami filled now shows a row of dots, a colored outline and the tip "Filled by Trigami", so you can see it was filled. It still never shows the password or its length.

After updating, open Settings > Connections, press "Save the extension to a folder" again and press Reload on the Trigami extension in your browser. The sign-in fix in your own browser needs the updated extension.

## 1.16.0 build 77 (2026-11-18)

Built and signed, but never installed on a test PC (whether it went anywhere else is not recorded); 1.16.1 replaced it the next day.

### Changed
- **Job loops no longer stop on a question about a saved login,** because nobody is there to answer it. A login set to "Ask me once per chat" is refused in a job at once, and a job that signed in may post, send, delete or download only if that login is set to "Use without asking, even when nobody is watching" with its extra tick, and "Use saved logins when nobody is watching" is on. You get a notification naming the login when a job is refused.

### New
- **Saved logins can sign in inside your own Chrome or Edge,** through the Trigami browser extension. Turn on "Use saved logins in my own browser" in Settings > Safety > Saved logins. Trigami types the password itself; the assistant never sees it.
- **Or in a Trigami browser window you can watch** ("Show the Trigami browser window" plus "Use saved logins in a visible Trigami browser window"). Screen watching pauses on that window.
- **Each saved login has its own setting,** "How may Trigami use this login?": Ask me once per chat, Use without asking while I am here, or Use without asking, even when nobody is watching (with an extra tick if it may also post, send, delete and download).
- **Runs nobody watches can sign in with the logins you allow:** scheduled runs, job loops and worker mode, once you turn on "Use saved logins when nobody is watching". A login that is not allowed is refused at once, with one notification naming it.
- **Braveheart runs can sign in too,** behind their own switch, "Use saved logins in Braveheart runs".
- **"Unlock everything"** turns all four switches on at once after one confirmation that lists what each one risks. Every switch starts off.
- **From a phone or laptop on your home network** (with "Trust devices on my home network" on and an https address) you can add a login, replace a password, make a login ask more often, or delete one. Turning anything on stays at the computer Trigami runs on.
- Settings shows your recent sign-ins.

### Fixes
- The activity record now says which setting allowed each sign-in.
- If a site's "show password" button is pressed after Trigami typed a password, the box is emptied at once.

After updating, open Settings > Connections, press "Save the extension to a folder" again and press Reload on the Trigami extension in your browser, so it can receive sign-ins.

## 1.15.2 build 76 (2026-11-17)

### New
- **Long tasks keep going on their own.** A task that is still making progress now picks itself up automatically up to 10 times (it was 2). It still stops after two automatic restarts in a row with no progress, and the message now says which of the two limits ended it.
- **Alerts for questions waiting on the page.** When a question waits for you (for example, before handing a step to your fallback model), you now get the "needs your OK" alert by web push, ntfy or email even when Braveheart is on. Telegram alerts under Braveheart are unchanged.
- **Settings is easier to read and use:** one button size everywhere, proper labeled fields, the same on/off switch throughout, even spacing, slightly smaller text, and the Save button right under the settings it saves.
- **Copy buttons in Settings** for things you carry somewhere else: the Microsoft sign-in address (also a link) and code, your ntfy topic and address, phone pairing links and codes, folder paths and commands.

### Fixes
- With Braveheart on, running a helper script from the task's scratch folder after changing into a project folder is no longer blocked when the command shows its output through Out-String, Select-Object or Select-String, sends it to a file, or names more than one scratch file. Commands that could reach Trigami's own settings folder are still blocked.
- The assistant is now told the full path of its scratch folder, so its scripts are found after it changes folders, and a "file not found" for a scratch file says where the folder really is.
- A hand-over question nobody answered now says so plainly ("Nobody answered the question on the page in time, so nothing was sent ...") and tells you how to let Trigami send without asking. Such a question no longer stops Trigami from asking once more later in the task.
- Lessons on the Live work screen now read "Remembered from an earlier task: ...", so an old lesson no longer looks like something that just failed.
- More secrets are hidden in logs and cards (a password on the line after its name, PyPI tokens, saved machine passwords), and hidden characters are removed from card text.
- The list of files a run made stays under its answer after you reload the page, and its download links still work after you switch projects. Large downloads are sent in pieces instead of all at once.
- More VPN programs (Cisco AnyConnect, GlobalProtect, Fortinet, Pulse/Ivanti) are recognized, so their connections are not mistaken for your home network.
- More endless loops in commands are caught early (a count such as "25 so far", or the same pages read over and over).
- The assistant is told up front to add the later parts of a long file with append, so a file is not replaced by its last part.

## 1.15.1 build 75 (2026-11-17)

### New
- **Longer tasks by default.** "Most steps per run" now starts at 150 instead of 40. If you never changed it, you get 150 after the update; a number you picked yourself is kept (except 40, the old default, which becomes 150).
- **Better help from your fallback model.** When Trigami asks it for help with a file, it now includes the text of that file (only files the task already read in your project, with secrets removed, never in Private mode). When help is set to ask first, the card shows exactly what will be sent; when it is set to automatic, it is sent without asking.

### Fixes
- A long task that keeps changing files or gets a failing check to pass is no longer reported as "stuck" just because no plan step was ticked. It still stops after its two automatic resumes.
- A task is no longer stopped as stalled when the model changed a file back to an earlier version.
- An answer from the fallback model that says it cannot see the file no longer counts as help, and does not use up the help Trigami may ask for in a run.
- When the model replaces an existing code file with a much shorter one that drops its imports or classes, it is warned right away.
- The note about machines that run commands without asking is shown as a plain note, not a warning, and says where to change it.
- "Used a lesson" lines end at a whole word with "..." instead of being cut mid-word.

## 1.15.0 build 74 (2026-11-17)

### New
- **Finish check.** Before Trigami says a coding task is done, it lists what you asked for and checks each point against tests or command output from that run. Points without proof get one short round of fixing; anything still unproven is listed under "Not verified" in the answer. On by default; switch it off in Settings > Help before giving up.
- **Weak tests are called out.** When you ask for numbers (counts, totals, averages and the like) and the new tests only check that pages load, Trigami asks for a test with known data and exact expected values.
- **Second look by another model** (off by default). Sends your request, the checklist and the changed files, with secrets removed, to your fallback model for one more look. It always asks first and never runs in Private mode.

### Fixes
- Running a helper script from the project's own scratch folder after changing into a project folder is no longer blocked as touching Trigami's settings.
- A blocked step now says why, not just "Blocked".
- The model is told exactly what to do after writing a placeholder instead of a file's content, and a slip it recovers from shows in amber, not red.
- The reply speed no longer shows impossible figures like "4145 tok/s"; when the engine's timing does not add up, Trigami shows "about N tok/s" from its own clock.
- The test count on a step line uses the test runner's summary, not the first number it sees.
- Plan steps in the side panel wrap in full instead of being cut off.
- The "not answering" banner names the computer from the first page load.
- About shows the correct release date.

## 1.14.1 build 73 (2026-11-17)

### New
- **"Trust devices on my home network" now covers almost everything.** With the switch on, a browser on your home network that has your private Trigami link can do what you can do at the computer: Office and Microsoft 365 settings, tools (MCP), schedules, computer control and saved-login settings, the reference shelf and more. Answering approval cards for computer control and saved logins still needs the computer. A short list still needs the computer's own screen: turning this switch on, the admin helper, showing saved secrets or sending them to a new address, and anything that opens access from outside your home network (remote access, the phone bot, Telegram). The switch is still off until you turn it on.
- **Files a task made** are listed under the answer with their full path and a Download link (Open for PDFs and pictures). A new Files button lists the project's files, newest first.
- **The page tells you when Trigami stops answering** ("Trigami on <computer> is not answering. Trying again..."), keeps what you typed, and reconnects by itself.
- The shelf is now called the "reference shelf (saved manuals and pages)", with a one-line explanation.

### Fixes
- Refusals no longer tell you to sit at the computer for things the home-network switch covers; the ones that still need the computer say what they are and why.
- The web page's process now writes every exit to its log, so an unexpected stop leaves a trace.
- The chat entry box has even spacing, and the skill page buttons have room around them.
- Fewer console windows flash on the desktop while Trigami runs helper programs.

## 1.14.0 build 72 (2026-11-16)

This release also carries the fixes made for 1.13.2, which was never handed out.

### New
- **Trigami can look at documents.** It draws the pages of a PDF, Word, Excel or PowerPoint file as pictures so the model can see what the document really looks like and fix what is wrong. PDFs are drawn by Trigami itself. Word, Excel and PowerPoint files are first turned into a PDF with Microsoft Office, or LibreOffice if Office is not installed; with neither, the model gets the document's text and a note on what to install.
- **When Trigami asks before opening an Office file** with Office or LibreOffice: it does not ask for a file the assistant made itself in the current task (and that has not changed since), or for a file inside a folder you list under Settings, Safety, "Open with Office without asking". It asks every time for any other Word, Excel or PowerPoint file. Under Braveheart, the setting "Office files under Braveheart" decides: "Open all" (the default), "Open only files that pass the safety check" (others show only their text), or "Always ask". In every case macros stay off, links and outside data are not updated when a file opens, and old-format files (.doc, .xls, .ppt) from elsewhere are only read as text. The trusted folders and the Braveheart choice can only be changed by you in Settings, not by the assistant.
- **Screenshots go straight to a model that can see them** when desktop control is on and the model runs on your own computers. Cloud models still never receive them.
- **A first built-in skill, "office-documents,"** when Microsoft Office or LibreOffice is installed: how to make and edit Word, Excel and PDF files, how to use Office safely from scripts, how to clean up a document without losing anything, and to finish by looking at the pages. Built-in skills are read-only and listed apart from your own skills.
- **Microsoft 365** (off until you sign in): connect Trigami to OneDrive and SharePoint in Settings with your own app registration. The model can see who is signed in, list, search and download files, and read and write Excel ranges and tables. It can upload or replace files only inside one folder you choose (or anywhere, if you switch on full write). It can never delete, move or share anything. Under the normal safety profile every write asks first. Trigami never sees your password; the sign-in is kept in Windows Credential Manager, and Disconnect removes it. Content read from Microsoft 365 goes to the model you are using, like any file the assistant reads.

### Fixes
- Python scripts that Trigami runs now show their output as it happens, so Trigami can see when a script's output keeps repeating and stop it early.
- A loop whose lines only count up while nothing else moves (for example "page 7", "page 8", with the running total stuck) is recognized as stuck and stopped after about a minute, and Trigami tells the model what kept repeating.
- Trigami no longer saves its own stop and error messages as lessons. A lesson now has to say what actually went wrong.
- The Wisdom key folder stays protected when Windows redirects app data, as it does inside packaged apps.
- Cancel now ends only the programs the canceled run started, never other work Trigami is doing at the same time.
- Tighter protection of Trigami's own files: network-share paths that point back at this computer, and Windows device-style paths, are refused, and the safety log says so.
- An extension that asks before a tool call can no longer turn one of Trigami's own always-ask questions into one that Braveheart or "Stop asking" would answer.
- Commands that write to Windows Credential Manager now always ask first.

## 1.13.2 build 71 (2026-11-16)

Not handed out: no installer was built for it, and its fixes shipped in 1.14.0.

## 1.13.1 build 70 (2026-11-16)

### Fixes
- A command that keeps printing the same things over and over is now stopped early, and Trigami tells the model what kept repeating so it can try a different approach (for example, a download script that keeps starting again from page one).
- A command can run longer than 2 minutes only when the model says why; long builds, installs and test runs still get their 10 minutes.
- Skills that clearly fit a task now load on their own at the start. A skill that only nearly fits is offered in one short line.
- After a long idle, Trigami starts loading the model as soon as a task comes in from the API or a schedule, and the status line shows "Loading the model" while it waits.
- If your Trigami folder or its lessons folder is a link to another place (a junction, symlink or synced folder), the Wisdom page now says so in plain words instead of warning that the lessons file was changed.
- Safety fixes: a failed screen-read check now counts as a screen read, screen-reading chat turns are kept out of Memory even when it is rebuilt, and the lesson text filter catches more list styles and no longer slows down on very long lines.

## 1.13.0 build 69 (2026-11-16)

### New look
- **A cleaner chat screen is now the default:** one header row, a plain sidebar, a one-line message box, and a status line with speed, context use and the next model. Steps show inside the conversation as groups you can expand, and side panels stay closed until you open them. The old layout is still under Settings > Look and feel > Layout.
- On a phone the conversation now gets most of the screen, even while a task runs.
- The Braveheart banner has a close button and stays closed until you turn Braveheart on again.

### Wisdom and skills
- Lessons now step in when they are needed: right after a command fails, and before a command a lesson is about. Matching is faster and more accurate, and lessons that keep not helping are flagged.
- New lessons apply to every project by default; you can mark one "Only this project".
- A strong skill match loads the skill's steps on its own; a weaker match is offered.
- Each run says which lessons and skills it used and what it learned, with an Approve button.

### Fixes
- The fallback model can no longer become your main model by itself. Making a sign-in or command-line model your main model asks first and names the cost.
- Opening Trigami while it is already running joins the running copy instead of starting a second one.
- Cancel now stops a run within seconds; press it again to force stop.
- The folder picker opens quickly, and you can paste a folder path instead.
- The plan checker no longer holds counting, listing or report steps, and a finished job no longer ends as Failed because of other folders' tests.
- If the fallback model fails, the chat says why in plain words.
- Questions and offers at the end of a task show as buttons, and the chat is marked as needing you.

### New, all off until you turn them on
- Scheduled and repeating tasks.
- Sending tasks from Telegram (your paired chat only).
- Saved logins: Trigami can sign in to websites for you. Passwords stay in Windows Credential Manager and are never shown to the model.
- Desktop control: Trigami can see and use your screen at this PC, with a red bar and a stop key. It never types passwords and never works while the screen is locked.
- Voice in and out, using your browser's own speech.
- Detailed logging, and "Save a problem report" (it shows the file list first and sends nothing).

### Also new
- Undo for changes a chat run made to your files.
- More model presets: OpenRouter, Gemini, Mistral, DeepSeek, Groq, LM Studio and similar.
- Project instruction files (AGENTS.md, CLAUDE.md, .cursorrules) are read as advice, and you can point to files and folders with @.
- A reference shelf for your own manuals and saved pages, searched before the web.
- Install signed skill and lesson packs from a file; they arrive waiting for your OK.
- Easier phone alert setup, with a QR code for the ntfy app.

## 1.12.3 build 68 (2026-11-15)

### Fixes
- With Braveheart on, a command that runs a script from the project's own scratch folder and then changes folder (for example to run the tests) was refused as if it touched Trigami's settings. It now runs; commands that really reach Trigami's settings folder are still refused.
- "Launch when I sign in" now recognizes a sign-in task or startup entry that starts Trigami through a script, and shows "Already set to start at sign-in" instead of Off.
- The run summary could say "(the tests did not run)" when one test command was blocked but the tests ran and passed in another command. That is fixed.

## 1.12.2 build 67 (2026-11-15)

### New
- **Trust devices on my home network** (Settings > Safety > Other devices). Off by default, and it can only be turned on at the computer itself. When it is on, a browser on your home network that has your private Trigami link can pair a phone, approve lessons and skills, and tighten the Wisdom settings without the phone tap. Requests through a proxy or from another network stay locked, and riskier settings still need the computer's own screen.
- **"Approve all" for lessons and skills,** on the new "Waiting for your OK" tab of the Wisdom page. It shows the count and asks first. Skills with scripts, and anything changed outside Trigami, are never included.
- **An alert when lessons or skills wait for your OK** (web push, ntfy, email). Title only, for example "2 lessons and 1 skill wait for your OK"; it never contains the lesson text.
- **"Launch when I sign in"** (Settings > General), off by default. If Trigami is already set to start at sign-in some other way, it says so instead of adding a second entry.
- Settings are now seven tabs with full names: General, Safety, Phone and alerts, Connections, Wisdom and memory, Advanced, About. The Wisdom settings now live in Settings, and Ctrl K finds every setting by name. Old links still work.
- Safety is now a short list of rows that show their state; Braveheart is unchanged and sits at the bottom.
- Clearer wording: approval cards say what will happen in plain words ("Run this command?") and point out hidden characters in a command; Activity uses plain words; a failed run says why once, with "Try again".

### Fixes
- Scanning the phone QR code could end on a page saying "unauthorized". Pairing now shows a "Connect this phone" page first.
- A plan step to run the tests could be ticked when the test run was blocked; the summary now names the blocked command.
- Lessons learned from a failed `pip install --user ...` recorded the wrong program and Trigami's own note instead of the real error.
- On phones, pop-ups no longer cover the Allow and Deny buttons, the chat header takes less room, and a plan from another chat no longer stays on screen.

## 1.12.1 build 66 (2026-11-15)

### Skills that really get drafted
- **Trigami drafts the skill itself.** After a task that took several different steps, recovered from an error or followed your correction, Trigami asks the model one short separate question once the task is done: is this a procedure worth keeping? The answer is a skill draft that waits for your OK, or a short "no skill" with a reason. Before, it was up to the model to offer during the task, and most models never did.
- **You see it.** The finished task shows "Drafted a skill: <name> (waiting for your OK)" with a link to the Skills tab.
- **Your choice.** A new setting on the Skills tab, "Draft skills after multi-step tasks": On (the default), Ask me each time (a small "Save this as a skill?" card after a qualifying task) or Off.
- **Stays small and private.** At most one draft per task and five a day; the extra question has a short answer limit and gives up after about a minute. It goes only to the model that did the task, never to another one, and never in Private mode. Drafts always wait for you; skills with scripts or commands are approved only at the computer Trigami runs on.

### Safety
- **A plain warning on Braveheart.** The Braveheart switch, its confirmation and its help page now say plainly that with Braveheart on the assistant runs commands without asking, so a malicious web page or file could get it to read or change anything on this computer, including Trigami's own lessons, skills, memory, pictures and approvals. Nothing about what Braveheart does has changed.
- **A tripwire for changes made outside Trigami.** Trigami keeps its own tamper-evident record of what it wrote (lessons, skills, Memory notes, pictures, trusted cameras and the sensitive settings). Anything added or changed by another program is not used: it goes back to waiting for your OK, or a setting falls back to its safe value, and a "Changed outside Trigami" notice lists it with Approve and Delete. Upgrades, imports and normal use raise nothing; a restore from a backup is asked about once. It catches ordinary tampering; it is not a guarantee, because a program running as your own Windows account can read the same keys.
- **Recall and the after-task review stay on your own computers.** Searching past chats and the lesson review now need a model on this computer or one you marked as your own hardware (as reference pictures already did). A model shared from your own computer keeps working.
- **Harder to fake.** Wisdom's settings signatures are tied to their own database, so an old copy cannot be put back unnoticed; deleting a lesson from another device needs a tap on your phone, like approving one; one stricter web-address check is shared by lessons and Memory, and written-out addresses like "example[.]com" or "example dot com" are refused in what the model writes.

### Smaller improvements
- **Tidy-up sharpens vague lessons:** once a day the model may rewrite up to three vague lessons more concretely; each rewrite waits for your OK and can be undone from the Changes tab.
- **Lessons that suit your model come first** when several match.
- **The computer's name is shown** for a model shared from another computer (for example "on my-pc"), in the Models list and in the reference-pictures warning.
- **`/skill` in the terminal app** shows the whole skill and lets you type a multi-line skill.
- **Learning is on by default:** lessons, Memory, skills, skill drafting, the after-task review and the when-stuck steps are on, with self-approval at "Safe ones only"; anything that sends data elsewhere or widens access stays off until you turn it on.
- Web page fixes: the model picker updates when the model finishes waking; the Models screen uses a dropdown on a phone; the Activity price table fits a phone screen; the bottom bar highlights the right item on Settings > Memory; the search box no longer covers its "Ctrl K" hint at tablet widths; a missing logo file is no longer requested.

## 1.12.0 build 65 (2026-11-15)

### Skills: step-by-step know-how Trigami can reuse
- **What a skill is.** A folder with a `SKILL.md` that describes a proven procedure (when to use it, the steps, pitfalls, how to check), plus optional reference files, templates and scripts. It uses the common format other assistants use, so existing skill collections can be imported as they are.
- **Only when it matters.** Trigami never lists all your skills in every task. It looks for the few that match your request (or a step that failed) and mentions at most three in one line each; the model opens one only if it wants it. Pinned skills are always offered. With a very small model, skills stay out of the way.
- **Scripts never run by themselves.** A skill's text is advice. A script inside a skill is code: Trigami never runs it. If the model wants to use one, it goes through the same approvals and safety checks as any command the model writes itself, and the approval says which skill it came from. A skill cannot change settings, rules or approvals. Skills with scripts or commands are marked on the Skills screen.
- **Skill drafts from the model.** After a task that took several steps, recovered from an error or followed your correction, the model can offer to save the procedure as a skill draft (how often it does depends on the model). Drafts wait for your OK, following your "Let Trigami approve its own lessons" setting, except that a skill with scripts or commands always waits for you, at this computer. A skill whose files change after you approve it goes back to waiting.
- **Make your own.** `/skill <name>: <description>` with the steps on the next lines saves one, and "Save as skill" on a finished task fills in a draft for you. `/skill <name>` opens it.
- **Import and export.** Import a skill folder or a zip from this computer (checked first, and it waits for your OK at this computer); export any skill as a zip.
- **Keeps itself tidy.** Skills Trigami made that go unused are marked stale after 14 days and archived after 30. Nothing is deleted, and Restore brings one back.
- **The Skills tab** on the Wisdom screen lists your skills with their status, where they came from and a "Contains scripts" mark, and lets you read every file, approve, edit, pin, retire, delete, import and export. It works on a phone too; skills with scripts or commands are approved only at the computer Trigami runs on.

### Pictures it remembers
- **Works with a model shared from another computer you own.** If your model runs on another computer through Trigami's sharing, you can turn on "Send reference pictures to this model" in its settings at this computer. The setting names the computer the pictures will go to, and it switches itself off if the model is later shared from a different computer.

## 1.11.0 build 64 (2026-11-14)

### Wisdom learns, and remembers what worked
- **A faster, searchable lesson store.** Your lessons move into one database on first start. Nothing is lost: every lesson you approved stays approved, and a backup of the old files is kept.
- **Finds the right fix even in other words.** Before answering, Trigami looks up the few lessons that really match your question, the project, the machine and the software version, and adds at most three of them. A fix for one version (say Python 3.13) is not offered for another.
- **One guided retry.** When a step fails, Trigami looks up a fix for that exact error and lets the model try once more with it.
- **Learns by itself, carefully.** A new setting on the Wisdom screen, "Let Trigami approve its own lessons": Off, Safe ones only (the default) or All. "Safe ones only" puts a lesson to use at once only when a test or a retry proved it, in a task that read no web page and no other machine's output. Each one is listed under Changes with an Undo.
- **Keeps itself tidy.** Once a day, while idle, Trigami merges duplicate lessons and retires the ones that never help. Every change can be undone.
- **Your say counts most.** Helpful and Not helpful buttons on every answer, and a Save correction button on any answer or failed step. A "right on the first try" number shows how often tasks go right the first time.
- **Type it yourself.** `/wisdom <what went wrong -> what works>` saves a lesson, ready to use. Pin a lesson to keep it in every task of its project.
- **Size and packs.** Choose how many learned lessons to keep (2,000, 10,000 or 50,000) and see the size on disk. Export chosen lessons as a pack, and import a pack elsewhere: imported lessons wait for your OK.

### Memory
- **Your notes and past chats, in one private place.** `/remember <text>` saves a note. Your existing notes move in automatically; notes that came from a project's own file wait on the Memory screen until you confirm them. Trigami can look up how something was done in an earlier chat of the same project.
- **Private by design.** Memory is never exported, never put in a pack, and past-chat lookups are not offered to a cloud model. "Forget chats older than..." and "Forget everything" (with a confirmation) are on the Memory screen.

### Pictures it remembers (preview)
This needs a model that can see pictures; it has not yet been tested with one, and with a text-only model it stays out of the way.
- **Show it who and what.** Attach a picture in the chat and type `/remember pet Luna` (or person, place, thing). When a later task includes a photo, Trigami lets the model compare it with your saved pictures. It is a look-alike comparison, not face recognition: it says "this looks like Luna" and says when it is unsure.
- **Stays on this computer.** Saved pictures go only to a model running on this computer (or one you have marked as running on a computer you own), never to a cloud model, a pack or a log. A model that cannot see pictures simply does not use them.
- **Trusted cameras.** A camera folder you add on the Memory screen (for example your robot vacuum's camera) can save a few frames of places, things and pets by itself, at most 20 a day. It never saves people.

### Works with any model
- Wisdom and Memory adjust to the size of the model you use, and keep track of which lessons help which model.
- Only lessons you pinned or that have already helped are given to the model at the start of every task; the rest are used only when they match.

### Safety
- Every lesson and note is checked before it is saved: no hidden characters, no orders aimed at the model, no commands or web addresses in lessons, no keys or passwords. Braveheart is unchanged.

## 1.10.2 build 63 (2026-11-14)

### Easier to use
- **Machines:** one "Add a machine" button opens a short choice, instead of several separate buttons.
- **Models:** the fallback panel opens only the provider you chose, so the page is shorter.
- **Wisdom:** lessons are in three tabs (Learned, Built in, Archived), and where a lesson applies is written in plain words ("this project", "everywhere") instead of a code.
- **First run:** no welcome dialog pops up on its own; a one-line bar above the chat points to setup instead.
- **Settings:** the top row fits in one line, with shorter names (Connect, Alerts, Add-ons) and a "More" menu on narrow windows.

## 1.10.1 build 62 (2026-11-14)

### Approve lessons from your phone
- **Approve Wisdom lessons from another device.** A new setting on the Wisdom screen, "Allow approving lessons from other devices", is off by default and can be switched on only at the computer Trigami runs on. With it on, you can approve waiting lessons from your phone or another computer: your paired phone shows every lesson in full, with where it applies, and asks for one tap. Only the lessons exactly as shown are approved; one added or changed in the meantime keeps waiting.

### Easier to use
- **Settings:** "Allow getting past bot checks" is now a switch like the others, the theme is one compact Dark / Light / Follow my computer control, and on a phone the ten Settings sections are picked from a dropdown.
- **Phone layout:** search is a magnifier button in the header, the Context bar has its own line on a running chat, and Help has a "Topics" dropdown above the page.
- **Clearer words:** the top-bar switch is now "Show live work", Activity's fold is named for what it holds, the Rig Score reference note is a quiet "Estimate" instead of red, and a tiny part of the context shows "<0.1%" instead of "0%".
- **Chat titles** in the sidebar use up to two lines, and the full title shows on hover.

### Working with other machines
- **Background jobs on Windows machines now really run.** A job started over SSH used to end when the connection closed.
- **Real exit codes.** A failing program on a Windows machine now reports its own exit code (for example robocopy 16) instead of 1, and error output no longer includes PowerShell's progress noise.
- **Files made by commands** can be listed for cleanup when the command names them up front, and the approval shows those paths. Files that already existed, or were moved or copied in, are never listed.
- **Safer cleanup.** "Remove these files" now checks each file's content, not just its size, so a file changed since Trigami made it is kept.
- **Search on Mac and Linux machines** is safer with odd file names, does not follow a start folder that is a link, cannot hang on a special file, and says when it stopped at its time limit.
- **One connection per file written** on another machine instead of two.
- **The terminal app's Machines screen** can remove scratch files too.
- **Copy steps:** a command that only mentions robocopy (for example in an echo) no longer counts as a copy.

### Faster and cheaper
- **The first sandboxed command in a new setup** takes seconds instead of about 3 minutes.
- **Handing a question to Claude Code** no longer loads your personal Claude Code settings and notes, so each hand-off costs about 85 percent fewer tokens.

### Fixes
- The model picker says "waking up" while the model wakes, instead of "ready".
- The idle stop no longer puts the model to sleep while a task waits for your answer.
- Saving lessons from two places at once can no longer lose one.

## 1.10.0 build 61 (2026-11-14)

### See and manage the context window
- **Context breakdown.** Click or tap the context meter on the Chat page to see what fills the window, in tokens and percent: instructions, tools, project notes, conversation, tool results, the compaction buffer and free space.
- **Compact now.** A "Compact now" button in that breakdown, and a `/compact` chat command, summarize the older steps right away and show the size before and after. It is off while a task is running and when there is nothing worth compacting.

### Less waiting for a sleeping model
- **Wake the model early.** When you open the Chat page or start typing and the model is asleep, Trigami starts waking it right away and shows "Waking the model, about N s" by the text box, then "Ready" once the model really answers.

### Working with other machines
- **Set up a machine.** A new helper on the Machines screen: enter a name, address and account, pick Look only, Edit my folders or Full admin, and Trigami makes its own key and shows one command to paste on the other machine. The command turns on its SSH server, can create the account (you type the password there, never in Trigami) and installs the key for that one account only. Then Test and the Turn on switch work as before.
- **Turn machines on from other devices.** A new setting, "Allow turning machines on from other devices", off by default and switchable on only at the computer Trigami runs on. With it on, turning a machine on from your phone or another computer asks your paired phone to approve first.
- **Long jobs on another machine.** Trigami can start a long-running program on a machine, check on it and stop it, instead of waiting on one command.
- **Clean stops.** When a command on another machine times out or you press Stop, Trigami now ends the program and everything it started there, and says whether the program ended or is still running. A too-long time limit is shortened to the maximum with a note instead of refused.
- **Platform tips.** Short tips for working on Windows and Mac/Linux machines (for example: back up code and settings only, not browser profiles or package folders) are now Wisdom's built-in lessons.

### Gets unstuck instead of stopping
- **When stuck, Trigami works through a ladder** instead of stopping: it reads the real error, looks in Wisdom, searches the web, tries a different approach, asks your fallback model, and only then asks you, listing what it already tried.
- **Send as a hint.** While a task runs, send a short hint without stopping it (also from your paired phone). The model sees it at its next step.
- **Results that teach.** A refused, failed or timed-out step now ends with a short "Next:" line, and a timed-out command shows its last lines of output.
- **Pre-flight check.** Commands that are known to wait forever (for example ones that wait for input) are held once with a note on how to run them so they finish.
- **Ask the advisor.** With a fallback model set, Trigami can ask it one short question when it is stuck (at most twice a run, within your fallback budget; never in Private mode). It says plainly what leaves your computer.
- **An honest end-of-run card.** The card lists what was done, what was not, what was left behind on other machines (files, running jobs), which "when stuck" steps were used, and which changes were not checked, from what Trigami saw rather than what the model claimed.
- **Long tool calls are not stalls.** Time spent waiting inside one command, and reading files on another machine, no longer counts as being stuck.

### Wisdom: Trigami remembers what it learned
- **A new Wisdom screen and lessons bank.** When something failed and a later try worked, Trigami writes a one-line lesson so it does not make the same mistake again. New lessons wait on the Wisdom screen for your OK before they are used. Approved lessons for the project and its machines stay in view during a run, and the matching lesson shows right before a command it applies to.
- **Kept small and safe.** Short lessons only, a few at a time, at most 5 new ones per run and 20 per day; lessons that do not help are retired, and unused ones are archived after 180 days. Lessons are advice, never commands; a new lesson is never used until you approve it, and each approval is signed so it cannot be faked. You can turn Wisdom off, approve, edit or remove any lesson on the Wisdom screen (approving works on the computer Trigami runs on).

### More for other machines
- **Search and ranged reads.** Trigami can search inside files on another machine and read just the lines it needs, instead of whole files.
- **Clean up after itself.** The Machines screen lists files Trigami created on a machine and left there, with a "Remove these files" button (asks first; only files Trigami itself made).
- **Copy steps are checked.** A plan step that copies or backs up files is only ticked when the copy really succeeded.

### Fixes
- The chat list no longer shows "Done, needs you" on a chat while a new task is working in it.
- The watchdog's nudge no longer shows as a bare red word "stall".

## 1.9.9 build 60 (2026-11-13)

### Talk to Trigami while it works
- **Queue messages mid-run.** Send a message while a task is running and it waits in a short queue under the chat box. Edit or remove each one; the next goes out by itself when the run ends.
- **Stop and send now.** One button stops the current task and sends the first queued message right away.
- **Questions you can always answer.** When Trigami asks you something, a reply box shows on the Chat page, and you can answer by text from your paired phone. A message you send while it waits answers the question.
- **Cancel always works.** Cancel now ends a run even while it waits for your answer or for your browser.

### Settings you set stay set
- **Updates leave your settings alone.** Braveheart and "Approve installs too" stay as you set them across restarts and updates.
- **Firewall handled for you.** On first start after an install, Trigami adds a Windows Firewall rule for itself and clears stale blocks left by the "allow access?" prompt (one administrator prompt, only when needed).

### Safer on the web
- **Stops at bot checks.** When a site answers with a bot check, Trigami stops and tells you instead of trying to get around it.
- **"Allow getting past bot checks" switch.** Just below Braveheart, off by default, for people who accept the risk. CAPTCHA-solving services are never used.

### Better finished work
- **Edge cases before "done".** Before finishing, Trigami tries negative numbers, zero and empty input, not just the normal case, and ticks off plan steps as it goes.
- **Quieter audit log.** The `cache` row now only records re-reads of 6,000 tokens or more.

## 1.9.8 build 59 (2026-11-10)

### Faster long runs with a local model
- **Less re-reading of the prompt.** Trigami now trims old conversation history in larger, less frequent steps (at most about once every 24 messages), so a local model re-reads far less of the prompt between steps.
- **Steadier summaries.** The background summarizer and the memory check run at a lower temperature (0.2). The main agent, planner and reviewer are unchanged.
- **Easier to trace slow steps.** The audit log now records each history trim (`elision`) and each model call that had to re-read a large part of the prompt (`cache`).

## 1.9.7 build 58 (2026-11-09)

### Four fixes from the build 57 scoreboard runs
- **"Done" now means done.** When Trigami picks a task up again on its own (after the step limit or a progress report), the window stays in the "working" state the whole time. Before, it showed "Finished" and sent a done notice between two turns of the same task. The state endpoint now reports `running: true` plus a `pending_resume` flag until the chain really ends.
- **No starting over after an automatic continue.** The "Continue" message now lists the files written or changed so far and tells the model to check the workspace first, not to rewrite files that already work, and to carry on from what is there.
- **The second-opinion check is quieter and cheaper.** Notes that are only about the wording of the final report, or that say something is "not in the supplied files" or "not verifiable", are dropped. When it does send something back, that is one bounded turn (at most 8 model calls), not a fresh full budget. Each review is logged with the files it saw, the number of gaps and its token use, and a failed review is logged too.
- **More events in the audit log.** `time_warning`, `extra_turn_cap_hit` and every automatic resume (with its reason) are now rows in `audit.jsonl`, so they can be counted.

## 1.9.6 build 57 (2026-11-09)

### Five fixes from the scoreboard runs
- **Reading the code first no longer counts as being stuck.** A run that spends its first minutes reading the files of a project (and trying a command or two) before it writes anything is no longer stopped as "stalled". Looping on the same read or the same result still stops, as before.
- **Fewer runaway extra turns.** Trigami now makes at most 2 automatic extra turns per task (a "Continue" turn after the step limit, or a send-back after the final check). Before, a task it could not solve could keep going for 90 calls.
- **It is told when time is nearly up.** When a task has a time limit, Trigami asks the model at about 80% of it to leave the files in a working state and finish with a plain report.
- **A fresh second opinion before "done".** When your request lists several rules and Trigami has changed files, one separate short call now reads only your request and the final files and names the rules that are not met. If it finds any, they go back to Trigami once to fix. This replaces the build 56 check, where the model graded its own work.
- **Two short habits in every run.** Reproduce a bug with a failing check before fixing it, and give evidence for each stated requirement before saying done.

## 1.9.5 build 56 (2026-11-08)

### Four fixes to how a long task ends
- **It checks the rules you gave before it says it is done.** When your request lists several rules and Trigami has changed files, it now gets one chance to test each rule with a quick scenario (or say which ones it could not test) before its answer is accepted. Before, it could report "done" with its own tests passing while some of your rules did not work.
- **It no longer starts another turn after it said it was done.** If the last message plainly says the work is finished, plan steps it never ticked are closed instead of starting an automatic "Continue" turn that could run until the time limit.
- **A stopped run no longer leaves a half-written file.** Files are written to a temporary file and swapped in whole, so a stop, a crash or a closed window at the wrong moment leaves the old file or the new one, never half of one. (Pressing Stop already waited for the file being written to finish.)
- **It is told when the step budget is nearly used up.** At about four fifths of the step limit it is asked to leave the files in a working state, check what matters most and finish with a plain report, instead of being cut off in the middle of the work.

## 1.9.4 build 55 (2026-11-07)

### A tuning file for power users
- **Trigami now reads an optional file, `tuning.json`, in its settings folder (`%USERPROFILE%\.trigami` unless TRIGAMI_HOME says otherwise), at the start of every run.** It can reword four prompt sections, add working habits to the prompt, rewrite the description of a built-in tool, set the main local model's temperature, top-p and top-k, and nudge a few run limits (loop and stall detection, how many recent turns are kept, how many old messages are kept whole, whether several tool calls can go in one reply). No restart is needed. There is no settings screen for it, and with no file, or a file that cannot be read, Trigami behaves exactly as before. The safety text, the approval rules and the always-ask list cannot be changed by it. A line in the activity log and the audit log says when it is active.

## 1.9.3 build 54 (2026-11-07)

### A web page that only looks right no longer counts as done
- **view_page now checks that the page works.** Besides the picture, it reports the page's console errors and uncaught exceptions, and clicks the main buttons and links (never delete, pay or send ones) to see that each does something: the page changes, a canvas redraws, it goes to another page or it makes a request. A page with errors, or whose controls all do nothing, is reported as **Page check: FAILED**, and Trigami will not call the work finished until it passes or it says plainly that the page does not work. This catches, for example, a script that fails on its first line and leaves every button dead.

### Builds and tests get time to finish
- **Build, install and test commands wait up to 10 minutes** instead of 30 seconds: gradle and gradlew, npm, pnpm and yarn installs and tests, pip install, pytest, cargo, dotnet, mvn and flutter. The model can also ask for longer (up to 30 minutes) when a command is slow. Servers you start with commands such as npm run dev keep the short limit.

### Runs keep going when the plan is not finished
- **A run that stops because it used up its model calls now picks itself up again**, even when its closing message asks you to start another run. It still stops if two resumes in a row finish no plan step, and a real question to you still waits for your answer.

### "Just me" really means just me
- **With Install new tools for set to Just me, Trigami refuses machine-wide installers** (msiexec, .msi files, winget without --scope user, Chocolatey, run-as-administrator) before they run, so no Windows administrator prompt can block a run. The model is told to use portable zips in your own folders, winget with --scope user, or pip --user instead.

### Easier setup for your Claude or ChatGPT plan
- **Claude (my sign-in) is one button now.** Set up Claude installs Claude Code for your account if it is missing (after you say yes; no administrator approval), opens Claude's sign-in page in your browser, shows the terms notice once, adds the model, makes it the fallback and shows Connected. No terminal. Trigami never sees your password or sign-in.
- **ChatGPT (my sign-in) finishes by itself** after the browser sign-in and shows Connected. The error messages now say what to do next.
- Both cards are first in the fallback list, above the API-key cards.

### Keep full logs (optional)
- **New switch in Settings > Advanced, off by default: Keep full logs.** When on, Trigami keeps on this computer the full text of what it asked the fallback model and the answers, the instruction and reply of a step hand-off, each web search with its results, and each address it fetched. View or empty it in the same place. It can contain code and file contents; keys and tokens are still hidden.

## 1.9.2 build 53 (2026-11-07)

### Approve installs too (a switch under Braveheart)
- **New switch in Settings > Safety, under Braveheart: Approve installs too.** Trigami normally stops to ask before it installs a toolchain such as Java or the Android SDK, even in Braveheart. With this switch on, that one question is answered yes automatically, so a build (an Android app, for example) can run unattended. It is off by default, works only while Braveheart is on, turns itself off when Braveheart turns off, and is never saved: closing and reopening Trigami resets it.
- **Everything else stays locked.** A Windows administrator prompt still asks you, so an install that needs administrator rights waits for you. Sensitive browser steps, sending out what was read, and a model hand-off that shares your conversation still ask too.
- The activity log records each automatic install approval as approved by the switch.

## 1.9.1 build 52 (2026-11-06)

### Setting up your own browser takes about a minute now
- **A setup wizard in Settings > Browser.** Press **Set up my browser**: add the extension, copy one pairing link, paste it in the extension. The wizard picks the right address for you (this computer, Tailscale, or your network with a note about the certificate), shows the link with a Copy button, notices by itself when the browser has paired, and says **All set**. Store buttons appear in the wizard once the extension is in the Chrome Web Store and Edge Add-ons.
- **Fewer switches.** You say yes once, inside the wizard. Pairing from the wizard turns on **Allow Trigami to use my browsers**, and the extension is on right after it pairs. Projects whose browser you never chose use the browser you set up in the wizard, while it is connected; a project you set yourself keeps its setting. Nothing about safety changed: you still allow each site, Trigami still asks before it posts, sends or pays, never types a password, screenshots stay off until you switch them on, and other AI tools and bots still cannot use your browser unless you turn that on.
- **One paste box in the extension.** Paste the pairing link and press Connect. The address and code fields are still there under **More options**.
- **A short Quick start** at the top of the help page; the security details are further down under **How it keeps you safe**.
- **Ready for the stores.** `tools/build_extension.py --store` makes the Chrome Web Store and Edge Add-ons package, and Trigami accepts the extension ids the stores assign (`docs/STORE_LISTING_EXTENSION.md`).

## 1.9.0 build 51 (2026-11-06)

### Browse in your own, signed-in browser (Pro)
- **The Trigami browser extension** for Edge, Chrome, Brave, Vivaldi and Opera. Trigami can now read pages and act in your normal browser, where you are already signed in, instead of only in its own clean profile. No more "this browser is not secure" at Google sign-in, and no profile copy that comes up logged out.
- **Pair once with a short code** in **Settings > Browser**. It works when Trigami is on another computer or Windows account, as long as the browser is open. Pairing makes a key that Trigami keeps in your computer's secret store (never in a file); after that nothing secret is sent, every request and every answer carries a proof, and a different program that takes over Trigami's address cannot drive your browser.
- **Safe by design.** Off until you pair and switch it on. It works in its own Trigami window and tab group and cannot see your other tabs. It works only on sites you allow (a new site asks once; only that address, unless you pick the whole domain). In your own browser it asks before every button except plainly harmless ones, every form (a plain search box goes through), posting, sending, publishing, deleting, signing in, changing an account, checkboxes and lists, and anything that may spend money, even under Braveheart. After it has read a page, anything that could send what it read elsewhere (a fetch, a web search, a command, another site) asks too, showing the whole address or text. It never reads or types a password, never exports cookies, and has no access to history, saved passwords or autofill. Stop is one click in the extension, in the in-page banner or in Settings > Browser and it reaches a step already running; everything goes to the audit log.
- **Pictures are optional.** A separate switch in the extension, **Allow screenshots**, off by default: the browser needs access to all sites for a picture of a page, and Trigami still acts only on the sites you allowed. Without it Trigami reads the text of pages.
- **Other AI tools and bots can use it too.** A new switch under Settings > Connections > Use Trigami as a worker, **Let those tasks browse in my own browser**, off by default and turned on only from this computer. Trigami does each step itself under the same rules, and since nobody can answer a question during such a task, anything that would ask is refused.
- Choose it per project: **Browser profile > My browser (extension)**. If the browser is not connected, the task says so and does not fall back to another browser.
- New help page: **Browse in your own browser (the Trigami extension)**. **Save the extension to a folder** in Settings > Browser puts it in `Trigami\browser-extension` in your user folder; then Developer mode > Load unpacked in the browser. Store listings come later.
- Trigami now remembers its port while a browser is paired, so the address you paired with works after a restart.

### Fixes
- **A task whose plan is moving is no longer cut off at the step limit.** When plan steps keep getting finished, the limit goes up by half (at most three times) instead of stopping at "step limit reached" with the plan at 4 of 5.
- **The fallback model's limits now belong to the task**, not to each run. Asking for help with `ask_for_help` counts with the rest (two short questions and one step in all), and an automatic resume of the same task no longer starts the count over.
- **Clip:** a picture sent at the same moment you start a task can no longer mix up the chat; stopping Clip no longer leaves it waiting up to five minutes; the saved pictures in a project are capped at 200 MB (the oldest go first).
- **When Trigami builds an app and writes tests**, it now runs them in parallel, keeps caches, runs only the affected tests while fixing and the whole suite once at the end, and knows that `node --test <folder>/` fails on Windows with Node 22 or newer.
- The release date used by Pro "updates until" checks was two days old.

### For people who build Trigami
- `trigami/browser_ext/` is the extension (Manifest V3). `python tools/build_extension.py` regenerates its page script from the same JavaScript Trigami's own browser uses, so the two cannot drift apart; `--zip` makes the zip.

### Packaging (filled in by the release lead)
- Build 51. Executable SHA-256: 501572d87164a55e8449deb8c864943d1cb37ba3178330c77482b4d882ea1d76 (34,206,512 bytes). Installer SHA-256: f56afdecafd5362740eff21acd5a2afc42f9c5a4b51b3fd39ae4c32c029b1d22 (62,587,152 bytes). Both signed. Tests passing: 3,802 Python tests (41 skipped).

## 1.8.2 build 50 (2026-11-06)

### The fallback model is held to its limits
- **A hand-off that was waiting can no longer fire in the next run.** When a run ended (step limit, cancel) right after a hand-off was lined up, the fallback model could be sent the whole conversation of an unrelated task later. Fixed, and the same for chats that hold pictures.
- **At most two short questions and one step by the fallback model in a run**, whichever way the run got stuck (stalled plan, no progress, three bad replies). After that the run stops and says what was tried. Before, the no-progress path could hand the whole conversation to the fallback every few steps. Taking over because your own model is down is not counted.
- **Three malformed replies in a row get a nudge first.** The model is told to fix its call format and, if a call works and fails, to search the web for the error. Only if that fails too is the fallback asked.
- **Braveheart no longer clicks "send the whole conversation".** A hand-off where the fallback sees your conversation or does a step itself always shows its card and waits for you, even under Braveheart, "Allow all for this chat" and "Don't ask again". The one-question hand-off (only a short question you can read leaves) is still answered by Braveheart. Settings > Models > Fallback "Do it automatically" is your own choice and still skips the card.
- **Fixed:** the usage ledger counted a run with two hand-offs as one.

### For people who build Trigami
- `python tools/run_tests.py` runs the whole test suite in parallel (about 90 seconds instead of 12 minutes). `TRIGAMI_BUILD_CACHE` keeps Nuitka's cache between builds.

### Packaging (filled in by the release lead)
- Build 50. Executable SHA-256: 1d461735adf526235ccd13323e822eb26f3a3a8fda0bf6e0b2116d26d1d8de06 (34,050,864 bytes). Installer SHA-256: 19ab9a82c9e796dec6b83b8a21949a8e31b615e1cc05e5502f8328ec1e96a6df (62,424,384 bytes). Both signed. Tests passing: 3,662 Python tests (41 skipped).

## 1.8.1 build 49 (2026-11-06)

### Stuck runs now get help before they stop
- **A stall is worked out in order.** When no plan step finishes for a while, Trigami first restates and splits the step, then tells your model to search the web for the exact error and try the fix, then (only if a fallback model is set) sends the fallback one short question and passes its hint back, then lets the fallback do one step, with your model taking over again right after. Only then does the run stop, and its last message says what was tried.
- **Control always comes back.** The fallback never takes over the rest of a run. The activity log shows the hand-off and the return to your model.
- **Ask cards cannot hang a run.** A hand-off card nobody answers times out (ten minutes), is logged as a timeout, and the run stops cleanly.
- **A revised plan no longer ends the run.** Rewording, splitting or merging unfinished steps is accepted; a plan that would drop unfinished work is refused with exact instructions, and a refused plan call does not count as stalling. Working tests with changing results and new web look-ups count as activity.
- **Web search really comes first.** When a run is stuck on the same error or makes no progress, the model is told to search the web, and the hand-off to the fallback model waits until a search actually ran (the nudge is repeated once if it is ignored). Before, one ignored nudge was enough.
- **Fixed:** a "stuck" hint from the no-progress check could be erased in the same step it was raised, so the fallback never fired.
### Packaging (filled in by the release lead)
- Build 49. Executable SHA-256: 375bb5bfaa391c24f405fc5b244e56c07657d9029afefb5375927c5a10e489fc (34,044,208 bytes). Installer SHA-256: 48f63fc1480a7dccb6d2367daddb1b460b6819f8f2cee112d84634fed797962a (62,417,664 bytes). Both signed. Tests passing: 3,634 Python tests (41 skipped).

## 1.8.0 build 47 (2026-11-06)

### Pictures, and models that can see
- **Send a picture in the chat.** Paste it (Ctrl+V), drop it on the chat, press the paperclip, or type a picture's path in the terminal view. Pictures are saved in the project (`.trigami/attachments`). If your main model can see, it gets the picture directly. If it cannot, Trigami gives it a **look** tool: a small vision model reads the picture and the answer goes back as text, so a text-only coding model can fix an error it was shown in a screenshot.
- **Your main model still does everything by default.** A vision model is optional. If none exists, you get a friendly card with a model that fits your PC and the steps to add it, never an error.
- **Settings > Models > Advanced > Vision model:** Off, On demand (default) or Always loaded; Auto or a model you choose; side by side or swap models to save memory; how long to keep the vision model after use (default 2 minutes, or switch back at once); runs on the CPU by default, the graphics card only after a clear warning. Trigami reads from each model's server whether it can see pictures, and you can override it in `models.toml` (`vision`, `device`, `pinned`, `memory_gb`, `load_seconds`).
- **Switching models never stops the work.** The run keeps going on its own, requests wait their turn, you see a short "Switching models" note, and a model that fails to load gives a plain message. A model Trigami does not start itself, or that you pinned, is never swapped out.
- **Model picker by the text box:** each model shows ready, "will load, about N s" or "would unload" your main model; switch in the middle of a chat with the whole history handed over; pin a model to a chat or a project; the badge on each reply shows which model answered.
- **Clip shortcut (Windows):** a global key (Win+Alt+S by default, configurable) draws a rectangle on your screen, asks your question and sends it to the current chat; "send the last Snipping Tool clip" sends the picture on your clipboard. Off until you turn it on.
- **Camera in Eyes:** Webcam or Phone camera, Snapshot or Live. Off every time Trigami starts, a red bar with a Stop button on every screen while it is on, nothing saved unless you press Save, local models only, and nothing but you can turn it on.

### Packaging (filled in by the release lead)
- Build 47. Executable SHA-256: 1e057cb682ecbc87f68c1617b26538210e5759c154ca2847d775ba076dfe8587 (34,023,216 bytes). Installer SHA-256: a1a345eefbd386b939a49ce2db4af331dd77742d94d6d61c8d4e7d0f44cbd521 (62,401,800 bytes). Both signed. Tests passing: 3,614 Python tests (41 skipped) and 171 JavaScript tests.

## 1.7.2 build 45 (2026-11-04)

### A trusted address for your phone
- **A real certificate over Tailscale.** Phones refuse web push on a certificate Trigami made itself. When Tailscale is installed and HTTPS certificates are switched on for your tailnet, Trigami now fetches a free, real certificate for the computer's `.ts.net` name (`tailscale cert`), keeps it in its private folder, renews it when fewer than 30 days remain (checked daily) and uses it only for that name. Every other name or address keeps the certificate made on the computer, unchanged, so a certificate you already trusted keeps working. Settings > About shows "Trusted address: https://your-computer.your-tailnet.ts.net:8780", or why there is none. Trigami never changes your Tailscale settings.
- **The notification page and help point to it.** Settings > Notifications and the `/notify` page show the trusted address, and the phone steps in the guide use it.

### Fixed
- A certificate file that holds a whole chain (the computer's certificate plus its issuer) is read correctly. Before, Trigami could not read such a file and quietly made a new self-signed certificate.

## 1.7.1 build 44 (2026-11-04)

### You are told when a run ends
- **An end-of-run card.** Every run ends with a small card in the chat: Finished, Finished, needs you, Stopped or Failed, how long it took, **Your next steps** (what only you can do, with Copy for commands), **Verified** (what Trigami itself checked, such as the tests it re-ran) and **Not verified** (what it could not check). A chat that ended with steps for you shows **Done, needs you** in the chat list and on its project, and a dot marks a chat you have not opened since.
- **Notifications, free for everyone.** A toast and an unread dot inside Trigami, plus **web push** to your phone or browser (set up with one button, **Notify me on this phone/browser**, one entry per device with **Remove device**), optional **ntfy** (off by default, random topic, QR code; ntfy.sh is public so the topic is the only secret) and **email** through your own SMTP server. Telegram is unchanged. The push key is made on your computer and kept in the system secret store, the email password too. A notification carries only a short title and a link to the chat. **Settings > Notifications** has a Test button for every channel. Web push needs an https address your phone trusts; the guide has step-by-step setup for Android (Chrome) and iPhone (iOS 16.4 or later, from the Home Screen icon).
- **A paired phone without Pro can subscribe.** The small page `/notify` and the notification routes are open to a paired remote device; the rest of the phone console stays Pro.

### Look first, then build
- **Real websites are checked read-only first.** When a task names a real site or service, the model first looks at what is really there (is the data public, is a login needed, what do real responses look like) and asks you for a login only when it is truly required.
- **One real check before "Finished".** When the delivered code calls an outside service, Trigami makes one real read-only request (a GET it makes itself) before finishing. Braveheart allows only that; running the delivered script always asks. It never posts, buys or logs in. When no live check was possible the card says **Not verified live**.

### Smaller fixes
- The shell tool description now says exactly what happens: every command starts in the project root and `cd` does not carry over.

### Packaging (filled in by the release lead)
- Executable SHA-256: 377cef4fd87d4071b4794cc79e5d8aa7fdaeac702d8af174dcef8d7cdf181938 (31,769,904 bytes). Installer SHA-256: 5a15158b325139212684532119e7b4be922e0bc32b5cf7a57ec3de60c5bb6b6d (60,148,056 bytes). Tests passing: 3,501 Python tests (41 skipped; all pass; one ChatGPT sign-in listener test fails now and then on a test PC on 1.7.0 source too) and 156 JavaScript tests.

## 1.7.0

### Faster steps on local models
- **The whole earlier conversation is reused by the model server.** Until now Trigami added its progress note to the last message for one request only, so the next request differed from the last one inside that message and a server such as Basalt could reuse only the system prompt (a fifth to a half of each request). Notes are now kept and sent again unchanged, they are only written when something changed (a plan update, a refresher every eight steps, the last steps of the budget), and old file text is shortened only when the request has grown large, never every second step. The timing record shows, per step, where a request stopped matching the one before it.

### Steadier runs
- **Repeats are mentioned once.** Reading the same file or running the same command again with the same result and nothing changed in between gets one short reminder to use the earlier result.
- **A better first plan.** The instructions ask for a plan of three to five steps, files written together with their tests, and the test suite run once the code is written.
- **Finish when it is finished.** The "give your answer now" note also fires when only a wrap-up step such as "report the result" is still open.

### A model that asks for permission no longer ends the run
- When a model that has done nothing yet asks for the go-ahead to start work you already asked for ("give me the go-ahead"), Trigami answers "Go ahead" once and the run carries on. A reply without any tool call to a plain build or fix instruction is pushed back twice, and if the model still does nothing the run ends as "no work done", never as done.

### Smaller fixes
- `localhost`, `127.0.0.1` or `this machine` as a machine name in an ordinary tool call is ignored instead of refused.
- If Trigami is closed or restarted while a task is running, the next start adds a note to that chat saying the run was interrupted.
- The model setup check warns when a model fits a graphics card but leaves only a small context (for example a 24B model on a 16 GB card, about 12K tokens).
- The local API reference now describes naming the project in a run request and the wait on cancel.

## 1.6.0

### Tasks finish faster
- **Fewer model calls per task.** A reply may carry several tool calls (write a file and run it in one reply). They run in order, each one through the same safety checks and approval cards as before, and the list stops at the first one that fails.
- **Smaller requests.** The text of files written several steps ago is no longer sent again with every message (the file is on disk and the model can read it again).
- **Lighter checks on small changes.** A small change (one or two files) no longer goes to the separate reviewer pass, and when the reviewer does run it thinks for less time. The checks that decide whether a run is really done are unchanged: steps still open or a failed command hold the answer, the project's tests are run again at the end when code changed, and weakened test files still make the run "not done".
- **No extra polish.** When every plan step is done and the tests pass, the model is asked to give its answer now.
- **Where the time went.** The Detailed view shows, after each run, how long the model, the tools and Trigami's own checks took, how many tokens were read and written, and which extra round trips were needed.
- **Shorter thinking on tool steps.** A step that only picks the next tool call thinks for at most 2,048 tokens (the first, planning step keeps the full budget), and a call whose thinking runs far past its limit is cut off and retried with a short nudge instead of being waited out.
- **Prompt cache reuse.** Everything that changes from step to step (notes, step counts, nudges) goes at the end of the request, so the server can reuse the unchanged start. The timing record now shows the cache-hit share for every step and for the run.

## 1.5.0

### Connecting tool servers is easy
- **Popular servers, one click:** a short list (files in one folder, fetch a page, GitHub, git, a real browser, memory, time, library documentation) with a plain description, what each needs and a safety note. Folders and secrets are asked for on the card. Every package is pinned to a checked version.
- **Paste from a readme:** paste the JSON a server publishes for Claude Desktop, VS Code or Cursor, review each server, and add it. Secret values in the snippet go to the system secret store and are never shown again. **From Claude Desktop** copies servers from its settings file, the ones you pick.
- **Remote servers** over a web address (Streamable HTTP): https required (plain http only for this computer), header values kept as secrets, the exact address approved by you. Servers that need a browser sign-in are not supported yet and say so.
- **Clear status:** Running, Stopped or Failed with the real reason, a **Show log** with secrets hidden, and a plain hint with a per-user install of Node.js or uv when they are missing.
- **Big servers and small models:** a tool budget warns when the tools add too much to every message, and each server can switch off tools you do not need.
- Safer details: network share paths, secret-looking arguments and secret-looking web addresses are refused; tool results never echo a stored secret back to the model; marking a tool "Always allow" needs this computer's own window.
- **A run no longer calls itself done while the tests fail.** If a run changed code and the project's tests error or fail when Trigami runs them once more at the end, the run is reported as not done, with the failure. If a run edited an existing test file to make tests pass (fewer checks, removed tests, a skip added), it is reported as not done and the files are named; other changes to existing tests are reported as "done with test changes to review". New tests are fine.
- Stop now waits until the run has really ended, so the next task does not meet "a run is already active". A new task asked for right after Stop waits a few seconds, and otherwise says "A run is still stopping, try again in a few seconds." A project named in a run request that does not exist is now an error instead of running in whatever project is open.
- When a model gives `localhost` (or `this machine`) as the machine for the remote tools, the command or file access now runs on this computer with the normal safety checks and approval, and the result says so.

## 1.4.0

### Works better with popular local engines
- A run no longer stops with a bare "provider error". Trigami shows the engine's own message (what it said and why), and says how long it waited when an engine never answers.
- Models whose chat template needs strictly alternating messages (Mistral and Devstral on llama.cpp) now work: Trigami sends the messages in the order those templates accept.
- A server error that is not about the output format no longer switches off constrained tool output for the rest of the session.
- A run that resumes itself, and its saved chat, now stay on the model that started the run.
- Find a model for this PC picks the largest context that keeps the whole model in video memory (a model that spills into RAM can be five times slower) and gives a full llama-server command.
- Worker mode now installs missing tools for you only ("Just me", no administrator) instead of installing nothing.
- The Extensions page says whether this PC can confine extension code. Plain tasks carry a shorter prompt. Smaller fixes: the admin helper keeps its log on reinstall, a second copy says "already running", and runs that stop at the step limit are tidied.
## 1.3.0 (first public release, not yet released)

Everything below is in the first public release. It was built up over development builds 1 to 37 (and later builds before release); they are grouped here by what you will notice, not by build.

### Getting started

- A Windows installer that installs for your user only and needs no administrator prompt, plus a portable `trigami.exe`. No Python is needed.
- A three-step welcome checklist: connect a model, choose a project folder, keep the safe setting. It stays on the empty chat until your first task has run.
- **Find a model for this PC** reads your hardware, recommends an engine (Ollama, LM Studio, the llama.cpp server, Basalt) with a reason, lists models sized to your graphics memory and shows exactly what to download. **Register this model** and **Check that it answers** fill in and verify the connection.
- A Rig Score that measures your model, engine and hardware together, so you know what your PC can really run.
- Ctrl+K searches every screen, setting and help page. Help (F1) holds the whole guide. Settings is grouped with one plain hint per control, and the app shows its version and build in Settings, About.

### Working on code and files

- Describe a task and Trigami plans, works inside your project folder, and reports back. Tools: shell, read and write files, fetch a page, web search (DuckDuckGo), an optional real browser, and an internal plan checklist.
- **Long projects as jobs.** A goal becomes milestones. Each has a check you can read (such as the tests), is saved to git when it passes, and goes back to the last good save and retries when it fails. Optional pauses after each milestone show what changed and wait for you, and can ping your phone.
- **It checks its own work.** A step counts as done only on evidence (a tool ran, a file changed, a test passed). A fresh second look at the real changes can send steps back. A run that stops with open steps picks itself up again, unless the model asked you a real question.
- Built for local models: text-mode tool calling for models that cannot call tools natively, recovery from malformed replies, loop and stall detection, thinking budgets passed to the engine, schema-constrained tool output for engines that support it, and automatic compaction that keeps the plan and drops the chatter.
- Project memory (plan, decisions, a map of every file) is handed to the model in each milestone, and you can add notes the assistant remembers between chats.
- A local-first planner: your own model plans jobs by default. Using your Claude sign-in or an API key to plan is optional.
- Optional fallback to Claude or ChatGPT when your model is stuck, with a daily and monthly cap, a usage page, and a Private mode that sends only a short scrubbed question after you approve the exact text.

### Safety

- **One permission gate** for every action, written to an audit log you can read. Safe is the default profile; a Trusted machine profile and Braveheart exist for people who want fewer questions.
- **Approval cards** say exactly what will run and why you are being asked, name the rule, and link to the setting. No answer means no.
- **Project rule.** In a Safe project, a command that only runs the project's own files or its tests, with every path inside the project, runs without asking and inside the command sandbox. Files that other programs run by themselves (`.git` hooks, editor folders, Python start-up files, virtual environments and similar) are protected from such commands, and anything created there anyway is moved to a quarantine folder.
- **Command sandbox** (Windows): the operating system confines the commands the assistant runs. An optional network block for those commands needs one administrator approval, once.
- **Braveheart**, the "no rules at all" switch, with a red badge and banner while it is on, several ways to turn it on and off, and clear warnings. Password fields and payment-looking forms on web pages still ask, even under Braveheart.
- Keys are never stored in files: only the name of the environment variable, or the operating system's secret store. Commands see only a short list of harmless environment variables.
- A check at each start that Trigami's own program files have not changed.

### Web browsing

- A real browser (your installed Edge, else Chrome, running hidden) for pages that need one, at three levels: Off, Look only, Full. A page cap per run, downloads saved only in the project's downloads folder and never opened.
- Each project chooses Trigami's own empty profile (the default) or your own Edge or Chrome profile, with a clear warning about the second.

### Other computers and phones

- **Share a model** from a strong PC to your other computers over your home network or Tailscale, with a 6-digit pairing code, a remembered fingerprint, and a model that wakes on demand and sleeps when idle.
- **Network machines**: let the assistant work on other computers you own, under their own rules.
- **Phone console** (Pro; Telegram approval pings are free): open Trigami in your phone's browser over a private Tailscale HTTPS address, scan a QR code to sign in, add it to your home screen, and answer approval cards. Optional Telegram approvals.
- **Worker mode**: Claude Code, Claude Desktop or Codex can hand a bounded task to your local model over MCP and get a short digest back.

### Eyes

- An optional helper that looks at your screen and gives short tips in a side panel. Off until you turn it on; it only gives tips and never clicks or types; password managers and sign-in windows are skipped; pictures stay in memory unless you ask to keep them; a cloud model gets your screen only with explicit permission.

### Extras

- A terminal view (`trigami tui`) with the same safety settings.
- MCP tool servers, extensions, and a usage dashboard.

### Licensing and extensions

- **Settings > License** (and `/license` in the terminal view) shows your plan, the version and build, when your updates end and which PCs use the license. Enter a key, start the 14-day trial, buy or renew, or move a license to another PC. Pro is a one-time license: you keep your version forever, and a year of updates is included. The free version is the complete coding assistant; Pro adds the full phone console, full web browsing and the administrator helper; approval pings on your phone stay free. The free core never depends on a license, and until licensing is switched on in a build, every extra is unlocked.
- Licenses are checked with a signature, work offline for 30 days between checks, and never turn off the free core, a safety rule or an approval card.
- **Extensions kit (API 2).** Extension code runs in a separate, confined process. New: read-only panels, model endpoints you add with one click, official extensions that carry a signature, Remove in Settings > Extensions, a template and two examples.

### Known limits

- The command sandbox is built for Windows and Linux; on a Mac, shell commands ask each time.
- Eyes is Windows only.
- The first start after install takes about 10 seconds while Windows scans the program; later starts take about a second.
- An unsigned build shows a Windows SmartScreen warning until Windows learns the file; verify the SHA-256 value listed with the download.
- Commands you approve run with your full user rights. The permission gate is not a sandbox for them.
