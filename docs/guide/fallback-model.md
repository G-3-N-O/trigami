# The fallback model

The fallback model is an optional, stronger model (Claude or ChatGPT, for example) that Trigami can ask for help when your own model is stuck, not sure, or down. It only answers. Trigami still runs every tool itself, under your safety rules, and you decide whether each hand-off happens. It is off until you choose one.

## When Trigami uses it

There are three triggers. You can switch each one on or off.

| Trigger | Setting | What starts it |
| --- | --- | --- |
| Stuck | **When my model is stuck** (on when you set up a fallback) | Your model makes a number of bad steps in a row (**After N bad steps in a row**, 3 by default, 1 to 50), or a run stops making progress, or the same check fails 6 times in a row with edits in between. |
| Not sure | **When my model is not sure** (on when you set up a fallback) | Your model uses its **Ask for help** tool because it does not know the next step. It can ask once per step and never twice in a row. |
| Down | **When my model is down or unreachable** (off by default) | A call to your main model fails. |

You can also pick the fallback model yourself from the model list next to the Send button. That is your own choice, so no card asks.

You can switch off **Ask for help** for the next run under the tools list.

## What gets sent: the hand-over steps

Trigami starts with the smallest hand-off and goes up only when it must.

1. **Your own model looks first.** Before anything is sent, Trigami reads the real error, uses its saved lessons (see [Skills and Wisdom](skills-and-wisdom.md)) and, when web search is on, searches the web for the error (the words come from the failing check, not from the plan). If the search did not help, the fallback model is asked at once.
2. **One short question.** If that does not help, your own model writes one short question (what it is trying to do, what it tried, the exact error). Only that question goes to the fallback model. The card shows the exact text. The answer comes back as advice, and your model carries on. Every question about a failing check carries the whole failing command, the last 70 lines of its output and the function that holds the error, about 3,000 to 3,600 characters in all. Some questions also carry the text of project files the run has already read (up to 8,000 characters in all, secrets removed, never a file outside the project). In Ask mode the card shows that text first.
3. **One step by the fallback.** If the advice did not help, the fallback may do one step itself. For that it sees the conversation, so the card says so ("Hand this step to ..."). Your Memory notes go along with the conversation; reference pictures and recalled old chats never do. The very next step is your own model again. The fallback never takes over the rest of a run.
4. **Next round.** If that does not help either, that round of help is over. Help never runs out: a new problem gets the whole sequence again, and help that solved an earlier problem uses nothing up. A run stops only after two full rounds of help on the same failing output with nothing changing; it then asks you a specific question, and you can answer it or type "continue". Each help step shows as one line in the chat, for example "Searched the web: nothing useful." If the daily limit is used up, the chat says so.

Limits for each problem round: at most **two short questions and one step**, all counted together. A new problem starts a new round. The daily limit and the monthly dollar cap always hold. A fallback that takes over because your own model is down is not counted against these.

If you decline a card, leave it unanswered for ten minutes, or the daily limit is reached, the run goes on without the fallback or stops cleanly.

## Before handing over: Ask me first or Do it automatically

Open **Models > Fallback model > Advanced**. **Before handing over** has two choices:

- **Ask me first** (the default). A card shows what would be sent and to which model. You choose **Hand it over** or **Deny**.
- **Do it automatically**. No card. Use it only if you are happy to have your work sent without asking.

**Do it automatically** skips every card except two: a hand-off in Private mode (below) and the larger second look (see "Help before giving up"). Both always show a card.

Braveheart is separate. Under Braveheart, the line "Ask before sending text to a paid model" decides: with it on, the card is shown and approved after the wait unless you answer; with it off, hand-offs are allowed at once. The daily limit and the monthly dollar cap always hold.

The card also has a link, **Change this in Settings > Models > Fallback model**.

## The daily limit

**Hand-offs per day** is the most hand-offs Trigami makes in one day. The setting page says how many you have used today.

- The Claude and ChatGPT **sign-in** choices start with **Unlimited** ticked, because your own plan limits itself.
- The **API key** choices start at **30 a day**, because they cost money.
- A number of 0 means nothing is ever handed over. The page shows a warning in that case.
- The limit is shared by the app, the terminal view, the command line and worker mode. Braveheart cannot change it, even with every line off. Only you can, here.

Any Claude API key model (main model, fallback or job planner) also counts against a monthly dollar cap, $5.00 by default. The Claude (API key) card shows "This month: $0.42 of $5.00" and lets you change the cap. 0 turns Claude API calls off. The Claude sign-in choice is not counted.

## Set it up

1. Open **Models** in the sidebar and find **Fallback model**.
2. Choose one card. Each card has its own button:
   - **Claude (my sign-in)**: uses the Claude Code program and your own Claude plan. Press **Set up Claude**. If Claude Code is missing, Trigami asks once, then installs it for your Windows account only (no administrator approval). Your web browser opens on Claude's own sign-in page. Trigami never sees your password. When it works the card shows **Connected**. If something goes wrong, the card says what to do and **Set up again** tries again.
   - **ChatGPT (my sign-in)**: press **Continue with ChatGPT** and finish the sign-in in your browser. When you come back, Trigami adds the model and makes it your fallback and shows **Connected**. Requests run on your ChatGPT plan and share its usage limit.
   - **Claude (API key)** and **OpenAI (API key)**: paste your key and press the button. The key goes into your computer's secure store (Windows Credential Manager), never into a file, and is never shown again. **Remove key** forgets it. An environment variable with the usual name (`ANTHROPIC_API_KEY` or `OPENAI_API_KEY`) works too and wins if both exist.
   - **Another model from my list**: press **Use this model** for any model you already added.
   - **Off**: no fallback. Press **Turn fallback off**.
3. Pressing a card's button turns on **When my model is stuck** and **When my model is not sure**. The first time you set up a fallback, it also sets **Before handing over** to **Ask me first** and the daily limit (Unlimited for the sign-in choices, 30 for the API key choices). Under **Advanced** you can change those, turn on the down trigger, and press **Save fallback settings**.

**Add a local server** (below the cards) shows steps for LM Studio or vLLM running on this computer or your network. A local server needs no key and costs nothing.

Turning the fallback on, and pasting or removing a key, can be done only in this computer's own Trigami window, not over the network.

## Private mode

Private mode is a per-project switch (**Settings > Safety > More > Private mode**). While it is on, a hand-off sends only one short question of at most 600 characters, with a fixed one-line instruction, and nothing else. Never the chat, your files, tool output, the project name or folder paths.

- File paths, email addresses, IP addresses, web addresses, anything that looks like a key or token, the project and folder names, the computer's name and every word on your Private words list are replaced with `[redacted]`.
- The card cannot be turned off. **Do it automatically** is ignored. The card shows the exact text, a line such as "Scrubbed: 1 path, 2 private words", and the buttons **Approve**, **Edit** and **No**. **Edit** lets you change the text, which is scrubbed again before it goes.
- A tick box, **Don't ask again for this chat**, skips the card for that chat only.
- The scrubber finds patterns and listed words. It cannot catch a plain-words leak, so read the card.
- In Private mode the second look (below) is never done.

More about Private mode: [Safety settings and Braveheart](safety-and-braveheart.md).

## Help before giving up and the second look

Next to the fallback settings, **Help before giving up** has more settings:

- **Minutes without progress before I look for help**: how long a run may go without a finished step or a real change before Trigami counts it as stuck (8 by default). Inside a failing-check loop, edits alone no longer reset this clock; it counts from the last real progress.
- **Search the web by myself when stuck**: on by default.
- **Check finished work**: what happens before Trigami says done.
  - **Off**: no check.
  - **Standard**: Trigami lists what you asked for and checks each item against test results or output from the run. Anything without proof is listed as not verified. When your project's own tests pass, the amount of checking fits the job: a small change ends without another model check, one sign of harder work gets a short question, and longer or harder work gets a full review.
  - **Fresh eyes**: Standard, and the model also looks at its finished work again from the start. It may only object with a test that fails. It uses your own model; nothing is sent to the fallback. This is the setting unless you choose another one.

When your model's reply cannot be used (cut off, running on, or not readable), Trigami no longer just ends the job. After one retry it tries another tool format, then a web search (unless web search is off or Private mode is on), then one short question to your fallback model whose answer goes back to your own model, and last it asks you. Your own model still does the work; the fallback model never takes over. The run ends only when none of these helped, and its closing message says what was tried.
- **Second look by the fallback model before I say done**: off by default. It sends a short summary of the task and result to the fallback model.
- **Second look by another model**: off by default. It sends your request, the requirement list and the changed files to the fallback model for one more look.

Both second looks count against the daily limit, never happen in Private mode, and are grayed out until a fallback is set up. The larger one always shows its own card, even under **Do it automatically**, because it sends file contents.

## What it keeps safe

- Keys never go into a model's shell or a tool's input. A command that touches the computer's credential store always asks you first.
- A saved key is sent only to its own provider (`api.anthropic.com` or `api.openai.com`).
- Every hand-off is written to the audit log with the two model names, the trigger, the outcome and the day's counts. The conversation, errors, keys and tokens are never in it.
- **Keep full logs** (Settings > Advanced > Installing tools and logs) is off by default. When on, it keeps the full text of what was asked, on this computer only.

## If it does not work

- **The hand-off failed.** The chat shows a warning with the reason the call gave. For Claude it may offer a **Set up Claude** button; press it, or **Set up again** on the card.
- **Nothing is ever handed over.** Check that **Hand-offs per day** is not 0 and that a triggering switch is on.
- **The card never appears.** Check that the fallback is on and the trigger you expect is switched on. In Private mode every hand-off shows a card.
- More fixes: [Troubleshooting](troubleshooting.md).
