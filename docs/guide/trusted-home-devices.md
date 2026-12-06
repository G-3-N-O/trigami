# Trusted home devices

"Trust devices on my home network" lets a phone or another computer in your house do almost everything you can do at the computer that runs Trigami, without walking over to it. It is **off** by default. Turn it on only if nobody else uses your network and nobody else could get your private Trigami link. It is a separate page from [Remote access and your phone](remote-access.md), which is about reaching Trigami from outside the house.

## What it does

With the switch on, a browser on your home network that has your private Trigami link can do what you can do at this computer, as your Windows user. That includes adding tools that run programs, approving lessons and skills that have no scripts, and managing saved logins in a limited way.

A few things always stay at this computer's own screen, whatever the switch says:

- **Turning this switch on**, and accepting, deleting or resetting a change that the tamper check found (that record also protects this switch).
- **The admin helper**: installing or removing it, because Windows shows its administrator prompt at this computer.
- **Showing saved secrets**: the private alert address.
- **Anything that opens access from outside your home network**: remote machines (setting one up, changing its address, trusting it, turning it on, saving its password, cleaning it up), letting devices outside your home network approve lessons, the phone bot's token, turning the phone link on, pairing a phone, and turning on tasks from Telegram.
- **Sending a saved secret to a new address**: changing the email server or sign-in name while an email password is saved, pointing a model that uses a saved key at a new address, and changing where a tool server connects or what it runs while it has saved secrets.
- **Widening saved logins**: turning **Saved logins** on, turning on any of its four switches, **Unlock everything**, letting a login be used with less asking, and **Delete all saved logins**. See [Saved logins](saved-logins.md).

If you try one of these from a trusted device, the page says it can only be done at the computer, and names it.

Approvals made from a trusted device are recorded as made from "home" in the activity record, so you can tell them from approvals made at the computer.

## Turn it on

You can turn it on only at the computer that runs Trigami.

1. Open **Settings > Safety**.
2. Open the row **Other devices**.
3. Turn on **Trust devices on my home network**.
4. Read the warning and press **Turn it on**.

Turn it off the same way, with the switch. You can turn it off from any device, including a trusted one.

## What counts as "home"

The trust applies only to a request that Trigami can tell came from a device inside your house. All of these must be true:

1. The window is listening on **one specific private address** of this computer (for example `192.168.1.20`). `--host 0.0.0.0`, which listens on every address, never counts. See "Listening on your home network" in [Remote access and your phone](remote-access.md).
2. The device and the computer are on the **same private network** (`10.x`, `172.16` to `172.31` or `192.168`), and that network is at least a `/16`.
3. The device opened the address that the window listens on or a name on its certificate. A `localhost` name never counts.
4. The request did not pass through a **proxy**, a **tunnel** or **Tailscale** (including Tailscale Serve), and the computer's network adapter is not a VPN adapter such as Tailscale, ZeroTier, WireGuard or OpenVPN.
5. The request did not come from your **router** forwarding traffic in.
6. The device has your **private Trigami link** (the one with the token).

If any of these fails, the device is treated as an ordinary remote device and the switch does nothing for it. Settings then says "This device is not on your home network, so some actions stay locked."

On a device that is not at the computer, the switch row says "Turn this on at" followed by the computer's name until it is on, and "This device counts as your home network" when it is.

## Related setting

Under the same row, **Allow these when this page is opened from another computer** is a different switch. By default, Trigami refuses Braveheart, the trusted-machine level and the other automatic settings for a page opened from another computer. Turn that switch on only for a computer on your own network that you trust, such as a virtual machine you run Trigami in; anyone who can open the page could then run those actions.

## When not to use it

Leave it off if other people use your network, if your Trigami link may have been shared, or if you use a shared or public Wi-Fi.
