# Web browsing

The assistant can read the web in two ways. For a simple lookup it uses its **web search** and **page fetch** tools. They are faster and cheaper and need no browser. For pages that need a real browser, such as pages built with JavaScript, it uses your installed Microsoft Edge (else Google Chrome), running hidden. This page explains both, the levels you can choose, what always asks you first, and the warning about your own browser profile.

## Reading the web without a browser

Search uses DuckDuckGo. When DuckDuckGo asks for a human check or gives an error instead of results, the same search goes to Keenable, a search service that lets programs search without an account. Each service sees your search words and your internet address; Keenable says it keeps a record of searches. By default the assistant reads public pages only, with GET requests, a size cap and a time limit. It asks before it reaches your own computer or home network (your router, other computers at home). The browser refuses those addresses too.

Change these under **Settings > Safety > Web**:

| Setting | Choices |
| --- | --- |
| **Reading the web** | Read public pages by itself (default), Ask me before every fetch, Allow everything else |
| **Sending data to websites** | Never (read only) (default), Ask me each time, Allow |
| **Reaching this PC and your network** | Ask me each time (default), Allow |

"Allow everything else" still follows **Reaching this PC and your network** for private addresses.

The assistant also searches on its own when it is unsure how something is done, before it builds an algorithm it does not know well, and when an error is still not understood after one honest look. There is no limit on searches, and the same question asked twice in one run reuses the first answer. Each search shows in the step list as one line with its question and how many results it found. To switch search off, open the tools list and turn off **Search the web** (turning off **Fetch web pages** switches it off too).

## The browser level

Under **Settings > Safety > Web > Web browsing**, **How much it may do in the browser**:

- **Off** (the default): the assistant asks once per session. If you say yes, it browses at the Look only level until you close the app.
- **Look only**: open an address, read the page, follow links, scroll, go back, and use a search box. It cannot click buttons, fill in forms or download.
- **Full** (part of Trigami Pro; without a license the level falls back to Look only): Look only, plus click a numbered button or link, fill in and send forms, and download files.
- **Braveheart** sets the level to Full while it is on. Your own choice comes back when you turn Braveheart off.

Other settings in the same place:

- **Search engine for browsing**: Bing (default), Google or DuckDuckGo. This is where the browser types its searches.
- **Show the Trigami browser window**: off by default, so the browser runs out of sight. Turn it on to watch it.
- **Most pages per run**: the browser stops opening pages after this many in one run (30 by default, 1 to 500).
- At a bot check, Trigami stops and tells you. It never solves CAPTCHAs.

## What always asks

At the Full level, typing into a **password field** always shows you a card first. So does anything that may spend money: a form or button on a page with payment fields (card number, security code, IBAN), or a button that says pay, buy, purchase, place order, checkout, subscribe, donate or confirm payment. No setting, profile or "allow all for this chat" turns these cards into an automatic yes. Under Braveheart they follow the line "Ask before posting, sending, deleting or downloading in a browser": with it on they wait and are approved after the wait unless you answer; with it off they are allowed at once. A task handed over by another AI program in worker mode is refused instead of asked. See [Worker mode](worker-mode.md).

## Saved logins

Under **Settings > Safety > Saved logins**, Trigami can keep a login for a site so the assistant can sign in for you. It is **off**, and the assistant cannot sign in to websites for you until you turn it on. A saved password is never shown again, not even to you. You can replace or delete it, and every sign-in is listed without the password. The panel explains each place a login may be used and what it risks.

## Downloads

Downloads work at Full only. A downloaded file is saved only in the `downloads` folder of the project, under a cleaned-up name. A file over 200 MB is canceled. Trigami never opens or runs a download.

## Which browser profile

Each project chooses a profile: **Projects**, the project, **Browser profile**. The project's page shows it as "Browser: ...".

- **Trigami's own profile (clean, nothing signed in)** is the default. It is a fresh, empty profile kept in Trigami's own folder and thrown away afterward. Nothing is signed in, there are no cookies and no saved passwords.
- **My own Edge profile (signed in as me)** or **My own Chrome profile (signed in as me)**. The assistant uses your real browser profile. Choosing it asks you to confirm. If that browser is open, close it first, because a profile cannot be shared while in use. Trigami never copies the profile and never reads saved passwords.
- **My browser (extension)** (Pro). The assistant browses in your normal, signed-in Edge, Chrome, Brave, Vivaldi or Opera through the Trigami extension. It works in its own Trigami window and only on sites you allow. Posting, sending, publishing, deleting, signing in, changing an account and anything that may spend money always ask, and a password is never typed. Set it up under **Settings > Connections** (**Set up my browser**). Details are in the in-app Help page "Browse in your own browser (the Trigami extension)".

> **Warning about your own profile.** With your own profile the assistant can see and act in every site you are signed in to: your email, your bank, your work accounts. A web page can also hide text meant to trick the assistant (this is called prompt injection). Use your own profile only for a project you trust, and keep anything sensitive in a separate browser profile that you do not choose here. Password and payment cards still ask you every time, but the safest setting is Trigami's own profile.

## Tasks started by another program

A task started by another AI program in worker mode uses Trigami's own profile, never your Edge or Chrome profile, and the browser is off for workers until you switch it on (**Settings > Connections > Use Trigami as a worker > Allow the web browser**). A worker task can use your extension browser only if you also switch on **Let those tasks browse in my own browser** and list the sites. That is off by default. The program that started the task receives everything the task reads, so read the warning before you turn it on. See [Worker mode](worker-mode.md).

## Tips

- Prefer search and fetch for facts and documentation. Use the browser only when a page is empty without it.
- Keep Web browsing at Look only unless a task really needs forms.
- Watch the Live work panel. Every page opened is listed.
- If a page will not load, see [Troubleshooting](troubleshooting.md).
