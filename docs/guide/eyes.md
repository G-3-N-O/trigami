# Eyes: a helper that watches your screen and coaches you

Eyes looks at your screen while it is on and writes short tips in a side panel, such as "That error on line 42 is a missing import." You do not have to take screenshots and send them. With a model that runs on your own computer, the picture of your screen never leaves it.

**It is off until you turn it on, and it only gives tips.** It never clicks, types or runs anything. It goes off when you close Trigami.

## Turn it on

1. Click the **Eyes** button in the top bar.
2. Choose what it should do: **Coach me** (it watches you work) or **Watch the AI** (it watches an app or test that Trigami is running).
3. Choose what it sees: the **whole screen** or **one window**.
4. Pick a model that can see images. If yours is not marked as one, tick "This model can see images" (only if it really is a vision model). Eyes tells you plainly when the model you picked cannot see.
5. Click **Start Eyes**. A red "Eyes on" light shows in the top bar for as long as it is watching.

Press the **Pause/Break** key at any time to pause or resume, even while you are in another program. **Stop Eyes** turns it off.

## How often it looks

It does not record video. It checks the screen at most twice a second, ignores small changes, waits until the screen stops moving, and sends at most about four pictures a minute, with at least 20 seconds between them. Most of the time it says nothing.

## What it never looks at

- Password managers, the Windows sign-in and security windows, and any window with sign-in, password or bank words in its title.
- Windows on **your own private list**: open "Windows Eyes never looks at" in the panel and add program names or words.
- Password boxes in ordinary Windows programs (painted black). Password boxes inside a web browser cannot be found this way, so add those sites' words to your private list.
- Trigami's own window.

## What it keeps

Nothing. Pictures stay in memory while the model reads them. Tips stay in the panel until you close Trigami. The activity log records only that Eyes went on or off. **Keep a recording** is an extra choice that is off every time you start; when on, pictures are saved on this computer until you press **Delete recordings**.

## Cloud models

If the model you pick is not on your computer or your own network, your screen would be sent over the internet and may cost money. Eyes will not do that until you tick "Allow sending my screen to this cloud model" and confirm. That permission lasts until you close Trigami, stops after 60 pictures, and is never turned on by Braveheart or a settings file. If your local model is down, Eyes does not quietly switch to a cloud one.

## The camera

The same panel can look through a webcam or a phone camera instead of your screen. It is off until you press **Turn camera on**, shows a red bar while it is on, and saves nothing unless you press **Save this picture**. The steps and the privacy rules are in [Pictures, vision models and the camera](pictures-and-models.md).

## Limits for now

Screen watching works on Windows only. The "Eyes on" light lives in the Trigami window, so use the Pause key when another program covers the screen.
