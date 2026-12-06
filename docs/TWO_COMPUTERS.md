# Two-computer setup

One strong computer runs the model. A second computer (or a virtual machine) runs Trigami and uses that model. You open Trigami from a browser on any computer in your home. This page walks through it in order. Replace the words in angle brackets with your own values; this page never uses real addresses.

| Name used below | Meaning |
| --- | --- |
| **strong PC** | the computer with the GPU and the model engine |
| **agent PC** | the computer (or VM) where Trigami runs |
| `<STRONG-ADDRESS>` | the strong PC's home-network address |
| `<AGENT-ADDRESS>` | the agent PC's home-network address |

## 1. Share the model from the strong PC

The share listener only answers model questions. It never runs the AI's tools, reads a file or opens a shell on the strong PC. The tools run on the agent PC under that computer's own safety settings.

1. Start your model engine on the strong PC as you normally do.
2. In Trigami on the strong PC open **Models** and find **Share with my other computers**. Pick the model, pick `<STRONG-ADDRESS>` as the address to listen on, and select **Start sharing**.
   Or from a terminal: `trigami share --model <MODEL-NAME> --bind <STRONG-ADDRESS>`
3. The screen (or terminal) shows a 6-digit pairing code. It works once, for 5 minutes, and allows 5 tries.
4. Windows may block the other computers. Trigami never changes your firewall. Select **Copy the line** and run it in an administrator PowerShell. It opens only the private network profile, only the port and only the address you chose.

**What the listener can do:** answer a chat question, list the one shared model, and pair a new computer. Every other request gets a 404. **What it cannot do:** run a tool, read or write a file, start a program (except the optional wake commands you typed yourself), or be reached from the internet.

### Make it start when you sign in

The share only runs while the program runs. To start it at sign-in, create a scheduled task on the strong PC. A normal (not administrator) PowerShell window is enough for a task that runs as you.

1. Run the share once by hand with `trigami share --model <MODEL-NAME> --bind <STRONG-ADDRESS>` so the model and address are saved.
2. Create the task. Use the full path to `trigami.exe`, normally `%LOCALAPPDATA%\Programs\Trigami\trigami.exe`:
   ```
   schtasks /create /tn "Trigami share" /sc onlogon /rl limited /tr "\"%LOCALAPPDATA%\Programs\Trigami\trigami.exe\" share"
   ```
3. Sign out and in, or run `schtasks /run /tn "Trigami share"`, and check the **Paired devices** list.

The task must run as the same user who paired the computers, because the access tokens live in that user's secret store.

### The address can change

The share binds to one specific address. If your router hands out a new address, the share fails to start. In your router's settings give the strong PC a **DHCP reservation** (a fixed address for its network card). Do the same for the agent PC if you will type its address into a browser.

## 2. Pair the agent PC

1. Install Trigami on the agent PC and open it.
2. Open **Models**, find **Use a model on another computer**, type `<STRONG-ADDRESS>` (or select **Look for computers**), enter the 6-digit code and select **Pair and test**.
   Or from a terminal: `trigami pair <STRONG-ADDRESS>`
3. The model appears in the list marked "other computer". Choose it for your tasks.

## 3. Use Trigami from a browser on any home computer

The agent PC can serve its window to a browser. This is remote access, so Trigami insists on a token and on its safe settings.

1. On the agent PC, open the Trigami data folder (`%USERPROFILE%\.trigami`) and create or edit `gui.json` so it holds a long secret of your own (16 or more letters, digits, dot, dash, underscore or tilde):
   ```
   { "auth_token": "<YOUR-LONG-SECRET>" }
   ```
2. Start it bound to the agent PC's address:
   ```
   trigami gui --host <AGENT-ADDRESS> --port 8700 --no-window
   ```
   Without a configured token Trigami refuses to listen beyond the computer itself.
3. Allow the port on the agent PC's firewall, private profile only, in an administrator PowerShell:
   ```
   New-NetFirewallRule -DisplayName "Trigami window" -Direction Inbound -Protocol TCP -LocalPort 8700 -LocalAddress <AGENT-ADDRESS> -Profile Private -Action Allow
   ```
4. In any browser on your home network open `https://<AGENT-ADDRESS>:8700/?t=<YOUR-LONG-SECRET>` (HTTPS since 1.2.0, with a certificate made on that PC: trust it once as `docs/guide/remote-access.md` shows; the address, the fingerprint and the Windows thumbprint are printed at start and shown in Settings, About). The browser remembers you; later visits need only `https://<AGENT-ADDRESS>:8700/`.
5. To start this at sign-in, make a scheduled task for the command in step 2, the same way as in section 1.

Over the network some actions are refused on purpose (section 4 explains which). Anyone who has the secret can use the window, so treat it like a password.

## 4. Let the agent read a folder on the strong PC (Network machines)

This lets the agent look at files on the strong PC without running anything there with your full rights. It uses SSH and a dedicated account that can read only what you allow.

On the strong PC (administrator PowerShell):

1. Turn on the OpenSSH server: **Settings > System > Optional features > Add a feature > OpenSSH Server**, then `Start-Service sshd` and `Set-Service sshd -StartupType Automatic`. Keep its firewall rule on the private profile.
2. Create a local account that is not an administrator, for example `trigami-ro`, with a password you will not need to remember (you will sign in with a key).
3. Give that account read access only to the folder you want to share:
   ```
   icacls "<FOLDER>" /grant "trigami-ro:(OI)(CI)R"
   ```
4. Give the account no other rights. The assistant can reach whatever this account can reach, so keep it small.

On the agent PC:

5. Make a key without a passphrase (Trigami refuses keys that have one): `ssh-keygen -t ed25519 -f "%USERPROFILE%\.ssh\trigami_ro"`.
6. Put the public key (`trigami_ro.pub`) on the strong PC in `C:\Users\trigami-ro\.ssh\authorized_keys`. If SSH still refuses the key, remove every permission on that file except `trigami-ro` and SYSTEM.

Key sign-in is recommended. A password works too (Trigami hands it to the OpenSSH client once, through a one-time helper), but a key cannot be typed by a stranger and can be revoked by deleting one line.

### Add the machine

Adding a machine, changing its sign-in, accepting its fingerprint, storing a password and turning it on all give the assistant more reach. Trigami allows them only from the computer's own window, so a window opened over the network (section 3) refuses them. Making a machine safer (read only, a narrower folder list, turning it off) is allowed from anywhere.

To do the setup when the window is normally served over the network:

1. On the agent PC stop the network-bound instance (end the scheduled task, or press Ctrl+C in its window).
2. Start a loopback-only instance on the agent PC: `trigami gui --no-window --print-url --port 8701`. It prints an address that includes a one-time token (without `--print-url` it prints the token only in a terminal, never into a redirected log).
3. From the computer you are sitting at, tunnel to it. This needs SSH access to the agent PC: `ssh -L 8701:127.0.0.1:8701 <ACCOUNT>@<AGENT-ADDRESS>`.
4. In your browser open the printed address (it works because the requests now arrive from the agent PC's own loopback).
5. Open **Machines > Network machines** and add the machine: name, `<STRONG-ADDRESS>`, port 22, account `trigami-ro`, **Key file**, the path to `trigami_ro`, **Read only**, and the folder under "allowed folders".
6. Select **Test**. Check that the fingerprint shown is the strong PC's (on that PC run `ssh-keygen -lf C:\ProgramData\ssh\ssh_host_ed25519_key.pub`), accept it, then turn the machine on.
7. Press Ctrl+C in the loopback instance, close the tunnel, and start the network-bound instance again.

Now ask the agent to list the folder. Each use still asks for your approval unless you set the machine to "allow without asking".

## If something does not work

- **Pairing says "not reachable":** the share is not running, the address changed (see the DHCP note), or the firewall line was not run.
- **The browser page does not load:** check the port in the firewall rule, and that the instance is bound to the address you typed.
- **"Connection reset" during a Test:** the account, the key path or the folder permissions are wrong on the strong PC. The OpenSSH log there (Event Viewer > Applications and Services Logs > OpenSSH) says which.
