# Admin helper (build 38a, item 4d)

An optional Windows service the person installs once from Settings (one Windows prompt). It installs a fixed list of
tools for everyone on the PC after the person clicked a card in Trigami, with no Windows prompt each time.

Source: `private/adminhelper/TrigamiAdminHelper.cs` (in-box C# 5 compiler, built and signed by `packaging/build.py`),
`private/adminhelper/allowlist.txt` (embedded in the exe as a resource). Trigami's side: `trigami/adminhelper.py`.

## What the person sees

* Settings, Advanced, row "Admin helper": status, an Install or Remove button.
  Hint: "Lets Trigami install a short list of tools for everyone on this PC after you click, without a Windows prompt each
  time. Installing or removing it asks Windows once."
* With "Install new tools for: Everyone on this PC" and the helper ready, an install shows a locked card ("Install with the
  admin helper", "Install just for me instead", "Skip"). Only the click sends the request. Rule `admin.helper` is in
  `NEVER_AUTO_RULES`: Braveheart, allow-all and remembered answers never press it. Workers and text mode never use the helper.
* The Windows uninstaller removes the helper (`trigami/uninstall.py`, one Windows prompt, only when it is installed).

## How it is built

* Install (`--install --user-sid <SID>`, elevated): reads its own file once (writers locked out), writes it to
  `%ProgramFiles%\Trigami Admin Helper\` (protected DACL: SYSTEM and Administrators full, Users read and run), checks the
  copy is byte-identical and Authenticode-valid (`--allow-unsigned` only for development builds), records the SID in
  `installer-sid.txt`, creates `%ProgramData%\Trigami Admin Helper\` and `downloads\` (SYSTEM and Administrators only),
  registers the service (LocalSystem, automatic start, quoted path of the Program Files copy only) and starts it.
* Pipe `\\.\pipe\TrigamiAdminHelper`: `CreateNamedPipe` with FIRST_PIPE_INSTANCE, one instance, REJECT_REMOTE_CLIENTS and a
  DACL for SYSTEM plus the recorded SID only. After reading the request the service impersonates the client and refuses
  unless the token user is the recorded SID, the token is not restricted (`IsTokenRestricted`) and integrity is medium or higher.
* Request: one ASCII line, `INSTALL <package id> <32 hex nonce>` (or `PING`), at most 200 bytes, strict regex. A repeated nonce
  is refused. Reply: `OK <exit code>`, `FAILED ...` or `REFUSED ...`.
* Install: download the pinned https URL (manual redirects, https on every hop, size cap) into `downloads\<random>`, hold it
  open read-only, check SHA-256 against the pin and `WinVerifyTrust` (no revocation lookup), run it with the pinned
  arguments (30 minute limit; `.msi` through `msiexec.exe /i`), delete it. Exit 0, 3010 and 1641 count as installed.
  Every request and result goes to the append-only `%ProgramData%\Trigami Admin Helper\install.log`.
* Before every request the service checks that the data folders are real folders owned by SYSTEM or Administrators with no
  other allow entries; otherwise it refuses (a user cannot plant a junction or take the folder).
* Remove (`--remove`, elevated): stops and deletes the service, deletes both folders. The log is deleted with them (Trigami's
  own audit log keeps its record of each install request).

## Updating the allowlist

Edit `private/adminhelper/allowlist.txt` (id, version, kind, https URL on `download.microsoft.com`, `nodejs.org` or
`github.com`, lowercase SHA-256, fixed arguments) from the winget manifests
(`github.com/microsoft/winget-pkgs`, `manifests/<letter>/<publisher>/<name>/<version>/*.installer.yaml`, x64), download the
file and compare the hash, and keep `ALLOWED_IDS` in `trigami/adminhelper.py` equal (a test checks it). The helper must be
reinstalled from Settings to pick up a new list (Install again replaces the old copy).

## Honest limits

* The click is a user-experience gate, not a security boundary against other code running as the same user. The bounds are
  the allowlist, the hash pins, and the pipe check that keeps the command sandbox (restricted token) out.
* The elevated install step runs the copy under the app folder, which is user-writable on a per-user install. Windows shows
  the publisher in its prompt; an unsigned or foreign program shows as unknown. The step itself cannot vouch for its own file.
* Pinned versions age. A newer vendor release is not installed until the allowlist is updated in a Trigami release.
