# Pictures and models

You can show Trigami a picture: a screenshot, a photo, a chart. This page covers sending pictures, choosing which model answers, and the vision model that helps a model that cannot see.

## Send a picture

- **Paste it.** Copy a picture (or a screenshot) and press Ctrl+V in the text box.
- **Drop it.** Drag a picture file onto the chat.
- **Attach it.** Press the paperclip next to the text box and pick a file.

png, jpeg, gif and webp pictures work, up to six in one message. Before a big picture is sent, Trigami shrinks it so its long side is at most 1600 pixels. The pictures wait above the text box with a small x to remove each one. They are saved in the project's `.trigami/attachments` folder and show in your message in the chat.

## If your model cannot see pictures

Not every model can look at pictures. If yours cannot and no vision model is set up, Trigami does not fail: it shows a card that names a vision model worth trying and a button that opens Models. Your message and pictures stay in the box, so you can send them again after setting one up.

## Choose the model for your next messages

The model list next to the text box shows every model, whether it can see pictures, and what choosing it would cost: **ready**, **will load, about N s**, or **would unload** another model to make room. It refreshes each time you open it. Picking one only changes who answers your next messages; the whole chat so far is handed over to it. To change your main model for good, use **Use** on the Models screen.

The pin button next to the list keeps a model: **Pin to this chat** or **Pin to this project**. A pin icon shows while something is pinned, and **Unpin** removes it. A reply that came from a different model than your main one says so above the reply.

## The vision model (Models, Advanced)

By default your main model does everything. If it cannot see pictures, a small vision model can look for it. Open **Models**, then **Advanced**, then **Vision model**.

- **When should it be used?** Off, On demand (the default, it starts only when a picture needs it), or Always loaded.
- **Which model?** Auto picks the best one you have. Or choose one yourself.
- **How should the two models share this computer?** Side by side keeps both loaded (quick, more memory). Swap models steps your main model aside while the vision model works (slower, less memory). Auto decides from your free memory and tells you what it means right now.
- **Keep the vision model for this many seconds after use.** 0 switches back at once. This only matters when models swap. The usual is 120.
- **Where does it run?** On the CPU and RAM (the default), or on the graphics card. A vision model on a graphics card slows your main model by about 40 percent, so Trigami asks you to confirm first.

When a model entry is edited, **This model can see pictures** can stay on Detect automatically, or you can say Yes or No. **Check now** asks the model itself, and may wake it if it is asleep.

## Reference pictures and a model on another computer

Your saved reference pictures (the people, pets and places you taught Trigami) go only to a model that runs on this computer, or to one you mark as yours. For a model you reach through a paired computer, open **Models**, then the model, then **Advanced**, and turn on **Send reference pictures to this model**. You can only do this on this computer's own screen, not from a phone or another device. The setting belongs to that pairing: if you pair the model again, or point it at another computer, it turns off and you decide again. Only turn it on if that computer is yours. Pictures you attach to a message travel with the message either way, as they always did.

## The camera

See the Eyes help page. Turn the camera on from the Eyes panel, pick Webcam or Phone camera, and turn it off with the Stop button. While it is on, a red bar shows at the top of every screen. Nothing is saved unless you press **Save this picture**.
