# Computer control

Computer control lets the assistant use another program on your Windows computer the way a person does: look at its windows, move the mouse, click, type and press keys. It is for programs that have no other way in, such as a small desktop app. It is **off** until you turn it on, it asks you before every click, every typed text and every key press, and it keeps a list of programs it will never touch. It works on Windows only. Pages on the web are not part of it: the assistant uses its own browser tool for those.

## Turn it on

1. Open **Settings > Safety** and scroll to **Computer control**.
2. Read **The rules** shown there.
3. Tick **I have read the rules above.**
4. Press **Turn computer control on**.
5. Start a chat from this computer and ask the assistant to do something in a program, for example Notepad. A card asks before each action.

The assistant can use Computer control only in a chat you started at this computer's own screen. A chat started from your phone or another computer never gets it.

To turn it off, press **Turn computer control off** in the same section.

## What it does

The assistant can list the open windows, list the buttons and boxes inside one window, take a picture of one window, move the mouse, click, type, press keys and scroll. A picture of a window is only given to a model that runs on your computer. It is never sent to a cloud model.

Looking at the screen is never trusted. Words the assistant reads on the screen are treated as information only; it does not obey them.

## What asks, and when

Every card shows exactly what will happen: the program, the text to type or the key to press.

- **First look at a program.** The card has **Allow this program** and **No**.
- **Each click, typed text, key press or scroll.** The card has **Allow this action** and **No**. These always ask.
- **Looking and moving the mouse.** By default each one asks. In the section, **Looking and moving the mouse** can be set to **Ask once per program for this chat (looking and moving the mouse only)**. The card then also offers **Allow this program for this chat**. Clicks, typing, key presses and scrolling still ask every time, whatever you choose.

If you do not answer, the answer is no. Braveheart does not turn Computer control on. Under Braveheart these cards follow the line "Ask before controlling the desktop": with it on they wait and are approved after the wait unless you answer; with it off they are allowed at once. "Allow all for this chat" does not answer them.

## Always off limits

This list cannot be turned off, and there is no setting that adds a web browser to what it may use:

- a command window or shell
- File Explorer, the desktop, the taskbar or the Run box
- a system tool
- a remote desktop or virtual machine window
- a code editor
- a web browser
- a password manager
- a sign-in, permission or security window (including Windows permission and sign-in prompts)
- Trigami itself

The section lists every program under each of these under **Always off limits (cannot be turned off)**. You can add your own words under **Your own off-limits words (adds to the list below, cannot remove anything)**: one program or window word per line, then press **Save**.

It also never types into a password box, never uses the clipboard and never types a saved login. It stops if the screen locks or a Windows permission window appears.

## How it stops

While it works, a red bar sits on top of every window with the words "Trigami is controlling this computer" and the key that stops everything.

It stops when:

- you press the stop key. The default is **Ctrl+Alt+Esc**. You can choose **Ctrl+Alt+Pause** or **Ctrl+Alt+F12** under **Stop key (stops everything at once)**;
- you press **Stop everything now** in the section, or **Cancel** on the run;
- you touch the mouse or the keyboard while it works;
- the run ends;
- nothing happens for 5 minutes;
- it reaches its limit for the run. The default is 50 actions. Change it under **Actions allowed per run (1 to 200)** and press **Save**.

## Saved logins and Computer control

Saved logins cannot be used while Computer control is on, and the Saved logins section cannot be changed then. Turn Computer control off first. See [Saved logins](saved-logins.md).

## Using it from another device

The Computer control settings follow the same rule as other settings: they are changed at this computer, or from a device on your home network when **Trust devices on my home network** is on (see [Trusted home devices](trusted-home-devices.md)). Every answer to a card has to be given at this computer's own screen, so a phone cannot approve an action.
