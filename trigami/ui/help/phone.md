# Use Trigami from your phone

You have two ways to control Trigami from a phone. The first is the one to use. The second is an optional extra.

1. **The console in your phone's browser.** The same Trigami you use on the computer, including the approval cards, over a private Tailscale link between your own devices.
2. **Telegram** (optional). Approval questions also arrive as a Telegram message with Approve and Deny buttons.

## Open the console on your phone (Settings > Phone and alerts)

1. Install **Tailscale** on the computer and on your phone, and sign in to the same account on both. It is free for personal use and nothing is opened to the internet.
2. In the Tailscale admin console, turn on **HTTPS certificates** (a one-time switch), then run the command that **Settings > Phone and alerts** shows on the computer. It looks like `tailscale serve --bg --https=443 http://127.0.0.1:PORT`. It makes a private `https://your-computer.your-tailnet.ts.net` address that only your own devices can reach. Trigami never changes Tailscale for you.
3. In **Settings > Phone and alerts** select **Refresh**, then **Show QR code**, and scan it with your phone's camera. The code works once and for 10 minutes. The phone opens Trigami and stays signed in. The long-lived password never appears in the code or on the page.

If Trigami restarts, scan a new code (each start makes a new password unless you set `auth_token` in `gui.json`).

### Add it to your home screen

On a phone, open the browser menu and choose **Add to Home screen** (Chrome on Android) or tap **Share** then **Add to Home Screen** (Safari on iPhone). Over the secure `https` address it installs as an app with its own icon. Over a plain `http` address (the older way, below) you get only a shortcut.

### Alerts on the phone

Switch on **Alert me on this device when an approval is waiting** on the phone itself. A notification then shows a one-line summary ("Approval needed: shell: dir C:\work") when a question is waiting, and tapping it opens Trigami. **It never approves anything**: you still answer in the card.

Those alerts appear only while Trigami is open on the phone. To be told when a run ends while the app is closed, turn on **Web push** under **Settings > Phone and alerts** (see **Notifications and the end-of-run card**). It sends only a short title, encrypted, through Google's, Apple's or Mozilla's push service, never your task text. Telegram (below) also reaches a closed app. Alerts need the secure `https` address.

### What stays the same

- Questions are answered with the same card and the same rules as on the computer. Nothing is auto-approved.
- No task starts, and no QR code is made, while auto-allow, the trusted machine level or Braveheart is on (`remote_allow_auto = true` is the separate opt-in).
- Making the QR code and the Telegram setup can only be done from the computer's own window, never from the phone.

## What the phone message says

The message names the **project**, the **tool**, and **exactly what will run**: the full command or file path, written out the same way as on the computer. It also says why Trigami is asking and how long you have (10 minutes unless you change it). If a question is too long to read properly on a phone, the message has only a **Deny** button and tells you to answer on the computer.

When the question is answered or runs out, the message is updated and the buttons go away. A tap on an old message does nothing.

## What stays the same

- A tap answers the **same question** you would see on the computer. It does not change your safety settings or allow anything extra.
- Questions that are always asked (protected ones) stay questions. The message says "Protected" and still needs your tap.
- Only your own chat counts. Anyone else who finds your bot gets no reply and changes nothing.
- It **pauses by itself** while the trusted machine level, auto-allow or Braveheart is on, because then fewer questions are asked and a phone link would be a bigger risk. Settings shows why. (You can allow it anyway with the separate `remote_allow_auto = true` setting in your policy file.)
- Telegram can read what the message says (the command or file path). Do not use this if that is a problem for the project.

## Set it up (about 3 minutes)

1. On your phone, open Telegram and start a chat with **@BotFather**.
2. Send `/newbot`. Pick a name and a username that ends in `bot`. BotFather replies with a **token**, a line like `123456789:ABC...`.
3. On this computer, open **Settings > Phone and alerts > Telegram**, paste the token and select **Save token**. It is kept in this computer's secure store (Windows Credential Manager, macOS Keychain or the Linux Secret Service), never in a file. If this computer has no secure store, phone approvals are not available.
4. Select **Connect my phone**. Open the link it shows on your phone and press **Start** (or send your bot the `/start` message shown). The code works once and for 10 minutes.
5. Trigami shows the name of the Telegram account that answered. Select **Yes, use this phone** if that is you.
6. Switch on **Send approval questions to my phone** and select **Send a test message**.

To remove everything, select **Forget this bot and phone**. It deletes the token from this computer. You can also delete the bot in BotFather.

Setting up, changing or turning this on can only be done from this computer's own window, never from a window opened over the network.

## Give yourself more time

A question waits **10 minutes** by default, then counts as no. To give yourself longer, raise **Seconds before a question counts as no** under **Settings > Advanced** (up to 3600, one hour).

## The older way: open the window by its Tailscale address

If you prefer not to use Tailscale Serve, you can start Trigami listening on its Tailscale address. It is plain `http` (still inside Tailscale), so you get the console and a home-screen shortcut but not full install or alerts. The safe way is **Tailscale**, a free private network between your own devices. Nothing is opened to the internet.

1. Install Tailscale on the computer and on your phone and sign in to the same account on both.
2. On the computer, find its Tailscale address (it starts with `100.`). Run `tailscale ip -4` or open the Tailscale app.
3. Make a password for the window. In the Trigami data folder (`%USERPROFILE%\.trigami` on Windows, `~/.trigami` elsewhere), create or edit `gui.json` and add a line with 16 or more letters and digits, for example: `{"auth_token": "pick-a-long-random-phrase-here"}`. Treat it like a password.
4. Start Trigami for the network with a fixed port and no window: `trigami gui --host 100.x.y.z --port 8765 --no-window`, using your own address. Trigami refuses to listen beyond this computer without that `auth_token`.
5. On your phone, open `https://100.x.y.z:8765/?t=pick-a-long-random-phrase-here` once (a window on a network address uses HTTPS with a certificate made on your computer; the phone warns until you trust it, see **Remote access** in the guide). After that the phone remembers it. Use the numeric address or the computer's own name, not `0.0.0.0`.

While the window is open over the network, the same pause applies: no task starts if auto-allow, the trusted machine level or Braveheart is on. The Settings changes for phone approvals stay on the computer's own window.
