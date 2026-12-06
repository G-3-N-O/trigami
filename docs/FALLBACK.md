# Fallback to Claude or ChatGPT

Trigami can hand a step to a stronger model when your main model is down or stuck. The fallback is only
another model: it answers text, and Trigami runs every tool itself under its own rules and sandbox.

Settings: Settings, Models, "Fallback model". Files: `<home>/fallback.json` (settings, no secrets) and
`<home>/fallback-usage.json` (calls today). A lock file, `<home>/fallback-usage.lock`, makes the count safe when
the app, the command line, the terminal view and the worker server run at the same time: they share one daily
count, and if the lock cannot be had the hand-off is refused rather than counted wrongly.

## Models you can add
| Option | How it works | Needs |
|---|---|---|
| Claude (API key) | Anthropic Messages API | `ANTHROPIC_API_KEY` environment variable |
| OpenAI (API key) | OpenAI-compatible API | `OPENAI_API_KEY` environment variable |
| Claude Code sign-in (opt-in) | runs `claude -p` with all tools off | `claude` installed and signed in |
| Codex CLI (opt-in) | runs `codex exec --sandbox read-only` | `codex` installed and signed in |
| ChatGPT plan (Continue with ChatGPT) | your own ChatGPT Plus or Pro account through OpenAI's open-source sign-in; no API key | `pip install "trigami[chatgpt]"` and an OS secret store (see below) |

API keys live in environment variables only. Trigami never reads, copies or stores a Claude Code or Codex sign-in.
The two program options are off until you accept the notice (`terms_ok = true` in the model entry, set only
by the local Add button). The Codex program is a full agent that Trigami cannot fully restrict, so it always asks first.

**Codex can read your files.** `--sandbox read-only` stops Codex from changing files, but it can still read any
file your account can read, and Trigami cannot narrow that: running it under Trigami's own OS sandbox would need
persistent folder grants on Codex's sign-in folder and a rebuilt process launcher, and it could not be tried
without a real Codex sign-in, so it is not done. The ask card says so each time. If you choose a Codex model
yourself as the MAIN model there is no card (choosing it was the decision, after the notice), so pick it only for
work where it may read your files. Claude Code has no such gap: every tool is off and each call is limited to one turn
(`--max-turns 1`).

## Continue with ChatGPT (your ChatGPT plan, no API key)
Settings, Models, Fallback model, "ChatGPT plan": press **Continue with ChatGPT**, sign in with your own ChatGPT
account in your web browser, and fallback requests run on your ChatGPT plan. This is OpenAI's open-source flow for
"Sign in with ChatGPT" plan usage (developers.openai.com/siwc, "ChatGPT plan usage"): no application, client secret
or partner key. Trigami never sees your password.

- **Sign-in.** The first time, the browser opens `https://auth.openai.com/api/accounts/authorize` with
  `client_id=dynamic_agent_client`, `agent_name_hint=Trigami`, a fresh `state`, `nonce` and PKCE (S256), a per-computer
  `ext_agent_host_id` (a random `urn:uuid:` kept in `<home>/chatgpt-host.json`; not a secret) and the scopes
  `openid profile email offline_access resource.invoke chatgpt.tokens.use.direct`. The callback comes back to
  `http://127.0.0.1:<port>/auth/callback` (never `localhost`; port 1455 when free). Trigami checks `state`, exchanges the
  code at `/api/accounts/oauth/token` with no secret, verifies the ID token (RS256 signature against OpenAI's JWKS,
  issuer, audience = the issued `oaiapp_...` client id, expiry, nonce) and saves the issued client id with the account.
  Signing in again with a saved account reuses that client id and sends `id_token_hint` and `login_hint`.
- **Plan use must be granted.** A valid sign-in alone does not allow plan use: the granted scopes must include
  `chatgpt.tokens.use.direct`. If they do not (you declined, or it is not enabled for the account or workspace),
  Trigami keeps the sign-in, says plainly that "ChatGPT plan use isn't enabled", sends nothing, and offers **Enable
  ChatGPT plan use** (repeats the sign-in with `prompt=consent`) or an API key instead.
- **Where the tokens are.** Only in this computer's secure store (Windows Credential Manager, macOS Keychain, Linux
  Secret Service), under the service name "Trigami ChatGPT", split into small pieces because Credential Manager caps a
  secret near 2.5 KB (new pieces are written first, then the pointer, then the old pieces are removed, so a crash during a
  refresh cannot lose the rotating refresh token). There is **no file fallback**: if this computer has no secure store, or
  the `cryptography` package is missing, the button says so and sign-in is unavailable. No token, authorization code or
  sign-in link is ever written to a file, the audit log, a log line, an error message or a response to the app window.
  The listener on `127.0.0.1` accepts one callback with the right `state`, logs nothing and echoes nothing.
- **Refresh.** Access tokens last an hour and refresh tokens 30 days (each refresh issues a new one). Trigami refreshes
  shortly before expiry under a lock (`<home>/chatgpt-refresh.lock`) that the app, the terminal view, the command line
  and the worker server share, re-reading the store inside the lock so only one of them refreshes. A refresh error that
  means the sign-in is over (`invalid_grant`, `refresh_token_reused`, expired, ...) clears the tokens and asks you to
  sign in again; a network or server error keeps them.
- **Requests.** `POST https://api.openai.com/v1/responses` with `store: false` and `stream: true`; the conversation is one
  user message, the system rules go in `instructions`, no tools and none of the fields the plan route rejects
  (`temperature`, `max_output_tokens`, ...). A request counts as done only after `response.completed`; a cut-off stream
  is an error. The model is the first one `GET /v1/models` lists for your account, or the one you pick in the panel.
  All endpoints are constants in the code: a `chatgpt` entry in `models.toml` can only have the base URL
  `https://api.openai.com/v1`, so a model-edited file cannot send the sign-in anywhere else.
- **Limits and errors.** Your plan's usage limit is shared with your other ChatGPT apps (Plus: a five-hour window; the
  window does not apply to Pro); see "Manage usage" at https://chatgpt.com/settings/usage. Plan errors are shown as what
  they are (not eligible, usage limit reached, temporarily unavailable) and never switch billing; Trigami will not
  loop through sign-ins on them.
- **Same rules as every fallback.** It counts toward the daily cap (a first setup through a sign-in route starts Unlimited; an API key starts at 30 calls; cross-process lock), asks first by
  default (the card says the conversation goes to OpenAI and runs on your plan), and every hand-off is a `model_fallback`
  audit entry. Braveheart changes none of this; the spend-cap files stay protected. Sign-in actions are audited as
  `chatgpt_signin` / `chatgpt_signout` with fixed words only (no email, no token).
- **Sign out** revokes the refresh token at OpenAI, clears every token on this computer and keeps the account's client id
  and the host id. If OpenAI cannot confirm the revocation, Trigami tells you; you can disconnect Trigami in ChatGPT
  settings. Only this computer's own window can start or end a sign-in, never a remote one.
- **The button** reads "Continue with ChatGPT". OpenAI's white logo file belongs at
  `trigami/ui/static/chatgpt-logo-white.svg` (taken from OpenAI's sign-in button assets); until it is there the
  button shows the text alone.

## When it happens
- the main model's call fails (server down or unreachable);
- the main model makes N bad or invalid steps in a row (default 3);
- you pick the fallback model yourself with the model dropdown or `/model`.

"Ask me first" is the default; "automatic" skips the card. A daily cap bounds the total: a first setup through a sign-in route starts Unlimited, an API key starts at 30 calls, and you can change it under Models, Fallback model (Unlimited checkbox or a number).
Each answer is labeled with the model that gave it, and each hand-off appears in the activity log.

Every hand-off is also written to the audit log (`audit.jsonl`, entry `model_fallback`): the two model names, the
trigger (`down`, `stuck`, or `manual` for a Claude or Codex program you chose as the main model), the outcome
(`answered`, `declined`, `capped`, `failed`), whether you said yes, and the call counts for today and for the run.
It never holds the conversation, an error text, a key or a token.

## Braveheart and the spend limit
Braveheart means no rules for you, but the daily limit protects your money, so it is the one thing Braveheart does
not unlock. While Braveheart is on, the assistant cannot write `fallback.json` (which holds the limit) or
`fallback-usage.json`/`fallback-usage.lock` (the count), and a shell command that names them is refused. You still
change the limit yourself in Settings, Models, Fallback model. The shell check is a text match, not a sandbox
(Braveheart has no OS sandbox), so as a second line the running program also remembers the highest count it has seen
today: deleting or rewriting the usage file mid-run cannot lower it.

## Loop guard
Program children get `TRIGAMI_NESTED_DEPTH` (current value plus 1). Trigami refuses to start Claude or Codex when
the value is already 1 or more, and an MCP server built on Trigami should refuse to run when it sees it.
