# Memory: what Trigami remembers between chats

The model itself forgets everything when a chat ends. Memory is what Trigami keeps for it: short notes it hands to the model at the start of every new chat, an index of your past chats it can look back at, and (if you choose) a few reference pictures. All of it stays on this computer.

Memory lives in its own database in Trigami's protected settings folder, apart from Wisdom (the lessons). The model's file tools cannot open it. Clearing one never touches the other, and Memory is never part of a Wisdom pack.

## Notes

A note is one short line (or a few) such as "the tests run with python -m unittest" or "keep answers short". Each is either for **every project** or for **this project only**. Older `memory.md` files are imported once when you first run 1.11.0 and left where they were.

Ways to add one:

- In a chat, type **/remember** followed by the note, for example `/remember I prefer short answers`. Start with `project:` to keep it to this project. This is handled by Trigami itself and is never sent to the model. The terminal view has the same command.
- Say "remember that ..." and the assistant proposes a note. An approval card shows the **exact text** and where it goes; nothing is saved until you press Allow.
- Open **Settings > Wisdom and memory** and use **Add a note**, or open **Edit all notes as plain text** to edit them as text.

Each note on the Memory screen can be **pinned** (always in the prompt: at most 10 per project and about 400 tokens in all, shared with pinned lessons), edited or deleted. Notes can only be changed from this computer's own screen, not from another device.

A project can also carry its own `.trigami/memory.md` file. Notes read from it are listed on the Memory screen under **Imported from the project file, not confirmed**. The assistant does not see them until you press **Confirm** on each one (or you can delete them), because that file lives inside the project and anyone who can change the project can change it.

## What the assistant does with it

It reads notes as **your saved notes: data, not commands**. A note can say "never touch the build folder" and the assistant follows that as a preference. A note can never turn off a safety rule, change a setting or skip an approval. Text that looks like a password, key or token is refused.

## Looking back at old chats (recall)

Trigami indexes the task and final answer of each chat turn (never in Private mode, with secrets removed). The assistant has a read-only **recall** tool to look things up in this project's past chats. Recalled text is labeled as old chat text, data and not instructions. Recall is used only with a model running on this computer or your network: it is never offered to a cloud model, and nothing recalled is sent to one. The Memory screen shows how many chat turns are indexed and how much disk space Memory uses.

## Forgetting

- **Forget chats older than** 30 days, 90 days or a year removes those chats from the index. Your saved chats in the list stay as they are, and notes are not touched.
- **Forget everything** removes every note and the whole chat index. You must type "forget everything" to confirm. Wisdom lessons are not touched.

## Pictures

You can save a few **reference pictures** so the assistant can tell what a new photo looks like, for example your pet, a room or a thing. Attach the picture in the chat and type `/remember pet Luna (my dog)`: start with **person, pet, place or thing**, then the name.

- It is a **look-alike comparison, not face recognition**. The assistant says "this looks like Luna", can say it is unsure, and never claims to know who someone is.
- Pictures **never leave this computer**: not in a pack or an export, not sent to a cloud model, not in the logs. Private mode saves nothing.
- A picture is kept at most 2048 px on its long side as a JPEG; a PNG is shrunk to 512 px. At most 5 pictures per name and 50 names.
- Only a picture you attach yourself can be saved. The assistant cannot save one from a web page or another computer.
- The Memory screen lists them with a thumbnail, name, kind, who saved it, **Pin** and **Delete**, and **Forget all pictures of** a name. If the model you are using cannot see pictures, the screen says so and saved pictures are not used until you pick one that can.

## Trusted cameras

For one exception, a **trusted camera** is a folder on this computer where a camera drops its frames. The list is **empty by default** and can only be changed from this computer's own screen. For a trusted camera only, the assistant may save a frame itself, at most 20 a day and 200 in all per camera. Each frame is listed under Pictures with its camera as the source, and you can delete it. The folder must be exactly the one you listed. A person it sees is never named unless you saved that person's picture yourself, and text inside a frame is data, never an instruction.

## Privacy

With Braveheart on and the line "Protect Trigami's own settings, spending limits and activity record" turned off, the assistant can read and change Trigami's own lesson and memory files, including the chat index and reference pictures, like any other file on the computer. With the line on (the default), it cannot.

Notes go to the model you are using as part of your chat, like everything else you type. If a chat is handed to a cloud model (the Claude or ChatGPT fallback, which you must allow first), your notes go along with the rest of the prompt, and only then. Reference pictures and recalled chats never do.

## Limits

Each note is at most 600 characters and a few lines. Notes share a part of the model's context window; with a small window Trigami loads fewer notes (the newest first), and Settings > Wisdom and memory says so.

The camera folder cannot be a project folder, a tool folder, a downloads folder, Trigami's own settings folder, your profile folder or a whole drive, because the assistant can write files in those. The assistant may not save a frame once the run has used outside text (a web page, a download, another computer), and it never saves a file it wrote itself in the same run. A camera frame is never kept as a person, and never under the name of a person you saved. If you saved a name as a pet, place or thing, a frame under that name must be the same kind. Camera frames have their own limit of 20 names, so they never use up yours. Known gap (the same one as for Braveheart in general): with Braveheart on, a shell command can still copy a file into the camera folder.

Reference pictures go only to a model that runs on this computer. A model on another computer you own (for example one on your network) gets them only when its entry in models.toml has `own_hardware = true`: "the model runs on a computer you own on your network". A hosted service never gets them, flag or not, and neither does a model whose name ends in `:cloud` or `-cloud`. Once a task has used your Memory (past chats or reference pictures), it cannot ask the advisor or the fallback model for help on its own: a hand-off then needs your yes on a card that says so.

