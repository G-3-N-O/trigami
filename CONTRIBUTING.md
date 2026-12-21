# Contributing to Trigami

Thank you for wanting to help. Trigami is a safety-minded tool, so changes are held to a careful standard. This page says how to get set up and what a good change looks like.

## Ways to help

- **Report a bug** or a confusing screen: open an issue with what you did, what you expected, what happened, your Windows version, the engine and model you used, and the build number (Settings, About). Remove anything private from logs first.
- **Report a security problem**: do not open a public issue. Follow [SECURITY.md](SECURITY.md) or email support@trigami.dev.
- **Improve the documentation**: the user guide is in `docs/guide/` and the in-app Help is in `trigami/ui/help/`. Plain words beat clever ones.
- **Fix a bug or add a small feature**: open an issue first for anything bigger than a few lines, so we can agree on the shape before you spend time.

## Set up from source

You need Python 3.12 or newer and git. Download the repository (clone it or unpack a release), then from its folder:

```
python -m venv .venv
.venv\Scripts\activate            # on macOS or Linux: source .venv/bin/activate
pip install -e ".[gui,tui,share,test]"
python tools/run_tests.py
trigami gui
```

`tools/run_tests.py` runs the whole suite in parallel, one process per test module (about 1.5 minutes on a 20-core PC instead of 12). It prints only the failures and a total. `python tools/run_tests.py test_gate test_agent` runs just those modules; `-j 4` picks the worker count; `--serial` runs one at a time. Plain `python -m unittest discover` still works and is the same suite, one process, slower.

The tests use a tiny fake model server on a random localhost port. They never contact a real model endpoint or the internet. Run them from the repository root.

## What a good change looks like

1. **Small and focused.** One idea per pull request.
2. **Tested.** Add or update a test in `tests/`. A change to a safety rule needs a test for the shape it allows and for every neighboring shape it must still refuse.
3. **Safe by default.** A new setting that makes Trigami ask less must default to the safer choice, show a visible warning when on, and be impossible for the model to change. Never add a key, a password or a token to a file.
4. **Plain words in the app.** Messages are written for a non-expert. Use American English.
5. **No new dependencies** without a discussion. The core keeps its required libraries to a short list (see `pyproject.toml`) on purpose.
6. **Docs updated.** If a screen or setting changes, update the matching Help page under `trigami/ui/help/`.

## Safety-sensitive areas

Changes to these files get an extra careful review, and we may ask for more tests: `trigami/policy.py`, `trigami/guard.py`, `trigami/sandbox.py`, `trigami/sandbox_net.py`, `trigami/protect.py`, `trigami/tools.py` (the shell and file tools), `trigami/browser.py`, `trigami/privacy.py`, `trigami/share/`, and anything that handles keys or tokens.

## Pull requests

- Describe what changed and why, and how you tested it.
- Keep the commit history readable. We squash when it helps.
- By submitting a pull request you agree your contribution is licensed under the same license as the project (see [LICENSE](LICENSE)). If the project later asks for a contributor license agreement, we will say so before merging.

## Community

Be kind. See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Release documentation checklist

- [ ] Compare the release notes and changelog with the controls that changed. Check defaults, upgrade behavior and access limits.
- [ ] Follow the steps in the user guide and F1 Help on desktop and phone. Check that Ctrl+K finds the setting and that the visible labels match.
- [ ] Update the guide index, reference and GUI API for changed options. Check links and confirm the packaged app includes Help.
- [ ] Run the documentation tests and record any gaps in the release QA notes before publishing.
