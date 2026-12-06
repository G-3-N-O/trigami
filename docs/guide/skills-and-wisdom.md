# Skills and Wisdom: what Trigami learns and keeps

Trigami can remember what worked. **Wisdom** is a bank of short lessons: "this went wrong, this works". A **skill** is a saved how-to with steps. Both are advice for the model. They never change what the assistant is allowed to do, and they never skip an approval. Everything is stored on this computer. Open **Wisdom** in the sidebar to see them. The lessons and skills are separate from **Memory** (the short notes Trigami keeps between chats; see Settings > Wisdom and memory).

## Wisdom: lessons

Trigami shows a lesson to the model only when it matches: the question, a command about to run, or an error. Pinned lessons and lessons that have already helped are in the prompt from the start of a task. A lesson for another software version than the one in the task is left out.

### Where lessons come from

- **The assistant**, after a fix worked or after a retry. These wait for you unless you let Trigami approve them (below).
- **You**, with `/wisdom` in a chat: `/wisdom robocopy skipped my folders -> add the E switch`. Text with no arrow is taken as the fix. It is saved and used at once and is not sent to the model as a task.
- **Save correction**, under any answer and on a failed step: say what was wrong and what is right, and optionally the software and version. It is used at once.
- **Packs** from someone else (see Packs, below).

### Thumbs

**Helpful** and **Not helpful** under an answer move the score of every lesson shown in that task. Lessons that keep being shown without helping are retired: kept on file, never shown, and listed under **Archived** with a "Retired" mark. **Restore** brings one back.

### The Wisdom screen

The top line says where things stand, for example "Wisdom is on · Trigami approves safe lessons itself · 3 waiting for your OK". **Wisdom settings** opens **Settings > Wisdom and memory**. The tabs are:

- **Waiting for your OK (N)**: everything that needs you, lessons first with **Approve all N lessons**, then skills, each with **Open to review**. The screen opens here when anything waits.
- **Lessons**: your approved lessons. Each has a **Problem** line and a **Fix** line. **Pin** keeps a lesson in every prompt for its scope (at most 10 per project, shared with pinned notes). **Edit** changes the text, software, version and search words. **Delete** removes it.
- **Skills**: saved how-tos (below).
- **Built in**: the starter lessons. You can switch each one off.
- **Archived**: lessons set aside, including retired ones.
- **Changes**: everything Trigami did by itself (approvals and tidy-ups), each with **Undo**.

One closed row at the bottom, **Export, import and tips**, holds Export list, Export pack, Import pack, the lesson counts, the size on disk and **Right on the first try** (the share of tasks over the last 7 and 30 days that needed no failed step, correction or thumbs down).

### Wisdom settings

Open **Settings > Wisdom and memory**. These can be changed only at the computer Trigami runs on.

| Setting | Choices |
| --- | --- |
| **Use Wisdom** | On (default) or off. Off means nothing is looked up or saved; your lessons stay. |
| **Let Trigami approve its own lessons** | **Off**: every lesson waits for you. **Safe ones only** (default): a lesson is approved by itself only when a test or a retry proved the fix and the task read nothing from the web or another computer. **All**: any lesson that passed the safety checks. Imported lessons are never approved automatically. Each automatic approval appears under **Changes**. |
| **Lessons to keep** | 2,000, 10,000 or 50,000. Above that, the least helpful are archived, never deleted. |
| **Allow approving lessons from other devices** | Off by default. See "Who can approve". |
| **Draft skills after multi-step tasks** | See "Drafting a skill". |

### Approve all

On the **Waiting for your OK** tab, **Approve all N lessons** approves them after you confirm. Trigami skips any lesson that looks like a command or a script file; open those and approve them one at a time. The screen tells you how many were skipped.

### Packs

**Export pack** lets you tick lessons and saves just their wording to a file (no scopes, counts, approvals, Memory or pictures). **Import pack** reads such a file (at most 500 lessons and 1 MB). Every imported lesson is checked and arrives waiting for your OK, so you read it first.

## Skills

A skill is a small folder with a how-to in a file called SKILL.md: when it helps, the steps, and how to check that it worked. It may also hold notes, templates and examples. When a task matches a skill, Trigami offers the assistant its name and one line, and the assistant can open it to read the steps.

### Scripts never run by themselves

A skill may contain scripts or steps written as shell commands. Trigami never runs them on its own. To use one, the assistant has to write it into your project and run it like any other command, and then the usual approval applies. The Skills tab marks such a skill **Contains scripts** or **Contains commands**. Approve it only after reading them.

### The Skills tab

Open **Wisdom** and choose **Skills**. Each skill shows its status (waiting for your OK, approved, retired or archived), where it came from (you, made by Trigami, or imported), a score, whether it is pinned, and anything the safety checks found. Open a skill to see its files. Every file is shown as plain text, so nothing in it can run.

- **Approve**: a skill waits until you approve it, and nothing waiting is ever shown to the assistant.
- **Edit SKILL.md**: change the description, search words and text. A text-only skill you edit here stays approved. One with scripts or commands, or any imported one, waits for Approve again.
- **Pin**: a pinned skill is always offered when it applies to the project.
- **Retire** stops using it and keeps the files. **Delete** removes it for good, after you confirm.
- **Export zip** downloads the skill folder. **Import** reads a zip you choose, or a folder or zip path you type on this computer. It never downloads anything from the web.
- **Restore** brings an archived skill back. **Changes** at the bottom lists what Trigami did by itself, with **Undo**.

If a skill's files change after you approved it, it goes back to waiting and is not used until you approve it again.

### Making a skill

1. In a chat, type `/skill name: one-line description`.
2. Add the steps on the next lines (Shift+Enter for a new line; in the terminal view write `\n` between the lines). A name is lowercase letters, digits and hyphens.
3. Press Enter. It is saved at once and not sent to the model.

`/skill name` on its own opens that skill on the Wisdom screen. Under a finished task, **Save as skill** opens a form already filled in from the task and the tools it used. Change it, then save.

### Drafting a skill

After a task that ended well and took several different steps (or hit an error and recovered), Trigami can make one short, separate call to the same model, asking whether the steps are worth saving. It sends only a summary: your request and the steps that worked (commands and file names, never file contents or command output), with no Memory text. If the model decides it was a one-off, nothing is saved and the card under the task says why. A draft always waits for your OK.

Choose when this happens in **Settings > Wisdom and memory > Draft skills after multi-step tasks**:

- **On** (default): Trigami drafts when the computer is idle after the task. A card under the task links to the draft.
- **Ask me each time**: a card asks "Save this as a skill?". **Draft it** starts the pass. **Not now** hides the card.
- **Off**: no drafting.

At most 5 drafts a day, and none while 10 are waiting for your OK. Nothing is drafted in Private mode, and a task that used a fallback or helper model is not summarized.

### Approve all (skills)

**Approve all (N)** under Skills approves every waiting skill that has no scripts or commands and was not imported, after you confirm. Skills with scripts, imported skills and skills drafted from outside content are never included.

### Imported skills

An imported skill is checked on the way in (no links that escape the folder, no hidden or odd characters, no secrets, size limits) and arrives waiting, marked imported. Read it first. It is never approved automatically.

### What Trigami tidies up

Skills the assistant drafted itself (not yours, not imported, not pinned) are watched. A skill nobody has opened for 14 days is marked unused. After 30 days it is archived. Nothing is ever deleted by Trigami. Each step is listed under **Changes** with **Undo**.

### The built-in skill

Trigami ships with one skill of its own, **office-documents**: how to make, edit and check Word, Excel and PDF files. It is listed marked **built in** and cannot be edited, retired, deleted or pinned. It is offered to the assistant only when Word, Excel, PowerPoint or LibreOffice is installed. If you already have a skill with that name, yours is used.

## Who can approve

From this computer's own screen you can approve any lesson or skill. From another device (a remote page or your phone's page), approval works only if you switched on **Allow approving lessons from other devices**, and then only after you tap Approve on your phone through Telegram, which shows exactly what is being approved. If the phone is not connected yet, the screen says so and **Open Phone and alerts** takes you to the setup. With **Trust devices on my home network** on (Settings > Safety), a device on your home network can approve text-only lessons and skills you did not import without the phone tap. A skill with scripts or commands, and every imported skill, can be approved only at the computer Trigami runs on. Editing, importing, deleting, pinning and Undo are for this computer only.

## Privacy

Wisdom and skills are stored on this computer, in Trigami's own folder, apart from Memory. Nothing is sent anywhere. An export holds only the lessons or the skill's own files. **Private mode** switches learning off for that chat: nothing is looked up, saved or drafted. With Braveheart on, the assistant can read Trigami's own lesson and memory files like any other file on the computer.

## Related

- [The fallback model](fallback-model.md): lessons are used before anything is handed to a stronger model.
- [Safety settings and Braveheart](safety-and-braveheart.md)
