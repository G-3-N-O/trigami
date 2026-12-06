# Updates

Trigami can tell you when a newer version is out and, on a normal Windows install, install it for you in one click. Your settings, chats and projects are kept.

## What the check does

- It runs once shortly after Trigami starts, then once a day while Trigami stays open.
- It sends one plain request for one small file from trigami.dev (`https://trigami.dev/update/latest.json`). The request carries only the app's name and version (in the User-Agent, like `Trigami/<version>`). Nothing about you, your files or this computer is sent.
- If trigami.dev cannot be reached, or its file is missing or not valid, Trigami asks GitHub Releases instead: one request to `https://api.github.com/repos/G-3-N-O/trigami/releases/latest`, with the same User-Agent and nothing else. So a site outage never keeps a fix from you.
- If a newer version is listed, a notice appears with three buttons: **Update now**, **Later** and **Skip this version**. **Later** hides the notice for a day. **Skip this version** hides it until an even newer version comes out.

## What Update now does

1. Downloads the installer and shows the progress. The download comes from trigami.dev or from the Trigami release on GitHub (github.com and GitHub's own download servers); no other address is accepted, even as a redirect.
2. Checks it. The file must be exactly the size and SHA-256 listed in the update information, must be the genuine Trigami installer signed by G3NO SYSTEMS, LLC, must be unchanged since it was signed, and must be newer than the version you have. The same checks apply wherever the file came from.
3. Closes Trigami, runs the installer (its small progress window shows), and opens Trigami again. Just before the installer runs, the file is checked once more. This takes about a minute. Your settings stay as they are.

If anything fails, the update is not installed, nothing changes, and the notice says why, for example "The update was not installed: the download did not match its checksum. Nothing was changed."

## When Update now is not offered

The button is turned off, with a line saying why, when:

- You are not at the computer's own screen. Updates can be started only there, never from a phone or another computer.
- A task is running or waiting. You can choose **Ask me again when the task ends**: when the task is over, the notice comes back and you press **Update now** yourself. Trigami never starts an update on its own. **Cancel** drops that.
- Trigami was started without a window by a script or scheduled task, so it could not restart itself. Update it with the installer.
- Trigami is installed for all users on the computer, or this copy was not put in place by the Trigami installer (for example the portable `trigami.exe`). Download the new version from trigami.dev.
- Your version is too old to update directly. The notice then links to the download page.

## Turn it off, or check by hand

Open **Settings**, **About** (next to the version and build), and switch **Check for updates** off. Trigami then makes no request at all, to trigami.dev or to GitHub. **Check now** in the same place still works when the switch is off, because you pressed it. The line under it says when Trigami last checked and what it found.

## Install by hand

Every release is published on GitHub Releases (`https://github.com/G-3-N-O/trigami/releases`), and trigami.dev/download links there. Download `Trigami-Setup-<version>.exe` and run it over your current install; settings, chats and projects are kept. To check the file first, run `Get-FileHash .\Trigami-Setup-<version>.exe` in PowerShell and compare it with the SHA-256 in the release notes, and look for G3NO SYSTEMS, LLC under the file's Properties, Digital Signatures.

## For maintainers: what a release must carry

The updater reads the same facts from either place, and refuses the release if any is missing:

- **trigami.dev** serves `site/update/latest.json`: `version`, `build`, `url`, `sha256`, `size`, `notes`, `min_version`, `date`. The `url` is either `https://trigami.dev/download/Trigami-Setup-<version>.exe` or the GitHub release asset `https://github.com/G-3-N-O/trigami/releases/download/v<version>/Trigami-Setup-<version>.exe`. Older versions (before the GitHub fallback) accept only the first form; current versions accept both.
- **GitHub Releases**: a published release (not a draft or pre-release) tagged `v<version>`, with exactly one asset named `Trigami-Setup-<version>.exe`. The SHA-256 comes from GitHub's own asset digest, or from a `SHA256: <64 hex>` line in the release notes (if both exist they must agree). The release notes must contain a line `Build: <number>`, and may contain `Minimum version: x.y.z`. Those lines are removed from the notes the app shows.
- **To withdraw a bad release, do both:** delete the GitHub release (or mark it a pre-release) **and** fix `latest.json`. Current versions fall back to GitHub whenever trigami.dev's file is missing or invalid, so changing only one of them does not stop the offer.
