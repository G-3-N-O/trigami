# Changes made outside Trigami (the tripwire)

Trigami keeps a signed record of what it saved itself: your lessons, skills, notes, saved pictures, trusted cameras, and a few sensitive settings (Let Trigami approve its own lessons, Draft skills after multi-step tasks, the Wisdom on/off switch and the self-review setting, the switches for other devices, a model's "runs on my own hardware" mark, and the machines you turned on). Each time Trigami saves one of these, it adds a line to that record. When Trigami starts, and again before it uses an item where it can, it checks the item against the record.

If a lesson, skill, note, picture or camera was added or changed by something other than Trigami (a program, a script, a person editing a file by hand), Trigami does not use it. It waits under **Changed outside Trigami** (a banner at the top of the window) with two buttons:

- **Approve**: you read what it is and it is fine. Trigami trusts it from now on, but only if it is still exactly what you were shown. (A lesson or skill still has its own OK on its own screen before the assistant is shown it.)
- **Delete**: remove it. For a setting, **Delete** puts back the last value Trigami itself wrote.

When the check cannot be made (the record is unreadable or was wiped), Trigami fails toward holding: settings, switches, model marks and machines read as their safe or last recorded values, and nothing is trusted until you say so. A setting that was changed or deleted outside Trigami reads as the last value Trigami wrote (or a safe one) until you approve it. A model's "own hardware" mark that Trigami did not record counts as off. A machine that was switched on outside Trigami is not used.

Approving or deleting a setting, a camera, a saved picture, an "own hardware" mark, a machine, or anything that has scripts or commands works from this computer's own screen only. A plain lesson, skill or note can also be approved from another device if you turned on "Allow approving lessons from other devices", with a tap on your phone.

## It stays quiet when nothing is wrong

Normal use, imports done in Trigami, and the first start after an upgrade do not raise alarms:

- **Restored from a backup**: if the whole store looks older than Trigami remembers (you restored a backup), you get one question: "This looks restored from a backup. Trust it?"
- **A home recreated at the same path** (a reinstall, a copy put back): the record is not there but this computer remembers one, so it asks once to trust what is there.
- **Returning from Trigami 1.12.0**: that version has no tripwire. When you return to this one, the items it changed in the meantime are listed as one question with each item shown (and a Delete for each): "Changes were made while an older Trigami version ran. Trust them?" They are held back until you answer.

## What this is, and what it is not

This is a tripwire for **ordinary tampering**. It is **not a guarantee**. Anyone or anything with the access of this Windows account can read the same keys Trigami uses, so it can defeat the tripwire, and a determined program can forge anything the tripwire checks. Without an operating system secret store on this computer, the record is kept in Trigami's database only, which is weaker still (the banner says so). A check made a moment after a change can also miss it: a flagged item is caught the next time the check runs (at start and about every half second of use for what a run reads).

It does not change what Braveheart allows, blocks or asks (its restriction lines). With Braveheart on, the assistant runs commands without asking, and the tripwire will not stop that; it only tells you afterward that something changed.
