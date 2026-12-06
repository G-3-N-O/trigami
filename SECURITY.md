# Security policy

Trigami runs commands and changes files on your computer at a model's request, so security reports matter and are welcome.

## How to report a problem

**Please do not open a public issue for a security problem.**

Report it privately in one of these ways:

1. Use GitHub's private vulnerability reporting: the **Security** tab of the repository, then **Report a vulnerability**.
2. Or email **support@trigami.dev** with the subject "Trigami security".

Please include: the Trigami version and build (Settings, About), your Windows version, what you did, what you expected, what happened, and the smallest example that shows it. If a model or a web page is part of the problem, say which. Do not include real passwords, keys or private files; a made-up example is better.

## What to expect

- We acknowledge a report within 3 business days.
- We tell you whether we can reproduce it and how serious we think it is, usually within 10 days.
- We fix confirmed problems as fast as their seriousness calls for, and tell you before a fix is published.
- We credit you in the release notes if you want to be named.

## What counts

Things we want to hear about include: a way for the model or a web page to get Trigami to do something its settings forbid (read or write outside the allowed folders, run a command that should have asked, change its own settings or its audit log, skip a password or payment card); a way to escape the command sandbox or the network block; a way to read a stored key or token; a flaw in model sharing, pairing or the phone console (including the Tailscale and HTTPS path); an installer or uninstaller problem that leaves a system change behind.

Things that are known and documented, not vulnerabilities: a command **you approve** runs with your full user rights; **Braveheart** turns the protections off by design; the shell lock is a speed bump on command text, not a full sandbox; a prompt-injected web page can still try to steer a model (the permission gate is what limits the damage). If you find a way to make one of these worse than documented, that is worth reporting.

## Supported versions

Security fixes go into the latest release. Please test against it before reporting.

## Support

For help that is not a security problem, open an issue on the repository or email **support@trigami.dev**.

## Safe harbor

If you act in good faith, stay within your own computers and accounts, do not access other people's data, and give us a reasonable time to fix a problem before you share it, we will not take legal action against you for your research.
