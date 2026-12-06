# Notifications and the end-of-run card

Trigami can tell you when a run ends or needs you, so a long job does not sit unnoticed. Run-end notifications are **free**: no Pro license is needed. Set them up under **Settings > Phone and alerts**. Every channel there has a **Test** button.

## The end-of-run card

At the bottom of every run in the chat, a small card says how it ended: **Finished**, **Finished, needs you**, **Stopped** or **Failed**, and how long it took. It can also show:

- **Your next steps**: a numbered checklist of what only you can do (log in, add a key, run a command). Tick a step as you go; ticks stay on your screen only. A step that is a command has a **Copy** button.
- **Verified**: what Trigami itself checked, such as the tests it re-ran.
- **Not verified**: what it could not check, such as a service it never really called. Read this part before you rely on the result.

A chat that ended with steps for you shows **Done, needs you** in the chat list and on its project, and a dot marks a chat you have not opened since it finished.

## The channels

- **In Trigami**: a message pops up and the dot appears in the chat list. Always available.
- **Web push**: a notification on your phone or in your browser, even when Trigami is closed there. It is encrypted and carries only a short title and a link back to the chat. It travels through the push service of the browser maker (Google, Apple or Mozilla).
- **ntfy**: sends to the free ntfy app. **ntfy.sh is a public service**: anyone who learns your topic name can read what is sent to it. Trigami uses a long random topic and sends only a short title. It is off until you turn it on.
- **Telegram**: shows whether Telegram is connected. It behaves exactly as before and gets no extra messages. Set it up under **Phone**.
- **Email**: sends through your own mail server (SMTP). The password is kept in this computer's secure store and is never shown again.

## What can notify you

Two switches near the top of **Settings > Phone and alerts** choose which events send a notice to the channels you set up:

- **Lessons or skills wait for my OK**: one short notice, at most one every 10 minutes, such as "2 lessons wait for your OK". It never shows the lesson or skill itself.
- **A job got more room**: one short notice the first time a running job's step and time limits are raised because its milestones are passing (see **Let big jobs grow** under Settings > Advanced). It never shows the job's text.

## Web push on an iPhone (not yet tested on a real iPhone)

1. On the computer, show the pairing QR code under **Phone** and scan it with the iPhone in **Safari**.
2. In Safari open the Trigami address followed by `/notify` (for example `https://your-computer.your-tailnet.ts.net:8780/notify`, the trusted address).
3. On that page tap **Share**, then **Add to Home Screen**, then **Add**.
4. Open Trigami **from the new icon**, not from Safari. iPhone allows notifications only for an app added to the Home Screen.
5. Open the Notify me page again (Settings > Phone and alerts has a link, or add `/notify` to the address) and tap **Notify me on this phone/browser**. Allow notifications when asked.
6. On the computer, use **Test** next to Web push.

## Web push on Android

1. Pair the phone with the QR code under **Phone**, in **Chrome**.
2. Open the trusted Tailscale address followed by `/notify` and tap **Notify me on this phone/browser**. Allow notifications.
3. Optional: in the Chrome menu choose **Add to Home screen** to open it like an app.

Use the trusted Tailscale address (see below); a phone does not accept the computer's own certificate for push.

To stop, select **Remove device** next to it, or turn off notifications for the site in the browser.

## The trusted Tailscale address (use this one on phones)

Phones refuse to register the notification helper on a certificate Trigami made itself, so web push needs a real one. When Tailscale is installed on the computer and **HTTPS certificates** are turned on for your tailnet (Tailscale admin console, DNS page, a one-time switch), Trigami asks Tailscale for a free, real certificate for the computer's `.ts.net` name, keeps it up to date (it renews about 30 days before the end) and uses it for that name only. Settings > About shows the result as "Trusted address: https://your-computer.your-tailnet.ts.net:8780", or the reason there is none. Open `/notify` on that address on the phone, for example `https://your-computer.your-tailnet.ts.net:8780/notify`. Other addresses keep the certificate made on this computer, so nothing you already trusted changes. Trigami never changes your Tailscale settings.

## About the HTTPS certificate

Browsers allow push only on a secure address. The trusted Tailscale address above has a real certificate. If you use the computer's own certificate instead, the phone warns until you trust it; Chrome and Edge also refuse to register the notification helper on an untrusted certificate, so trust it first. On this computer itself, `http://127.0.0.1` counts as secure.

## Who can change these settings

Turning channels on, the email details and the Test buttons work only from this computer's own window. A paired phone can add or remove itself as a device, nothing more.
