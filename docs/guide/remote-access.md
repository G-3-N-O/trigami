# Remote access and your phone

**The full phone console (opening Trigami from your phone) is part of Trigami Pro; Telegram approval pings are free.** Free: the full agent, including approvals on your phone through Telegram. Pro: the full phone console, full web browsing, the administrator helper and model catalog updates. Without a license the phone console stays off; approvals are still answered on the PC or in Telegram.

You can open the same Trigami window from your phone or another computer, including the approval cards, over a private HTTPS address. The safe way is **Tailscale**, a free private network between your own devices. Nothing is opened to the internet.

## Set it up (Settings > Phone and alerts)

1. Install **Tailscale** on the computer running Trigami and on your phone, and sign in to the same account on both.
2. In the Tailscale admin console turn on **HTTPS certificates** (a one-time switch). Then run the command that **Settings > Phone and alerts**, panel **Open on your phone**, shows on the computer. It looks like `tailscale serve --bg --https=443 http://127.0.0.1:PORT`. It makes a private `https://your-computer.your-tailnet.ts.net` address that only your own devices can reach. Trigami never changes Tailscale for you.
3. In **Settings > Phone and alerts** press **Refresh**, then **Show QR code**, and scan it with your phone's camera. The code works once and for 10 minutes. The phone opens Trigami and stays signed in. The long-lived password never appears in the code or on the page.

If Trigami restarts, scan a new code.

### Add it to your home screen

On Android (Chrome) use the browser menu, Add to Home screen. On iPhone (Safari) tap Share, then Add to Home Screen. Over the secure HTTPS address it installs as an app with its own icon.

### Alerts

Switch on **Alert me on this device when an approval is waiting** on the phone. A notification shows a one-line summary and tapping it opens Trigami. It never approves anything; you still answer in the card. Web push alerts also arrive when Trigami is closed on the phone (see [Notifications](notifications.md)); they carry only a short title and a link back, never your task text. Web push on an iPhone has not been tested on a real iPhone.

## What stays the same

- Questions are answered with the same card and rules as on the computer. Nothing is auto-approved.
- No task starts, and no QR code is made, while auto-allow, the Trusted machine profile or Braveheart is on. Braveheart can be turned off from a phone but not on. To allow it anyway for a computer you trust, turn on **Allow these when this page is opened from another computer** (**Settings > Safety > Other devices**).
- Making the QR code and changing phone settings can only be done from the computer's own window.

## Telegram approvals (optional)

If you want a message while the app is closed, you can make a Telegram bot yourself (**Settings > Phone and alerts**, **Telegram** panel) and Trigami will send approval questions to your own chat with Approve and Deny buttons. The bot token is kept in the operating system's secret store, never in a file. Telegram can read what the message says, so skip this if that is a problem for the project.

## Listening on your home network: HTTPS

You can also start the window on a network address of the computer, for example to open it from another PC in the house: set a long `auth_token` in `gui.json` and run `trigami gui --host <address> --port 8765 --no-window` (`--host 0.0.0.0` listens on every address). Trigami refuses to listen beyond the computer without a token. To let a phone or computer in your house do more than the window itself, see [Trusted home devices](trusted-home-devices.md); `--host 0.0.0.0` never counts as your home network there, so listen on one specific address.

A window on a network address always uses **HTTPS**. Plain HTTP is used only on the computer itself (127.0.0.1), where nothing leaves the PC. The first time, Trigami makes its own certificate for the computer's name and address and keeps it in `%USERPROFILE%\.trigami\gui-tls\` (the private key never leaves that folder). When it starts it prints the address to use and the certificate's SHA-256 fingerprint, and **Settings > About** shows both. A new address or computer name makes a new certificate (and a new fingerprint).

Because the certificate is made on your PC and not by a public authority, the browser warns until you trust it once on each computer that opens the window:

1. Copy `cert.pem` from `%USERPROFILE%\.trigami\gui-tls\` on the computer running Trigami to the computer you open it from (a USB stick, a shared folder or `scp` all work).
2. On that computer (Windows), open PowerShell as yourself (not as administrator) and run:
   `Import-Certificate -FilePath .\cert.pem -CertStoreLocation Cert:\CurrentUser\Root`
   Windows shows a security warning with a "Thumbprint (sha1)". Check it matches the **Windows thumbprint** Trigami printed at start (also in Settings > About), then choose **Yes**.
3. Restart the browser and open `https://<computer name>:<port>/?t=<your token>` once; after that `https://<computer name>:<port>/` is enough on that browser.

To undo it: `certmgr.msc`, Trusted Root Certification Authorities, Certificates, delete the one named "Trigami on <computer name>". On a Mac, open `cert.pem` in Keychain Access and set it to Always Trust. If you really need plain HTTP on the network (not recommended), add `--http`.

## A trusted address over Tailscale

If Tailscale is installed on the computer and **HTTPS certificates** are switched on for your tailnet (Tailscale admin console, DNS page), a window on a network address also gets a real, free certificate for the computer's `.ts.net` name, with no trust step. Trigami fetches it with `tailscale cert` into `%USERPROFILE%\.trigami\gui-tls\tailscale\`, renews it when fewer than 30 days remain (checked daily) and uses it only for requests to that name (`https://<computer>.<tailnet>.ts.net:<port>/`). Every other name or address keeps the certificate made on the PC, unchanged, so a certificate you trusted earlier keeps working. Phones need this address for web push, because they refuse the notification helper on a self-signed certificate. Settings > About shows "Trusted address: ...", or the reason there is none (for example HTTPS certificates are not switched on). Trigami never changes Tailscale's settings. Tailscale must forward the `.ts.net` name to the window's port (for example `tailscale serve --tcp <port> tcp://<address>:<port>`) when the window listens on a LAN address only, or the window can listen on the Tailscale address itself.

## Reaching Trigami from outside your home

Use **Tailscale** (above). Never open a port on your router for Trigami: that would put its sign-in page on the internet. For another PC in the house that should use this computer's model rather than its window, use **model sharing** (pairing) instead: see "Sharing a model".

## Give yourself more time

A question waits 10 minutes by default. Raise **Seconds before a question counts as no** under **Settings > Advanced** (up to one hour).
