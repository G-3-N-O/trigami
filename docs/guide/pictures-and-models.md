# Pictures, vision models and the camera

You can show Trigami a picture: a screenshot, a photo, a chart. If your main model cannot see pictures, a small second model, called a vision model, can look for it. This page covers sending a picture, adding a vision model, choosing which model answers, and the camera. The same material is in the app under Help, "Pictures and models".

## How it works

By default your main model does everything. When it can see pictures, a picture you attach goes straight to it. When it cannot (many strong coding models are text only), Trigami gives it a tool called **look**. The model asks a question about the picture, the vision model reads it, and the answer comes back as text. The main model then carries on and, for example, fixes the code from an error it could not see.

## Send a picture

- **Paste it.** Copy a picture or a screenshot and press Ctrl+V in the text box. (Windows' own Snipping Tool, Win+Shift+S, puts a screenshot on the clipboard.)
- **Drop it.** Drag a picture file onto the chat.
- **Attach it.** Press the paperclip next to the text box and pick a file.

png, jpeg, gif and webp pictures work, up to six in one message. Before a big picture is sent, Trigami shrinks it so its long side is at most 1600 pixels. The pictures wait above the text box with a small x to remove each one. They are saved in the project's `.trigami/attachments` folder and show in your message.

In the terminal view, type the path of a picture file in your message, for example `fix this error C:\Users\me\shot.png`, and Trigami attaches it.

If no model can read pictures, you see a card that names a vision model worth trying and a button that opens Models. Nothing fails and your message and pictures stay in the box, so you can send them again after setting one up.

## Add a vision model

1. Install Ollama from ollama.com, then run `ollama pull qwen3-vl:4b`. Trigami suggests a size for your memory: 2B under 12 GB of RAM, 4B up to 24 GB, 8B above.
2. Open **Models** in the sidebar and add a model with kind of server `ollama`, the address `http://127.0.0.1:11434` and the model name `qwen3-vl:4b`. Trigami asks the model whether it reads pictures and remembers the answer. You can also set **This model can see pictures** to Yes on the model's entry (or `vision = true` in `models.toml`). **Check now** asks the model itself and may wake it if it is asleep.
3. Open **Models**, then **Advanced**, then **Vision model** to see what Trigami will use.

Any engine works: llama.cpp (`llama-server` with `--mmproj`), LM Studio, Ollama or a hosted API. A hosted vision model sends your pictures over the internet, so Trigami never uses one for the camera and does not use one in Private mode.

## Vision model settings

Open **Models**, then **Advanced**, then **Vision model**.

| Setting | Choices | Notes |
| --- | --- | --- |
| When should it be used? | Off, On demand (default), Always loaded | On demand loads the vision model only when a picture needs it. |
| Which model? | Auto or a name | Auto prefers models that run on the CPU and on this computer. |
| How should the two models share this computer? | Auto, Side by side, Swap models | Side by side keeps both loaded (quick, more memory). Swap steps the main model aside while the vision model works (slower, less memory). Auto looks at free memory. |
| Keep the vision model for this many seconds after use | seconds, default 120, 0 = switch back at once | Matters only when models swap. A waiting main model always ends the wait early. |
| Where does it run? | CPU and RAM (default), Graphics card | A vision model on a graphics card slows the main model by about 40 percent. Trigami asks you to confirm. |

**Models Trigami never swaps out.** A model marked `pinned = true`, a model on a paired computer, and any model Trigami does not start itself (a server you run by hand) stay loaded. With such a main model, Trigami always runs side by side, and the vision model should run on the CPU.

In `models.toml` each model can also say `vision = true` or `false`, `device = "cpu"` or `"gpu"`, `pinned = true`, `memory_gb = 20` and `load_seconds = 12` (a cold start, shown in the picker as "will load, about 12 s").

## Choose the model for your next messages

The model list next to the text box shows each model, whether it sees pictures, and its state: **ready**, **will load, about N s**, or **would unload** another model to make room. Pick one to answer your next messages; the whole chat so far is handed over to it. To change your main model for good, use **Use** on the Models screen.

The pin button next to the list keeps a model: **Pin to this chat** or **Pin to this project**. **Unpin** removes it. A reply from a model other than your main one says so above the reply.

## Switching never stops the work

The run's state (the chat, the plan, job checkpoints) lives in Trigami and not in any model. When models swap you see a short "Switching models" note, requests wait their turn, and the run continues by itself. If the vision model cannot start, the main model is told in plain words and so are you.

## Reference pictures and a model on another computer

Your saved reference pictures (people, pets and places you taught Trigami) go only to a model that runs on this computer, or to one you mark as yours. For a model reached through a paired computer, open **Models**, then the model, then **Advanced**, and turn on **Send reference pictures to this model**. You can do this only on this computer's own screen. The setting belongs to that pairing: if you pair again or point it at another computer, it turns off and you decide again. Turn it on only if that computer is yours. Pictures you attach to a message travel with the message either way.

## A screenshot shortcut

The app has no setting for a screenshot shortcut key. To send a screenshot, take it with Windows' Snipping Tool (Win+Shift+S) or another tool and paste it into the chat with Ctrl+V.

## The camera

In the Eyes panel, **What should it look at?** offers **Webcam (this computer)** and **Phone camera**. Press **Turn camera on**, then use **Snapshot** (one picture and a question) or **Live** (a picture every few seconds). Always:

- The camera is **off** every time Trigami starts and turns on only when you press the button. Your browser also asks for permission.
- A red **Camera on** bar with a **Stop** button shows on every screen while it is on.
- Nothing is saved unless you press **Save this picture**. Closing or reloading the page turns the webcam off.
- Pictures go only to a model on your own computer or network, never to the cloud.
- No tool, no model and no Braveheart setting can turn the camera on.
- The webcam can be turned on only from this computer's own window, so open Trigami as `localhost` or by this PC's own address. A page opened by the PC's name, or from another computer, is refused with a message saying so.
- The phone camera needs the secure (https) phone address from Settings > Phone. On your phone, open Trigami and tap Camera.
- Live pictures need the vision model beside the main model. When models swap, Live is refused; use Snapshot.

More about Eyes: [Eyes](eyes.md).
