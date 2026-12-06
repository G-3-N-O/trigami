# Using a model on another computer

If one of your computers is strong and runs a model, your other computers can use that model instead of running their own. Both computers are yours. Nothing goes through the internet.

**This computer only answers questions. It never runs the AI's tools.** The computer that shares answers model questions and nothing else. The AI's file and command tools still run on the computer where you are working, under that computer's own safety settings.

## On the computer that has the model

1. Open Models and find **Share with my other computers**.
2. Pick the model, pick the address to listen on (your home network address or your Tailscale address), and select **Start sharing**.
3. The screen shows a 6-digit **pairing code**. It works once, for 5 minutes, and gives 5 tries. After 5 wrong tries pairing closes and the code disappears; select **Show pairing code** when you are ready (after a short wait that grows each time). Nothing shows a new code on its own, and the window closes after a computer pairs. In a terminal, `trigami share` shows the code once and asks you to press Enter for another.
4. Windows may block the other computers. Trigami never changes your firewall. Select **Copy the line** and run it in an administrator PowerShell if you want to allow them. It only opens the private network profile and only the address and port you chose.

The **Paired devices** list shows every computer that can use your model. **Unpair** removes one right away.

### Waking the model when it is asked (optional)

Under **Wake the model when asked** you can enter a start command and a stop command, each as a program followed by its arguments, one per item, for example `["C:\\tools\\server.exe", "-m", "model.gguf"]`. They run without a shell. The model starts once when the first question arrives, the other computer sees a "waking up..." message while it loads, and it stops after the idle time you set. Only a model that Trigami started is ever stopped. Saving a new start or stop command asks you to type a word to confirm, because they are programs this computer will run; every change is written to the audit log, and they cannot be changed at all from a window opened over the network.

### Shutting the model down when it is idle

The **Idle shutdown** slider reads "Shut down the model after N idle minutes", from 1 to 120, with **Never** at the far end. It starts at 10 minutes. It takes effect the moment you move it, with no restart, and it only affects a model that sharing started for you. From a terminal: `trigami share --idle-minutes 25` or `--idle-minutes never`.

## On the computer that will use it

1. Open Models and find **Use a model on another computer**.
2. Select **Look for computers** (needs the optional `zeroconf` add-on) or type the other computer's address.
3. Enter the pairing code and select **Pair and test**.

The model appears in your list marked "other computer", with a test result such as "about 42 tokens per second". The status line reads "Using OFFICE-PC's model" (the other computer's name). From a terminal: `trigami pair ADDRESS`.

## What protects you

- The two computers recognize each other by a saved fingerprint of the host's certificate. If the other computer's identity ever changes, this computer refuses to talk to it and tells you to pair again.
- The pairing code cannot be guessed by listening to the network: the code is never sent, and each try needs the host's live answer.
- The access token is stored in your system's secret store (Windows Credential Manager, or a private file in Trigami's settings folder when none exists). It is never written to your model list or to any log.

## If something goes wrong

- **"is off or not reachable"**: the other computer is off, asleep, on another network, or sharing is not started. Turn it on or pick another model.
- **"was unpaired"**: the other computer removed this one. Pair again.
- **"identity changed"**: the other computer's sharing identity was reset. Check that it is really your computer, then pair again.
- **"busy"**: it is answering other questions. Try again in a moment.

## Setting up two computers from the start

The full walk-through is in docs/TWO_COMPUTERS.md (in the Trigami project): sharing the model at sign-in, pairing, opening Trigami from a browser on any home computer, and letting the assistant read one folder on the strong computer through Network machines. Give the strong computer a fixed address in your router (a DHCP reservation), because sharing listens on one specific address.
