# Skills: saved how-tos the assistant can use

A skill is a small folder with a how-to in a file called SKILL.md: when it helps, the steps, and how to check that it worked. It can also hold notes, templates and examples. When a task matches a skill, Trigami offers the assistant its name and one line, and the assistant can open it to read the steps. A skill is advice, like a lesson: it never changes a setting, a rule or an approval, and it never skips a question.

## Scripts are never run by themselves

A skill may include scripts (a file under scripts/, or any file that is code) or commands (steps written as shell commands or code blocks). Trigami never runs them on its own. The assistant can read a script, but to use one it has to write it into your project and run it like any other command, and then the usual approval applies. The Skills tab marks such a skill **Contains scripts** or **Contains commands**.

## The Skills tab

Open **Wisdom** and choose **Skills**. Skills that wait for your OK are also listed on the first tab, **Waiting for your OK**, under the lessons, each with **Open to review**. The Skills tab shows each skill with its status (waiting for your OK, approved, retired or archived), where it came from (you, made by Trigami, or imported), a score, whether it is pinned, and anything the safety checks found. Open a skill to see its files. Every file is shown as plain text, never as a web page, so nothing in it can run.

- **Approve**: a skill waits until you approve it, and nothing waiting is ever shown to the assistant. If it contains scripts or commands, the screen says so: approve it only after reading them.
- **Edit SKILL.md**: change the description, search words and the text. A text-only skill you edit here stays approved; one with scripts or commands, or any imported one, waits for Approve again.
- **Pin**: a pinned skill is always offered when it applies to the project.
- **Retire**: stop using it, keep the files. **Delete** removes it and its files for good, after you confirm.
- **Export zip** downloads the skill folder. **Import** reads a zip you choose, or a folder or zip path you type on this computer. It never downloads anything from the web.
- **Changes** at the bottom lists what Trigami did by itself, with **Undo**. **Restore** brings an archived skill back.

## Making a skill

- In a chat, type `/skill name: one-line description`, then the steps on the next lines (Shift+Enter for a new line). It is saved at once and never sent to the model. In the terminal view, write `\n` between the lines. A name is lowercase letters, digits and hyphens.
- `/skill name` on its own opens that skill on the Wisdom screen (the terminal view shows a short summary).
- Under a finished task, **Save as skill** opens a form already filled in from the task and the tools it used. Change it, then save.
- Trigami can also draft a skill by itself after a task that took several steps (see the next section). A draft always waits for your OK.

## The draft pass after a task

When a task ends well and took several different steps (or hit an error and recovered), Trigami can make one short, separate call to the same model that did the task, asking whether the steps are worth saving as a skill. It sends only a summary of what the task did: your request, and the steps that worked (the commands and file names, never the contents of files or the output of commands), plus no Memory text. If the model decides it was a one-off, nothing is saved and the card under the task says why. A skill it does write is saved waiting for your OK, whatever you set for approving lessons by itself, and the same safety checks run as for any skill.

Choose when this happens in **Settings > Wisdom and memory**, under **Draft skills after multi-step tasks**:

- **On** (the default): Trigami drafts when the computer is idle after the task. A card under the task tells you what it drafted, with a link to open it.
- **Ask me each time**: a card under the task asks "Save this as a skill?". **Draft it** starts the pass; **Not now** hides the card. If a task is still running, you are told to finish it first.
- **Off**: no drafting. Switching off the skill tool in the tool list does the same.

At most 5 drafts a day, and none while 10 are waiting for your OK. The setting can only be changed at the computer Trigami runs on; another device sees it grayed out. Nothing is drafted in Private mode, and a task that used a fallback or helper model is not summarized.

## Who can approve

From this computer's own screen you can approve any skill. From another device (a remote page or your phone's page), only a text-only skill you did not import can be approved, and only if you switched on **Allow approving lessons from other devices** (Settings > Wisdom and memory) and then tap Approve on your phone through Telegram. If the phone is not connected yet, the screen says so and **Open Phone and alerts** takes you to where you connect it. A skill approved from a device on your home network (see Trust devices on my home network in Settings > Safety) is marked "Approved from your home network"; only text-only skills you did not import can be approved that way. A skill with scripts or commands, and every imported skill, can only be approved at the computer Trigami runs on: the other device is told "Approve this at the computer Trigami runs on". A skill you type from another device is saved waiting. Editing, importing, deleting, pinning and Undo are for this computer only.

If a skill's files change after you approved it, it goes back to waiting and is not used until you approve it again.

## Approve all

On the **Waiting for your OK** tab, **Approve all (N)** under Skills approves every waiting skill that has no scripts or commands and was not imported, after you confirm. Skills with scripts, imported skills and skills drafted from outside content are never included: open those one at a time. The button is hidden on a device that cannot approve without the phone. The Draft skills setting is in **Settings > Wisdom and memory**.

## Imported skills

An imported skill is checked on the way in (no links that escape the folder, no hidden or odd characters, no secrets, size limits) and arrives waiting, marked imported. Read it first. Imported skills are never approved automatically.

## What Trigami tidies up

Skills the assistant drafted itself (not yours, not imported, not pinned) are watched. A skill nobody has opened for 14 days is marked unused; after 30 days it is archived. Nothing is ever deleted by Trigami: archived skills are listed on the Skills tab and Restore brings one back (it is approved again only if its files are exactly as you approved them). Each of these steps is listed under Changes with an Undo.

## Built-in skills

Trigami ships with one skill of its own, **office-documents**: when to use the make_spreadsheet, make_document and make_slides tools (first, for every new file) and how to edit, convert and check Word, Excel, PowerPoint and PDF files (with XlsxWriter, python-docx, python-pptx and openpyxl as a fallback, or with Office itself when it is installed). It is listed on the Skills tab marked **built in**, counted apart from yours, and read only: it cannot be edited, retired, deleted or pinned, and its name is reserved. It is offered to the assistant only when Word, Excel, PowerPoint or LibreOffice is installed, and a short line about what is installed is added only when your task is about documents. Its files are checked against a fingerprint that shipped with Trigami; if they were changed, it is not used and the Skills tab says so (reinstall Trigami to get it back). Trigami never runs its template scripts. If you already had a skill of your own with that name, yours is used and the list says so.

## Privacy

Skills are stored on this computer, in the protected lessons folder under Trigami's own home folder, apart from Memory. Nothing is sent anywhere. An export holds only the skill's own files: no Memory, no lessons, no pictures.
