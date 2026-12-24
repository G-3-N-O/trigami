# Trigami

**Your model, your machine, real work done.**

Trigami is a desktop app that turns an AI model into a careful assistant for code and files. You describe a task, it makes a plan, works inside one project folder you choose, checks its own work, and asks before it does anything risky. The model most often runs on your own computer, so your code and files stay with you.

Trigami does not contain a model. You bring one (a model you run yourself, a model on another computer you own, or a cloud model if you choose). Trigami is the part around the model that keeps it on track and keeps you in control.

## Who it is for

- Developers and tinkerers with a capable PC who want an AI coding assistant that does not send their code to a cloud service and does not bill by the token.
- People who already pay for Claude, ChatGPT or Codex and want to hand routine work to a local model, keeping the paid model for the hard parts. Trigami can act as a worker for those tools.
- Small teams with confidential code or data that cannot go to a third-party service but still want agents, an audit trail and approvals.
- Anyone running a local model who is tired of it looping, claiming it finished when it did not, or asking permission every thirty seconds.

You need Windows 10 or 11 for the installer. macOS and Linux work from source, with fewer features (the command sandbox and the Eyes screen helper are Windows-first).

## What makes it different

- **Local first.** The default planner, the helper models and the web search all work without a cloud account. A cloud model is a tool you may allow, with a monthly dollar cap you set, never a requirement.
- **It checks its own work.** A step counts as done only when Trigami saw evidence: a command ran, a file changed, the tests passed. A model that says "done" after a failed command is sent back to work, and a second look at the real changes can reject a step. One setting, **Check finished work**, has three choices: Off, Standard and Fresh eyes (used unless you choose another one).
- **Long projects, in small pieces.** A goal becomes a list of milestones. Each runs with the project's plan, decisions and file map handed to the model, must pass a check you can read (such as the tests), and is saved to git. A failure goes back to the last good save and tries again. This is how a model with a small memory finishes a project it cannot hold in its head.
- **Limits that grow only when the work earns it.** Runs and jobs have step and time limits. When Trigami sees real progress (a check that passes, files that really changed), the limit goes up; a run that repeats itself gets nothing. See [Step limits](docs/guide/step-limits.md) and [Jobs and milestones](docs/guide/jobs-and-milestones.md).
- **Safety enforced by the program, not by asking nicely.** The rules live in code, not in the prompt. See the next section.
- **An honest record.** Every action goes through one permission gate and is written to an audit log you can read. Refusals are reported, not hidden.

## The safety model, in plain words

This is a tool that runs commands and changes files on your computer because a model asked it to. Treat that seriously. Trigami is built so that a confused or misled model cannot do much damage, but it is not magic.

- **One project folder.** By default the assistant can read and change only the project folder you pick. You can add more folders, each read-only or read-and-write. A few places (Trigami's own settings, your credential folders) are always off limits.
- **A permission gate.** Plainly harmless commands run by themselves. Anything else shows you an approval card that says exactly what it wants to do and why it is asking. No answer in time means no.
- **A command sandbox.** On Windows the operating system itself confines the commands the assistant runs, including test runs. It is on by default. It can also block those commands from using the network (this needs one administrator approval, once).
- **Web access is limited.** Reading the web is GET-only by default, with a size cap. The built-in page reader asks before it reaches your own computer or home network, and the browser refuses those addresses. A real browser is used only when a page needs one, and only to the level you allow.
- **Keys stay out of files.** Trigami stores only the name of the environment variable that holds a key. Commands the assistant runs see only a short list of harmless environment variables.
- **The model cannot change the rules.** Settings are read at start-up. Nothing the model does can change them.

The permission gate is not a sandbox against a command you approve: an approved command runs with your full user rights. Read the approval card before you answer yes. If you are unsure, use a disposable folder or a virtual machine.

### Braveheart, explained plainly

**Braveheart** is the "allow everything except the restrictions you kept" switch. When it is on, Trigami stops asking questions and turns off the command sandbox, the folder limits and the web limits, so the assistant can do anything you could do on that computer: delete files anywhere, run programs, send data out, use any key in your environment. A page or file the model reads can steer it into doing harm, and with Braveheart on nothing stops it.

It exists because some people want a model to run a long job unattended on a machine they can afford to lose. Use it only in a disposable folder or virtual machine, and turn it off when you are done. While it is on, a red **Braveheart** badge shows at the top of the window and a red banner stays across the app. Turning it off brings your own settings back. Two things stay blocked even in Braveheart: tools that do not exist, and writes to the files that hold your daily limit for cloud hand-offs (that limit protects your money). Password fields and anything that looks like a payment on a web page still ask you first.

Details: [Safety settings and Braveheart](docs/guide/safety-and-braveheart.md).

## Install

Windows (the supported route):

1. Download `Trigami-Setup-<version>.exe` from the releases page (the project site, trigami.dev, links to it) and check the SHA-256 value listed beside the download (PowerShell: `Get-FileHash .\Trigami-Setup-<version>.exe`).
2. Run it. It installs for your user only and needs no administrator prompt. Windows may show "Windows protected your PC" for a file it does not know yet; choose **More info**, then **Run anyway**, only if the checksum matches.
3. Open **Trigami** from the Start menu. There is also a portable `trigami.exe` that needs no install.

No Python is needed for the installer. To run from source (macOS, Linux, or to develop): Python 3.12 or newer, then `pip install -e ".[gui,tui]"` and `trigami gui`. More in [CONTRIBUTING.md](CONTRIBUTING.md).

## First run

1. Open Trigami. The welcome checklist has three steps: **connect a model**, **choose a project folder**, **keep the safe setting**.
2. Press **Find a model for this PC**. Trigami reads your hardware (nothing is sent anywhere) and suggests an engine and models that fit. It shows exactly what to download and never downloads for you.
3. Install the engine and the model, press **Register this model**, then **Check that it answers**.
4. Press **Fill in a first task**, then **Send**.

Full walk-through: [Getting started](docs/guide/getting-started.md) and [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md).

## Choosing an engine and a model

An **engine** is the program that runs a model (Ollama, LM Studio, the llama.cpp server, Basalt). A **model** is the AI itself. Short version: if you want the least work, use Ollama or LM Studio; if you have a strong NVIDIA card and a lot of memory, Find a model may suggest a bigger setup; with no strong PC, share a model from another computer you own or use a cloud key.

The recommended models, sized by how much graphics memory you have, are listed in **[Recommended models](docs/guide/recommended-models.md)**.

## Use it from your phone or another computer

- **Phone and remote access.** Trigami can serve its window over a private HTTPS address using Tailscale (a free private network between your own devices). Nothing is opened to the internet, approval cards work from the phone, and you can add it to your home screen. Opening Trigami from another computer is free, and so are approvals on your phone through Telegram; the full phone console is part of Pro. See [Remote access](docs/guide/remote-access.md).
- **One strong PC, several computers.** One computer can share its model with your others over your home network or Tailscale. See [Sharing a model](docs/guide/sharing-a-model.md).

## What is inside

- Python 3.12, a short list of required libraries (see `pyproject.toml`), no agent framework.
- OpenAI-compatible servers (Ollama, LM Studio, llama.cpp and others) and Anthropic.
- Built-in tools: shell, read and write files, fetch a page, web search, an optional real browser, and a plan checklist.
- Jobs with milestones, a check for each, and a git save per good milestone.
- Eyes, an optional helper that watches your screen and coaches you (off until you turn it on).
- Worker mode, so Claude Code, Claude Desktop or Codex can hand a small job to your local model.
- Text-mode tool calling for models that cannot call tools natively, with retries on bad output.
- Design record: [DESIGN.md](DESIGN.md).

## Free and Pro

Trigami has two plans. Nothing in Pro makes the free version less safe.

**Free** is the full agent:

- The agent with the safety rules and the approval gate, local and hosted models, jobs with milestones, skills
- Office tools (Word, Excel, PowerPoint), OneDrive and SharePoint folders
- Microsoft 365 mail, calendar and Teams
- Web search and basic web browsing
- Approvals on your phone through Telegram
- Opening Trigami from all your computers
- Eyes, sharing a model between your PCs, extensions and worker mode

**Pro** ($49 once, all updates, up to 3 PCs) adds:

- Your phone: the phone console (live run view, chat, starting tasks from your phone)
- Full web browsing (clicking, filling in and submitting forms, downloads)
- The administrator helper
- Model catalog updates
- PC sync for skills, lessons and settings

## FAQ

**Does Trigami send my code anywhere?** Not by itself. It talks to the model you chose. If that model is on your computer or your own network, nothing leaves. A cloud hand-off happens only if you allow it, shows a cost counter, and in Private mode sends only a short scrubbed question that you approve first.

**Does Trigami check for updates?** Once a day Trigami asks trigami.dev if a newer version is out; nothing about you is sent; switch it off in Settings > About.

**Do I need a graphics card?** For a useful local model, usually yes. Small models run on a CPU slowly. A cloud key or a model shared from another computer you own also works.

**Is it safe to leave running?** With the default Safe profile it asks before anything risky and stops at its limits. Do not leave Braveheart on while you are away unless the machine is disposable.

**Can I add tools like GitHub or a database?** Yes, as MCP tool servers, approved one at a time. Connect servers that do things; use the fallback model for a stronger AI. See [Tool servers](docs/guide/mcp-tool-servers.md).

**Can I use my own browser profile?** You can choose it per project, but read the warning first: the assistant could then act in every site you are signed in to. The default is a fresh empty profile. See [Web browsing](docs/guide/web-browsing.md).

**The installer says Windows protected my PC.** Windows has no reputation for a new file yet. Compare the SHA-256 with the one published beside the download, then choose More info, Run anyway.

**Where are my settings and chats?** In `%USERPROFILE%\.trigami` (set `TRIGAMI_HOME` to move it). Your projects are never touched by uninstalling.

**Which version is this?** Settings > About shows the version and build number. What changed in each version is in [CHANGELOG.md](CHANGELOG.md).

**It looped or stalled.** Cancel the run (Esc), send a smaller task, or try tool mode `text` for small models. See [Troubleshooting](docs/guide/troubleshooting.md).

## Documentation

- [User guide](docs/guide/README.md): one short page per topic, including [Getting started](docs/guide/getting-started.md), [Jobs and milestones](docs/guide/jobs-and-milestones.md) and [Step limits](docs/guide/step-limits.md)
- [Technical reference](docs/REFERENCE.md) and [DESIGN.md](DESIGN.md)
- [Security policy](SECURITY.md), [Contributing](CONTRIBUTING.md), [Code of Conduct](CODE_OF_CONDUCT.md)
- Support and security reports: support@trigami.dev

## License

The open core is MIT licensed. See [LICENSE](LICENSE).

Copyright (c) 2026 G3NO SYSTEMS, LLC.
