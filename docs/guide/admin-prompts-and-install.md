# Administrator prompts and the install setting

This page lists the few times Windows asks for administrator approval and how to avoid or undo each one. Trigami is built to run without administrator rights. Installing it, running it, using models, jobs, the browser and Eyes never need them. Windows asks for approval (the shield prompt, "User Account Control") in only a few places, always for something you started and always with a button you press yourself. Trigami never raises its own rights in the background.

## When Windows asks

| What you did | Why Windows asks | What it changes | How to undo it |
| --- | --- | --- | --- |
| Pressed **Set up network blocking** (Settings, Safety, **Sandbox and folders**), or ran `trigami sandbox-network install` | Adding network filters needs administrator approval. | Adds Windows Filtering Platform filters that match only commands run inside Trigami's sandbox. They do not touch your Windows Firewall rules, Remote Desktop or any other program. | **Remove the network block from this PC** (asks once more), or `trigami sandbox-network remove`. Run it before uninstalling Trigami. |
| Ran the firewall line that sharing shows (**Copy the line**) in an administrator PowerShell | Opening a firewall port needs administrator rights. Trigami never changes your firewall itself. | Opens only the private network profile, only the address and only the port you chose. | Delete that firewall rule in Windows Security. |
| Chose **Approve at the PC** for a tool install with **Install new tools for** set to Everyone on this PC | Installing for all accounts needs administrator approval. | Installs that one tool (winget) for every account. | Uninstall the tool in Settings, Apps. |
| Pressed **Install** or **Remove** on the **Admin helper** row (Settings, Advanced, **Installing tools and logs**) | Adding or removing a Windows service needs administrator approval. | Adds (or removes) the Trigami Admin Helper service and its folders in Program Files and ProgramData. | **Remove** on the same row. |
| Uninstalled Trigami while the network block is still set up | Removing the filters needs administrator approval. | Removes the filters. | Decline the prompt and the filters stay; turn the switch off first to avoid it. |

The installer itself installs for your user only (`%LOCALAPPDATA%\Programs\Trigami`) and does not ask for administrator approval.

## Why this design

Safe mode confines files from the first start without any administrator step. Only the optional network block needs one approval, and the Safety screen says plainly while it is not set up that commands can still reach the internet (though they cannot leave your project folder).

If you are asked for administrator approval at any other time, something unexpected is happening. Say no and read the Activity log.

## The install setting

When a project needs a tool that is not on the PC (C# and .NET 8, Node.js, Git, Inno Setup), Trigami asks first with a card, then installs it itself. Where it installs is one setting: **Settings, Advanced, Installing tools and logs, Install new tools for**.

- **Just me** (the default): new tools go into your own user folders and Windows never asks for administrator approval. .NET 8 comes from Microsoft's own `dotnet-install.ps1` (Trigami checks that the script is signed by Microsoft before running it) into `%LOCALAPPDATA%\Microsoft\dotnet`; Node.js is the official zip from nodejs.org, checked against its published SHA-256 list; Git is the portable MinGit (Trigami also ships one, used when the PC has none); Inno Setup uses `winget --scope user`. Project commands find them on their PATH.
- **Everyone on this PC**: the tool is installed for all accounts with winget, and Windows asks for approval on the screen. Before it starts, Trigami stops and shows a card titled **Windows will ask for administrator approval** (and sends the same question to your phone if one is connected) with three buttons:
  - **Approve at the PC**: start the install now; somebody answers the Windows prompt on this PC's screen.
  - **Install just for me instead**: use the Just me way for this install.
  - **Skip**: do not install it; Trigami builds another way (for example in Python).
  Braveheart cannot answer Windows' own administrator prompt. Trigami's own administrator card follows the Braveheart line "Ask before Trigami's administrator actions".

**A command that asks for administrator approval on its own** (for example an installer the assistant runs) no longer hangs silently. When Trigami sees a Windows administrator prompt waiting on the screen during a command, it shows the same card. Approve at the PC keeps waiting; the other two stop the command and tell the assistant to use a per-user install or another way. While the prompt is open the run's status says "Waiting for a Windows admin prompt". If you stopped the command, choose No on the Windows prompt if it is still there (or leave it; it closes by itself after about two minutes).

**The admin helper (optional).** Settings, Advanced, Installing tools and logs, **Admin helper** installs a small Windows service, once, with one Windows prompt. After that, an "Everyone on this PC" install of a tool on its short, fixed list (the .NET 8 SDK, Node.js LTS, Inno Setup, Git) needs only your click on the card **Install with the admin helper**, with no Windows prompt each time. The helper downloads a fixed installer from the vendor, checks its SHA-256 and its signature, runs it and writes every install and every refusal to its log. It never runs anything the assistant writes, and commands in Trigami's sandbox cannot reach it. **Remove** in the same place takes it away (one more Windows prompt). Your click is a convenience check, not a lock against other programs running as you; what keeps it safe is the fixed list and the checked installers. Details: `docs/ADMIN_HELPER.md`.

Trigami itself never runs as administrator. If it is started that way, it shows "Trigami is running as administrator; close it and start it normally" and installs nothing.

What is also true about installing software:

- With the command sandbox **on**, a command run by the assistant cannot write into your Python's own folder, so `python -m pip install` into the system Python cannot change it (it is blocked, or you are asked).
- With the sandbox **off** (or under Braveheart), `python -m pip install` can write into the folder of the Python it runs, as it always could.
- Anything that installs a program system-wide needs your approval card, and Windows may add its own administrator prompt. Read the card.
