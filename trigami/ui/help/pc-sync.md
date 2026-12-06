# PC sync (Pro)

PC sync keeps the same skills, lessons, memory notes and a few settings on all your PCs that have Trigami Pro. It uses a folder you choose, in OneDrive, Dropbox or on a network share. There is no Trigami server and no account.

## Set it up

1. On each PC open **Settings > Wisdom and memory > PC sync**.
2. Paste the same shared folder path (for example a folder inside OneDrive) and press **Use this folder**.
3. Trigami makes a folder named "Trigami Sync" inside it. Each PC writes one small file there and reads the others.

Sync runs when Trigami starts, after each task ends, and when you press **Sync now**. It never runs during a task. **Turn off** stops it on this PC and leaves your data where it is.

## What travels

- Skills. A skill with code arrives **unapproved**: Trigami asks once on each PC before it can run. Approvals never travel.
- Lessons. They arrive as learned, not as "typed by you".
- Memory notes, with a note of where they came from.
- A short list of safe settings.

When two PCs change the same item, the newest change wins. Deleting an item on one PC removes it on the others.

## What never travels

Approvals and "don't ask again", Braveheart and its lines, trust settings, tripwire and audit records, your license, saved logins and secrets, Wisdom signing keys, QuantLink choices and install ID, and the sync settings themselves.

## Safety

Anything that can write to your cloud folder could write to the sync folder, so Trigami checks every item it reads: size, shape, and no file names taken from an item. Nothing runs because of a sync. Without Pro, PC sync is off and the section says so.
