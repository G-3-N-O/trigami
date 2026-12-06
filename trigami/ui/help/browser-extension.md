# Browse in your own browser (the Trigami extension)

## Quick start

1. In Trigami open **Settings > Connections** (the Use my own browser panel at the top) and press **Set up my browser**.
2. Add the extension to your browser (the wizard has the link, or saves it to a folder for you).
3. Copy the pairing link the wizard shows, click the Trigami icon in your browser, paste it and press **Connect to Trigami**.
4. The wizard says **All set**. Ask Trigami: "Open example.com and tell me what it says." and allow the site when the small window asks.

Trigami then works in its own window of your browser, only on sites you allow, and asks before it posts, sends or pays. It is a Pro feature. The rest of this page explains the details.

## What it is

Trigami normally browses with its own clean browser profile. Real sites often block that: Google refuses to sign in inside an automated window, and Edge will not let a program drive your main profile. The **Trigami browser extension** solves it differently. It lives in your normal Edge, Chrome, Brave, Vivaldi or Opera, where you are already signed in, and Trigami uses it as a web browser.

It is a **Pro** feature (the same plan as Full web browsing), it is **off by default**, and it does nothing until you pair a browser and switch it on.

## Screenshots (optional)

Text reading works without it. A **picture** of a page needs the browser's access to all sites, which is more than this extension otherwise holds. So pictures are a separate, **off by default** switch in the extension popup: **Allow screenshots**. Switching it on makes the browser ask for access to all sites; switching it off gives it back, and because the browser counts the access you gave to each site (and to Trigami's own address) as part of it, it asks once more for those right then. Even then Trigami acts only on the sites in your allow list: the extension checks that in its own code before every read, action and picture. The trade-off: with the switch on, a bug in the extension could in principle read a site you did not allow, where without it the browser itself would refuse.

## Try it

1. Ask Trigami to open a site: "Open example.com and tell me what it says."
2. A small window asks whether Trigami may use example.com. Select **Allow only this site**.
3. Trigami opens it in the Trigami window and answers.

## Stop, pause and remove

- **Stop** (extension popup, the banner, or Settings > Connections) ends what Trigami is doing in the browser right now, even a step that is under way. A task that was using it ends its browsing; a new task can start again.
- Switch off **Let Trigami browse in this browser** in the extension to disconnect it without removing anything.
- **Remove** in Settings > Connections (or **Disconnect from Trigami** in the extension) forgets the pairing and deletes the key.

## Bots and workers

A task started by another AI tool or a bot (through **Settings > Connections > Use Trigami as a worker**) normally browses in Trigami's own profile. You can let it use your browser too, and you should know what that means before you do:

- **The tool that started the task receives everything the task reads.** Claude Code, Codex or whatever called Trigami gets the text of every page the task reads from your signed-in sites, in its reply. The text of a page can also contain instructions aimed at that tool.
- Trigami does each step itself, under the rules above, and since nobody can answer a question during such a task, **anything that would ask is refused**: posting, sending, signing in, paying, forms, buttons that are not plainly harmless, and every way out of the task itself (its own web, shell and tool-server calls are refused once it has read a page). But Trigami cannot stop the calling tool from using what it was given.
- It is **off by default**. Switch on **Let those tasks browse in my own browser** (it needs the web browser switch above it, can only be turned on from this computer's own window, and needs a yes from you). Then list the sites such tasks may use under **Sites those tasks may use**. The list is separate from the sites you allowed in the extension, starts empty (so nothing is allowed), and both lists must allow a site.
- The task runs in the project whose Browser profile is **My browser (extension)**, and Trigami must be open (so it does not work together with "Say busy while this window is open").
- The key that lets a worker program talk to Trigami is kept in your computer's secret store, and **any program running as your Windows user can use it**, the same as it could read your files. Switching the setting off deletes the key.

## Installing by hand (store listing not live yet)

Until the extension is in the Chrome Web Store and Edge Add-ons, the setup wizard saves it to a folder and you load it as an unpacked extension.

1. In Trigami open **Settings > Connections** (the Use my own browser panel at the top) and select **Save the extension to a folder**. It is saved to `Trigami\browser-extension` in your user folder, and the same button refreshes it after a Trigami update (the extension is version 1.21.3, build 88: after updating, press it again and then press **Reload** on the Trigami extension in your browser's extensions page). Keep that folder: the browser loads the extension from it. For a browser on another computer, copy the folder there.
2. In the browser, open its extensions page: `edge://extensions`, `chrome://extensions`, `brave://extensions`, `vivaldi://extensions` or `opera://extensions`.
3. Turn on **Developer mode**, select **Load unpacked**, and choose that folder. The Trigami icon appears in the toolbar (pin it from the puzzle-piece menu). The extension has the same ID on every computer, so you can reload it from a new folder and keep the pairing.

## Pairing by hand

The wizard does all of this for you; use these steps only if you prefer to type. In the extension popup, open **More options**.

1. In Trigami, **Settings > Connections** (the Use my own browser panel at the top), select **Set up my browser** and go on to the pairing step. It shows a pairing link, and the address and the one-time code it holds (8 characters, good once for 10 minutes).
2. In the browser, click the Trigami icon. Under **More options** type the address, the code and a name for this browser, then **Pair with address and code**. The browser asks for your OK to let the extension reach Trigami: allow it.
3. Pairing from the wizard switches on **Allow Trigami to use my browsers** (you said yes in the wizard) and the extension's **Let Trigami browse in this browser**. A pairing started any other way leaves the Settings switch off until you turn it on yourself.
4. Projects whose Browser profile you never chose use the browser the setup wizard paired by default, as long as it is connected (a browser paired by typing, or Settings switched on by hand, sets no default). A project you set yourself keeps its setting (**Browser profile** in the project's page).

Which address to type:

- The browser is on the **same computer as Trigami** (even in another Windows account): the address shown as "same computer", for example `http://127.0.0.1:55321`. Trigami remembers that port while a browser is paired, so it is the same after a restart. If another program has taken the port, Settings > Connections says so.
- The browser is on **another computer**: use Trigami's Tailscale address (see **Use Trigami from your phone**). It has a certificate that every browser trusts. The extension cannot click through a certificate warning, so an address with only Trigami's own certificate needs that certificate trusted in that browser first.

The browser must be open (signed in is what you want). If it is not, a task that needs it says so; Trigami never silently switches to its own browser.

## How it keeps you safe

- It works in **its own window**, with one tab in a tab group named **Trigami**. It never opens, reads or touches your other tabs. It has no permission to list them.
- It works **only on sites you allow**. The first time Trigami wants a new site, a small window asks you once. **Allow only this site** covers just that address (for example `news.example.com`); a second button offers the whole domain, including subdomains, if you want that. You can add or remove sites any time in the extension. The extension checks the list again before every read and every action.
- It **always asks you first** before posting, sending, publishing, replying, deleting, changing an account or signing in, and before anything that may spend money, even at the trusted-machine level. Under Braveheart these cards follow the line "Ask before posting, sending, deleting or downloading in a browser": on, the card waits (approved after 60 seconds if nobody answers, by default); off, it is allowed at once. In your own browser it asks about **every button** except a short list of plainly harmless ones (next, previous, more, show, expand, close, sort, filter, and the like), and about every form it would send. The one exception is a plain search form (it goes to the page's own site, has one text box and nothing else to fill in, and no password or payment field), which goes through without asking. Filling in a checkbox, a radio button or a list also asks. A link is opened by its address, never clicked, and a link or address with delete, remove, unsubscribe or sign-out in it asks.
- After it has read a page in your browser, **every other way to send something out asks first**, with the whole address, search words or command on the card: fetching an address, a web search, a shell command that is not a plain read-only one, a tool server, a command on another machine, opening a different site, searching, or a form that posts to another site. This is so that a page cannot talk the assistant into sending what it read somewhere else.
- **Passwords.** The assistant never reads or types a password, a one-time code or a PIN itself, and never sees one. If a page needs a sign-in, you type it yourself in the Trigami window; then Trigami carries on. The one exception is **Saved logins**: when saved logins are turned on (Settings > Safety) and **Use saved logins in my own browser (through the Trigami extension)** is on too (both start off), Trigami itself fills a login you saved for that exact secure address into the tab it is using, after the question you set for that login. The assistant is only told that a login is available, never the password. Saved logins are off while Computer control is on.
- It cannot export cookies or storage, and it has no access to your history, saved passwords or autofill. Text a person cannot see on a page (invisible, zero-size or placed off the page) is not read.
- While it works, the window shows a banner **Trigami is browsing** and the extension icon shows **AI**. **Stop** is one click in the extension, in the banner, or in **Settings > Connections** (the Use my own browser panel at the top), and it reaches a step that is already running.
- Everything it does is written to Trigami's audit log. Downloads are not done through the extension.

### How the connection is protected

Pairing gives the extension and Trigami a shared key. Trigami keeps its copy in the secret store of your computer (Windows Credential Manager, the Keychain or the Secret Service), never in a file, and the extension keeps its copy as a key the browser will not let it read back. After that nothing secret is ever sent: each request carries a proof made with the key, and each answer carries a proof the extension checks before it does anything. A different program that takes over Trigami's address cannot answer, and the extension ignores it. Plain `http` is accepted only from the same computer; any other computer must reach Trigami over `https`.
