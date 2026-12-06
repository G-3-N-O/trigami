# Saved logins

Saved logins let Trigami sign in to a website for you without the assistant ever seeing your password. You save a web address, a user name and a password once. Later, when the assistant needs to sign in, Trigami types the password into the page itself. The assistant is only told something like `login: example.com (sam)`. It never sees the password or a one-time code, and neither does the chat, the activity record or any log. Saved logins work on Windows only, because the passwords are kept in Windows Credential Manager.

Everything about saved logins is **off** until you turn it on, and each wider use (your own browser, a visible window, runs where nobody is watching, Braveheart) has its own switch that also starts off.

## Turn saved logins on

1. Open **Settings > Safety** and scroll to **Saved logins**.
2. Read the notice. It explains what the assistant can and cannot see.
3. Tick **I have read the notice above.**
4. Press **Turn saved logins on**.

Saved logins cannot be changed or used while **Computer control** is on (see [Computer control](desktop-control.md)). Turn that off first.

## Save a login

1. In **Saved logins**, under **Save a new login**, type the **Web address** of the sign-in page, for example `https://accounts.example.com`. Only secure (`https`) addresses can be saved. Trigami shows "Will be saved for exactly: ..." so you can check the address.
2. Type the **User name** (or email).
3. Optional: type a **Name for this login**, for example Work.
4. Type the **Password**.
5. Optional: if the site also uses an authenticator app, paste its setup key into **One-time-code key**. Trigami then types the code itself. Keep the computer's clock set to automatic or the code will be wrong.
6. Press **Save login**.

A new login starts on **Ask me once per chat**. You can save up to 100 logins. Trigami cannot import logins from a password manager or a file; you add them here.

A saved password cannot be shown again, not even to you. To change it, type a new one and press **Replace password** (or **Replace code key**). To remove a login, press **Delete**. **Delete all saved logins** removes every one.

## What a login is allowed to do

- It works only on its **exact web address**, only over `https`, and only in the top page, never in a frame or a box that belongs to another website.
- It refuses sign-up pages, and forms that send the password to a different website.
- If a site's "show password" button is pressed after Trigami typed the password, the box is emptied at once.
- A filled password or code box shows a row of dots and the tip "Filled by Trigami". The dots never show the real length.
- Windows lets anyone signed in as you read these passwords in Credential Manager, as it does for any saved Windows password. Keeping the password and the one-time-code key on the same computer also removes the "second" in two-step sign-in.

## How may Trigami use this login?

Every login has its own setting, **How may Trigami use this login?**

| Choice | What it means |
| --- | --- |
| **Ask me once per chat** | The first time in each chat that the assistant wants this login, a card asks you. The buttons are **Allow for this chat** and **No**. This is the default. |
| **Use without asking while I am here** | No card. Used in chats you start yourself, and in job loops. |
| **Use without asking, even when nobody is watching** | No card, and also used in scheduled runs and worker mode (see below). |

Only the third choice shows one more tick: **May also post, send, delete and download when nobody is watching**. Leave it off if you want the run to sign in and nothing more.

## Runs where nobody is watching

A scheduled run, a job loop or a worker (another AI tool using Trigami) cannot wait for you to press a button. So these runs never show a card. A login that is not allowed there is refused at once, and you get one notice per run naming the login, for example "A job run wanted to sign in to example.com as sam. Allow it in Settings > Saved logins if you want that." See [Notifications](notifications.md) for how notices reach your phone.

| Kind of run | What a login needs |
| --- | --- |
| Chat you started at the computer or from your phone | Any setting. **Ask me once per chat** shows the card. |
| Job loop | **Use without asking while I am here** or higher. **Ask me once per chat** is refused. |
| Scheduled run | **Use without asking, even when nobody is watching**, and the switch **Use saved logins when nobody is watching**. |
| Worker mode | The same as a scheduled run, and it signs in only through your own browser: the worker setting **Let those tasks browse in my own browser (the Trigami extension)** under **Settings > Connections** and the switch **Use saved logins in my own browser (through the Trigami extension)** must both be on. |

**After signing in.** In a run where nobody is watching, a download, a move to another website, a sensitive or money button, or a posted form goes ahead only when all three are true: **Use saved logins when nobody is watching** is on, the login that signed in is set to **Use without asking, even when nobody is watching**, and its tick **May also post, send, delete and download when nobody is watching** is on. Otherwise the step is refused at once. Submitting the sign-in form itself (a password or code box sent to the same site) is not blocked, so two-step sign-ins can finish. Buttons with money, delete, close, transfer or withdraw words still need the tick.

In a chat you are watching, those after-sign-in steps show a card with **Allow this step** and **No**.

## Where saved logins may be used

Under **Where saved logins may be used** there are four switches. All start off, and each shows what it risks. Turning one off forgets every "yes for this chat" and closes any browser that was filled.

| Switch | What it risks |
| --- | --- |
| **Use saved logins in my own browser (through the Trigami extension)** | Your browser may offer to save or sync the password, and anyone watching your screen sees the signed-in page. |
| **Use saved logins in a visible Trigami browser window** | The signed-in page shows on your screen, where a person or a screen recorder can see it (the password itself stays masked). |
| **Use saved logins when nobody is watching (scheduled runs, worker mode, job loops)** | Trigami can sign in and act as you on those sites with nobody there to stop a mistake. |
| **Use saved logins in Braveheart runs** | With Braveheart the command sandbox is off, so a command the assistant runs could read your saved passwords straight out of Windows. |

### Unlock everything

**Unlock everything** is a button under the four switches. It shows one confirmation that lists what each switch risks. If you press **Yes, turn on all four**, it turns on those four switches. It does not turn on **Saved logins** itself and does not change any login's setting. Press **Cancel** to leave everything as it was. It works only at this computer's own screen. You can turn each switch off again one at a time.

## Where Trigami signs in

Trigami signs in at one of three places. The place is chosen by the project's browser setting and your switches.

1. **Trigami's own hidden browser** (the default). A throwaway browser profile that nobody sees. Needs only **Saved logins** on.
2. **A visible Trigami browser window.** Turn on **Show the Trigami browser window** (Settings > Safety > Web) and **Use saved logins in a visible Trigami browser window**. Screen watching (Eyes) pauses on that window while a signed-in page is showing. If Trigami cannot confirm that, it does not sign in.
3. **Your own Chrome or Edge**, through the Trigami browser extension. Needs the extension set up and paired (it is a Pro feature, see [Web browsing](web-browsing.md)), the project's Browser profile set to **My browser (extension)**, and **Use saved logins in my own browser (through the Trigami extension)** on. Trigami types into the tab it is using.

Saved logins do not work when a project's Browser profile is **My own Edge profile** or **My own Chrome profile**.

### After you update Trigami

The extension in your browser does not update by itself. After a Trigami update:

1. Open **Settings > Connections**.
2. Press **Save the extension to a folder** again.
3. Open your browser's extensions page (for example `edge://extensions`) and press **Reload** on the Trigami extension.

Do this after each Trigami update that changes the extension. Until you do, own-browser sign-ins answer "The browser extension is not connected, or it needs an update."

## When a login is not used

Trigami refuses to fill, and says why, when:

- **Saved logins** is off, or the switch for that place is off.
- **Computer control** is on.
- A command Trigami started is still running. This is refused so that a command cannot read the password while it is typed. The one exception is a login set to **Use without asking, even when nobody is watching** in a run where nobody is watching with its switch on, or a Braveheart run with **Use saved logins in Braveheart runs** on.
- The page is not on the exact address you saved, or is not `https`.
- The sign-in form belongs to a sign-up page or sends the password to another website.
- Braveheart is on and **Use saved logins in Braveheart runs** is off. Turning Braveheart on then also forgets every "yes for this chat" and closes filled browsers. With the switch on, Braveheart does not close them, and the login follows its normal setting. The fill card is never answered for you by Braveheart's wait. The Braveheart line "Ask before using a saved login" decides the rest: with it off, Braveheart may use any saved login without asking (see [Safety settings and Braveheart](safety-and-braveheart.md)).

## Recent sign-ins

**Recent sign-ins** at the bottom of the section lists the last 50 saved-login events in plain words, without any password. Each line says where it happened (Trigami's own hidden browser, a visible Trigami window, or your own browser), whether you were asked, and which setting allowed it.

## Managing logins from a phone or another computer

With [Trust devices on my home network](trusted-home-devices.md) on, and a secure (`https`) address, a trusted device can add a login, replace a password or code, edit a name, lower a login's setting or clear its tick, delete one, and turn a switch off. Anything that carries a password is refused over plain `http`, and the page hides the password boxes then ("Saved passwords can be sent from another device only over a secure (https) connection.").

These stay at this computer's own screen: turning **Saved logins** on, turning on any of the four switches, **Unlock everything**, raising a login's setting (or ticking the act box), and **Delete all saved logins**. When a home device lowers a login's setting you get one notice.
