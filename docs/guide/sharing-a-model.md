# Sharing a model across your PCs

If one of your computers is strong and runs a model, your other computers can use that model instead of running their own. Both computers are yours. Nothing goes through the internet.

**The sharing computer only answers model questions. It never runs the AI's tools.** The file and command tools still run on the computer where you are working, under that computer's own safety settings.

Names used below: the **strong PC** has the graphics card and the model; the **agent PC** is where you run Trigami.

## On the strong PC

1. Start your model engine as you normally do.
2. In Trigami open **Models** and find **Share with my other computers**. Choose **Model to share** (only a model running on this computer can be shared), **Listen on** (your home-network address or your Tailscale address, never every network), the **Port**, and the **Name other computers see**, then press **Start sharing**. From a terminal: `trigami share --model <MODEL-NAME> --bind <ADDRESS>`.
3. A 6-digit **Connection code** appears. It works once, for 5 minutes, with 5 tries. After 5 wrong tries pairing closes; press **Show a connection code** when you are ready (the button reads **Show a new code** while a code is showing).
4. Windows may block the other computers. Trigami never changes your firewall. Press **Copy the line** and run it in an administrator PowerShell if you want to allow them. Press **Stop sharing** to end sharing. It opens only the private network profile, only the address and only the port you chose.

The **Connected computers** list shows every computer that can use your model. **Unpair** removes one at once.

### Give it a fixed address

Sharing listens on one specific address. In your router, give the strong PC a **DHCP reservation** (a fixed address). If the address changes, sharing fails to start.

### Start it at sign-in

The share only runs while the program runs. Run it once by hand so the model and address are saved, then create a scheduled task that runs as the same user who paired the computers (the access tokens live in that user's secret store):

```
schtasks /create /tn "Trigami share" /sc onlogon /rl limited /tr "\"%LOCALAPPDATA%\Programs\Trigami\trigami.exe\" share"
```

### Wake the model only when asked

Under **Wake the model when asked (optional)** you can enter a **Start command** and a **Stop command**, each a program followed by its arguments written as a list, for example `["C:\tools\server.exe", "-m", "model.gguf"]`. They run without a shell. The model starts when the first question arrives and stops after the idle time you choose with the **Idle shutdown** slider ("Shut down the model after N idle minutes", 1 to 120, or "Never shut the model down"; the default is 10). The slider takes effect at once. Only a model that Trigami itself started is ever stopped. Saving these commands asks you to type the word `run` and press **Save and start**, and they can never be changed from a window opened over the network.

## On the agent PC

1. Open **Models**, find **Use a model on another computer**.
2. Press **Look for computers** (needs the optional `zeroconf` add-on) and **Pick** one, or type the strong PC's **Address** and **Port**.
3. Enter the **Connection code** and press **Connect and test**.

The model shows up in your list marked "other computer", with a test result such as "about 42 tokens per second". From a terminal: `trigami pair <ADDRESS>`.

## Switching models, and update both computers

- Picking another shared model in the picker switches to it at once. A model that is in the middle of a job is never unloaded: you get a plain message saying which model is busy, and you can try again when it finishes.
- A shared computer can offer several model names from one loaded engine, and a model can have a plain display name in the picker. The model's own name stays the key.
- The tool format is set by itself when you pair, so you no longer choose it.
- Update **both** computers to the newest Trigami (Settings > About shows your version). An older computer on either side still works, without these new features.

## What protects you

- The two computers recognize each other by a saved fingerprint of the host's certificate. If the identity ever changes, the agent PC refuses to talk to it and tells you to pair again.
- The connection code cannot be guessed by listening to the network: it is never sent, and each try needs the host's live answer.
- The access token is kept in your system's secret store, never in your model list or a log.
- Everything stays on your own network or Tailscale. The listener answers only chat questions, lists the one shared model and pairs new computers; every other request gets a 404.

## If something goes wrong

- **"is off or not reachable"**: the other computer is off, asleep, on another network, or sharing is not started.
- **"was unpaired"**: the other computer removed this one. Pair again.
- **"identity changed"**: the sharing identity was reset. Make sure it is really your computer, then pair again.
- **"busy"**: it is answering other questions. Try again in a moment.
- **The first answer is very slow**: if the model is woken on demand it can take a few minutes to load. Later answers are quick.
