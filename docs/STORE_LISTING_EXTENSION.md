# Trigami browser extension: store listing text (Chrome Web Store and Edge Add-ons)

Package to upload: `dist/trigami-extension-store-<version>.zip` (`python tools/build_extension.py --store`). It is the same extension as the folder version, with the manifest `key` removed (a store assigns its own id and signing key). Nothing here has been submitted. The owner submits it himself.

## Name and summaries

- **Name (max 75):** `Trigami`
- **Short description (max 132; this is also the manifest `description`):** `Lets your Trigami app browse in its own tab of this browser, only on sites you allow, only after you pair and switch it on.`
- **Category:** Productivity (Chrome Web Store). Edge Add-ons: Productivity.
- **Language:** English (United States).

## Long description (paste into "Description" on both stores)

```
Trigami is an AI assistant app that runs on your own computer. This extension lets Trigami use the browser you already have, signed in as you, instead of a blank browser that real sites often block.

How it works
- You install the extension, then open Settings > Browser in the Trigami app and press "Set up my browser". Trigami shows a pairing link. You paste it into this extension and press Connect. That is the whole setup.
- Trigami then works in its own window of your browser, in a tab group named Trigami. It never opens, reads or touches your other tabs.
- It works only on sites you allow. The first time Trigami wants a new site, a small window asks you once. You can remove a site any time in the extension.
- It asks you first before it posts, sends, publishes, deletes, changes an account or spends money, and before almost every button or form. It never reads or types a password.
- A banner on the page and an "AI" badge on the icon show when Trigami is browsing. Stop is one click in the extension, in the banner, or in the Trigami app.
- Everything it does is written to the audit log in the Trigami app.

What you need
- The Trigami app (trigami.dev), installed on a computer you control. The extension does nothing on its own: it connects only to the Trigami address you paste, and only after pairing.

Privacy
- The extension has no server of ours. It talks only to your own Trigami app (on this computer, or over HTTPS to your own computer). No browsing data goes to us or to anyone else by the extension.
- It cannot see your history, cookies, saved passwords or autofill, and it has no permission to list your tabs.
- Optional: "Allow screenshots" is off by default. A picture of a page needs the browser's access to all sites, so the extension asks only when you switch that on, and Trigami still acts only on the sites you allowed.
```

## Single purpose (Chrome "Single purpose" field)

`Lets the user's own Trigami desktop app browse the web in a dedicated tab group of this browser, on sites the user explicitly allows, under the user's control.`

## Permission justifications (Chrome "Permission justification" fields; Edge asks for the same in its notes for certification)

| Permission | Justification to paste |
| --- | --- |
| `storage` | Keeps the extension's own settings in the browser: the paired Trigami address, the on/off switches and the list of sites the user allowed. Nothing else is stored. |
| `scripting` | Runs a small page-reading and page-action script, only in the one tab the extension created for Trigami, and only after code in the extension checks that the tab is on a site the user allowed. The script reads the visible text and controls of the page and performs a click or text entry that Trigami asked for after the user's approval rules. It never runs in other tabs. |
| `alarms` | Wakes the extension's background worker once a minute so the connection to the user's Trigami app stays alive while the browser is idle (Manifest V3 workers are stopped when idle). |
| `tabGroups` | Puts the one tab the extension uses into a tab group named "Trigami", so the user can see which tab Trigami is working in and keep their own tabs separate. |
| Host permissions (optional, `*://*/*`) | Optional only. Never granted at install. The browser asks the user, per site, the first time Trigami wants a site ("Allow only this site"), and once for the address of the user's own Trigami app when pairing. The extension also checks its own allowed-site list in code before every read and action. |
| Host permission (optional, `<all_urls>`) | Optional and off by default. Requested only when the user switches on "Allow screenshots" in the popup, because the browser's tab-capture API (`captureVisibleTab`) works only with access to all sites. The user can switch it off and the extension gives the permission back. Trigami still acts only on the allowed sites. |

No `tabs`, `activeTab`, `cookies`, `history`, `webRequest`, `downloads`, `nativeMessaging` or `debugger` permission, and no content scripts declared in the manifest.

### Remote code

Answer **No**, the extension does not use remote code. All JavaScript is in the package; the page script is injected from the package. Trigami (the user's own app) sends data and commands (go to this address, read this page), never code. There is no `eval` and the extension-page CSP is `script-src 'self'`.

## Privacy practices tab (Chrome Web Store) and Edge "Properties" / privacy answers

- **Data collected:** The extension itself collects nothing for the developer. Content of web pages the user lets Trigami read is sent only to the user's own Trigami app (a program on the user's own computer or reached over the user's own HTTPS address), at the user's request. Check these Chrome data types as "handled" only in that sense: **Website content** (text of allowed pages, sent to the user's own app). Since 1.16.0 also **Authentication information**: when the user turns on "Use saved logins in my own browser", the extension receives one of the user's own saved logins from the user's own Trigami app (encrypted for that one message), types it into the matching sign-in page of a site the user allowed, and keeps nothing; it never reads a password field and never sends a password anywhere. Do **not** check: personally identifiable information, health, financial and payment, personal communications, location, web history, user activity (keystrokes, clicks, mouse), others. If a reviewer requires the closest match for "activity", explain that actions are performed on the user's allowed sites only at the app's command and are logged in the user's own app.
- **Certify:** I do not sell or transfer user data to third parties outside the approved use cases; I do not use or transfer user data for purposes unrelated to the item's single purpose; I do not use or transfer user data to determine creditworthiness or for lending.
- **Privacy policy URL:** `https://trigami.dev/privacy` (**check that this page exists before submitting**; both stores require a working privacy policy link for an extension that handles website content. Not verified here.).
- **Support URL / website:** `https://trigami.dev`
- **Does it use remote code?** No.
- **Test instructions for the reviewer (Chrome "Test instructions", Edge "Notes for certification"):**
  `The extension works only together with the free-to-install Trigami desktop app and does nothing without it. Without the app, open the extension popup: it shows a "Pairing link" box and "Not paired", and no permission is used. To test pairing you need the app; if you cannot install it, please contact the developer through https://trigami.dev for a prepared test machine and a Pro test license.`

## Screenshots to take (1280x800 or 640x400, PNG or JPEG; Chrome needs at least 1, up to 5; Edge up to 10)

1. The popup before pairing: the "Pairing link" box and Connect button.
2. The Trigami app, Settings > Browser, the wizard on the pairing step (link and Copy button).
3. The wizard finished: "All set".
4. The "Allow this site" window asking about a site (Allow only this site).
5. A page with the "Trigami is browsing" banner and the Trigami tab group.
6. The popup after pairing: the on switch, "Allow screenshots" off, the site list.

Small promo tile (Chrome, 440x280) and marquee (1400x560, optional): the Trigami icon (`trigami/browser_ext/icons/icon128.png`) on a plain background. Store icon 128x128 is in the package.

## When the store assigns its own extension id

The unpacked copy has the fixed id from the manifest `key` (`becgnkdnpdimagndgfaodpikionhdcng`). A copy installed from a store has an id the store assigns (one for the Chrome Web Store, a different one for Edge Add-ons), because the store package carries no `key`. Trigami's `/api/ext` accepts a browser Origin only from listed ids, so:

1. After the first upload, copy the item's id from the store dashboard (Chrome: Item ID on the item page; Edge: the Extension ID under the extension's overview or the Microsoft Edge add-on page URL).
2. Add each id to `STORE_EXTENSION_IDS` in `trigami/extbridge.py` (a 32-letter id a to p), release a Trigami build, and add the store page URLs to `STORE_URLS` in the same file so the wizard shows the store buttons.
3. To test a store build before that release, set the environment variable `TRIGAMI_EXTENSION_IDS` (comma separated) in the environment of the Trigami app. Nothing a web page or a window can reach adds an id; the list is code (or the app's own environment).
4. Pairing keys, the signed envelope and the rest of the trust model do not depend on the id. Only the browser-Origin check does.

Alternative if you want one id for everything: upload the zip once as a draft, copy the public key from the dashboard (Package tab), put it into `trigami/browser_ext/manifest.json` as `key`, and the unpacked copy will then have the store's id too. That changes the unpacked id, so existing unpacked users must re-pair; not done.
