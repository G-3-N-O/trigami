# Wisdom: lessons that keep it from repeating a mistake

Wisdom is a bank of short lessons: "this went wrong, this works". Trigami shows a lesson to the model as advice only when it matches: the question, a command about to run, or an error. Only pinned lessons and lessons that have already helped are in the prompt at the start of every task; a new lesson without a track record waits for a match. A lesson for another software version than the one in the task is left out. A lesson is advice only. It never changes what the assistant is allowed to do, and it never skips an approval.

## Where lessons come from

- **The assistant**, after a fix worked or after a retry. These wait for you unless you let Trigami approve them (see below).
- **You**, with **/wisdom** in a chat: `/wisdom robocopy skipped my folders -> add the E switch`. One line with no arrow is the fix. It is saved and used at once, and is never sent to the model as a task. The terminal view has the same command. From another device a typed lesson waits for your OK.
- **Save correction**, under any answer and on a failed step: say what was wrong and what is right, and optionally the software and version. It is used at once, and the lessons that run was shown get a thumbs down.
- **Packs** from someone else (below).

## Thumbs

**Helpful** and **Not helpful** under an answer move the score of every lesson that was shown in that task, once per answer. Lessons that keep being shown without helping are retired: kept on file, never shown, listed under Archived with a "Retired" mark. Restore brings one back.

## The Wisdom screen

The screen opens on one line that says where things stand: "Wisdom is on · Trigami approves safe lessons itself · 3 waiting for your OK". **Wisdom settings** next to it opens **Settings > Wisdom and memory**, where the Wisdom settings live (see below). Under the line are the tabs:

- **Waiting for your OK (N)**: everything that needs you, lessons first with **Approve all N lessons** at the top, then the skills, each with **Open to review**. The screen opens here when anything waits, and on **Lessons** when nothing does. The notice "lessons wait for your OK" opens this tab.
- **Lessons**: your approved lessons. Each card has a **Problem** line and a **Fix** line, and one small line: where it applies ("Every project", "This project") and where it came from ("you wrote it", "Trigami learned it from a retry", "from your correction"). A lesson approved from a device on your home network says "Approved from your home network". The counters ("used 4 times, helped 3") appear once a lesson has been used. **Pin** keeps a lesson in every prompt for its scope (at most 10 per project, shared with pinned notes); **Edit** also changes the software, version and search words; **Delete** removes it.
- **Skills**: saved how-tos (see the Skills help page).
- **Built in**: the starter lessons. You can switch each one off.
- **Archived**: lessons that were set aside, including retired ones.
- **Changes**: everything Trigami did by itself (approvals and tidy-ups), each with **Undo**.

At the bottom, one closed row, **Export, import and tips**, holds Export list, Export pack, Import pack, the lesson counts, the size on disk, and **Right on the first try** (the share of tasks over the last 7 and 30 days that needed no failed step, correction or thumbs down).

If something cannot be done from the device you are on, the message appears just above the list you were using and says what to do. When the fix is a setting, there is one button that opens it, for example **Open Phone and alerts** when approving from another device needs your phone connected first.

## Let Trigami approve its own lessons

Find this in **Settings > Wisdom and memory**.

- **Off**: every lesson waits for you.
- **Safe ones only** (the default): a lesson is approved by itself only when a test or a retry proved the fix, and the task read nothing from the web or another computer.
- **All**: any lesson that passed the safety checks.

Each automatic approval appears under Changes. Imported lessons are never approved automatically.

These settings can only be changed from this computer's own screen. If one is changed outside the screen (for example by editing the database), Trigami ignores that change, turns automatic approval off, and the Wisdom screen shows a warning until you set it again in Settings.

## Size

**Lessons to keep** (in **Settings > Wisdom and memory**) is 2,000, 10,000 or 50,000. When there are more, the least helpful are archived, never deleted. **Export, import and tips** on the Wisdom screen shows how much disk space Wisdom uses.

## Packs

**Export pack** lets you tick verified lessons and saves just their wording to a file: no scopes, counts, approvals or Memory. **Import pack** reads such a file (at most 500 lessons and 1 MB). Every imported lesson is checked and arrives **waiting for your OK**, so you read it first. A pack never contains Memory, notes or pictures.

## Approving from another device

Off by default. When you switch it on (from this computer, in **Settings > Wisdom and memory**), a lesson can be approved from another device only after you tap Approve on your phone through Telegram, which shows exactly what is being approved. If the phone is not connected yet, the screen says so and **Open Phone and alerts** takes you to where you connect it.

## Approve all

When lessons are waiting, **Approve all N lessons** at the top of the **Waiting for your OK** tab approves them in one go after you confirm. Trigami sends them in groups and skips any lesson that looks like a command or a script file; those you open and approve one at a time, and the screen tells you how many were skipped. The Wisdom settings (Use Wisdom, Let Trigami approve its own lessons, Lessons to keep, Allow approving lessons from other devices, and Draft skills after multi-step tasks) are all in **Settings > Wisdom and memory**. With **Trust devices on my home network** on (Settings > Safety), a device on your home network can approve here without the phone tap.

## Defaults

Learning is on from the first start, on a new install and after an upgrade. You can switch each of these off:

- **On:** Wisdom (lessons are used and learned), Memory and recall, skills offered when one fits, "Draft skills after multi-step tasks", the short review after a task, and the when-stuck ladder.
- **Approving its own lessons:** "Safe ones only" (see above).
- **Off until you switch them on:** approving lessons from another device, turning machines on from other devices, "own hardware" for a model, trusted cameras (none), and "Allow getting past bot checks".
- **Private mode** switches learning off for that chat: nothing is looked up, saved or drafted.

## Privacy

With Braveheart on and the line "Protect Trigami's own settings, spending limits and activity record" turned off, the assistant can read and change Trigami's own lesson and memory files, including the chat index and reference pictures, like any other file on the computer. With the line on (the default), it cannot.

Wisdom is stored on this computer in its own database, kept apart from Memory. Nothing is saved in Private mode. Switch Wisdom off and nothing is looked up or saved; your lessons stay.
