# Notifications, the end-of-run card, and looking first

Trigami can tell you when a run ends or needs you, so a long job does not sit unnoticed. **Run-end notifications are free**: no Pro license is needed. You set them up under **Settings > Phone and alerts** (the **Alerts** group), and every channel there has a **Test** button.

## The end-of-run card

At the bottom of every run in the chat, a small card says how it ended and how long it took. The status is one of **Finished**, **Finished, needs you**, **Stopped** or **Failed**. The card can also show:

- **Your next steps**: a checklist of what only you can do (log in, add a key, run a command). Tick a step as you go; ticks stay on your screen only. A step that is a command has a **Copy** button. The model writes these steps; Trigami never guesses them from its prose.
- **Verified**: what Trigami itself checked, such as the project's tests re-run after the last change, or one real read-only call to a live service. This part comes from what Trigami saw, never from what the model claims.
- **Not verified**: what could not be checked, such as a service that was only mocked or "Not verified live". Read this part before you rely on the result.

### Done, needs you

When a run is finished but left steps for you, the chat shows **Done, needs you** in the chat list, and its project shows how many chats are waiting. The same status appears on the phone console and in the terminal view. A dot marks a chat you have not opened since it finished.

## The channels

- **In Trigami**: a message pops up when a run ends or needs you, and an unread dot appears on the chat. The switch is **Show a message in Trigami when a run ends or needs you**. It controls only the pop-up on that browser; the dot and **Done, needs you** always work.
- **Web push**: a notification on your phone or in your browser, even when Trigami is closed there. The switch is **Send to phones and browsers I have added**. Trigami makes its own VAPID keys on this computer. The private key is kept only in the operating system's secret store, never in a file. You press one button, **Notify me on this phone/browser**, on the device. The same panel lists every device with a **Remove device** button. The message is encrypted and carries only a short title and a link back to the chat, never code, file text or the model's words. It travels through the push service of the browser maker (Google, Apple or Mozilla).
- **ntfy**: optional and **off by default**. The switch is **Send to ntfy**. Turning it on makes a random topic name and shows it with a QR code to scan with the free ntfy app. **ntfy.sh is a public service**, so the topic name is the only secret: anyone who learns it can read what is sent. Trigami sends only a short title. **Make a new topic** gives a new one; the old one stops working.
- **Email**: the switch is **Send email**. It sends through your own mail server (SMTP). You enter the host, port, user, from and to, then press **Save email settings**. The password is kept in the secret store and is never shown again; **Forget saved password** removes it.
- **Telegram**: sends approval questions to your own phone with Approve and Deny buttons. Set it up under **Settings > Phone and alerts**, in the **Telegram** panel. Telegram does not get the other notices on this page.

Turning channels on, the email details and the Test buttons work only from this computer's own window. A paired phone can add or remove itself as a device, nothing more.

## What gets a notice

Web push, ntfy and email carry these notices, each as one short title:

- A run **Finished**, **Done, needs you**, **Stopped** or **Failed**.
- A question **needs your OK**.
- **Lessons or skills wait for my OK**. One notice in a batch, at most one every 10 minutes, never the lesson or skill text. Switch: **Lessons or skills wait for my OK**.
- **A job got more room**. One notice the first time a running job's step and time limits are raised because its milestones are passing their checks. It names the project and the new limit and never shows the job's text. Switch: **A job got more room** (panel **When a job gets more room**), on by default. The limits grow only if **Let big jobs grow** under **Settings > Advanced** is not **Off**. See [Jobs and milestones](jobs-and-milestones.md).
- A run where nobody is watching was **refused a saved login**. The notice names the site and the login, for example "A job run wanted to sign in to example.com as sam. Allow it in Settings > Saved logins if you want that." It comes at most once per run per login. See [Saved logins](saved-logins.md).

The two switches **Lessons or skills wait for my OK** and **A job got more room** sit near the top of the Alerts group.

## Start tasks from Telegram

Optional, off by default. Once your phone is connected in the Telegram panel and **Send approval questions to my phone** is on, the switch **Let my phone start tasks** lets you message your bot and have Trigami start it as a task. Only the phone you connected counts. It works only from this computer's own window and asks you to confirm. At most a set number of tasks an hour can start this way, a task started from the phone cannot create, change or delete schedules, and approval questions come to the phone first.

## Set up your phone for web push

**Web push needs HTTPS.** It works only on an `https` address whose certificate the phone trusts (or on `http://127.0.0.1` on the computer itself). The trusted Tailscale address (`https://<your-computer>.<your-tailnet>.ts.net:8780`, shown in Settings > About as "Trusted address" once Tailscale HTTPS certificates are switched on for your tailnet) has a real certificate that Trigami fetches and renews by itself; use it on phones. If you use the computer's own self-signed certificate, the phone warns until you trust it once, and Chrome and Edge also refuse to register the notification helper on an untrusted certificate. See [Remote access and your phone](remote-access.md) for how to trust the certificate. The page `/notify` (for example `https://your-computer.your-tailnet.ts.net/notify`) is the small, free subscribe page; a paired phone can open it without Pro.

### Android (Chrome)

1. On the computer, open **Settings > Phone and alerts** and show the pairing QR code (see [Remote access and your phone](remote-access.md)). The phone must trust the computer's HTTPS certificate, or use the Tailscale `https` address.
2. On the phone, scan the QR code in **Chrome** to pair it.
3. In Chrome open the trusted address with `/notify` at the end, `https://<your-computer>.<your-tailnet>.ts.net:8780/notify` (the same address with `/notify` at the end). This small page works on a paired phone without Pro; the full Settings page shows its notification settings only on the computer itself.
4. Tap **Notify me on this phone/browser**, then choose **Allow** when Chrome asks.
5. The page lists the device. To test, press **Test** next to Web push on the computer (Settings > Phone and alerts), or just run a short task.
6. Optional: in the Chrome menu choose **Add to Home screen** to open it like an app.

### iPhone (iOS 16.4 or later; not yet tested on a real iPhone)

1. Pair as above, in **Safari**, and open `https://<your-computer>:8780/notify`.
2. While you are on that page tap **Share**, then **Add to Home Screen**, then **Add**. iPhone allows web push only for an app added to the Home Screen.
3. Open Trigami **from the new icon on the Home Screen**, not from Safari.
4. If it shows the console, go to **Settings > Phone and alerts** and tap **Open the Notify me page** (a link to `/notify`); then tap **Notify me on this phone/browser**.
5. Tap **Allow** when iOS asks. The device appears in the list.
6. On the computer press **Test** next to Web push, or run a short task.

If the Home Screen app does not stay signed in, pair the phone again from inside the Home Screen app (Settings > Phone and alerts shows a new QR code on the computer).

To stop, press **Remove device** next to it in **Settings > Phone and alerts**, or turn off notifications for the site or app on the phone.

## Look first and live check

When a task names a real website or service ("use my account on X", "scrape X", an address), Trigami adds one short note to your first message so the model works from facts instead of guesses:

- The model **looks first**, read-only: is the data public, is a login really needed, what do real responses look like. It prefers public endpoints and **asks you for a login only when it is truly required**.
- If browsing is off for the project, the usual card asks to allow **Look** (read-only) for this session. If you decline, the model uses plain page fetches and web search only. Under Braveheart, Look is allowed because it is read-only.
- Before it says **Finished**, Trigami makes **one real read-only check** (a GET request, up to three hosts) against the services the delivered code calls. Braveheart allows only that kind of request, made by Trigami itself (never by the delivered script). Running the delivered script for a smoke test asks you first.
- Trigami **never posts, buys or logs in** as part of this check.
- When no live check was possible or you skipped it, the card says **Not verified live** and names the service, so you know the result was only tested against mock data.

File names such as `calc.py` or `config.toml`, `localhost` and private network addresses are never treated as websites.
