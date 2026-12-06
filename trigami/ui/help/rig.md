# Find a model, My rig and the Rig Score

Open **Models** in the sidebar. It has four tabs: **Models** (your list), **My rig**, **Find a model** and **Rig Score**. In the terminal view the same things are `/rig` and `/setup`.

Nothing here downloads a model, starts an engine or wakes a model on its own.

## My rig

A rig is the whole stack that does a task: the **model** (the head), the **engine** that runs it (the heart) and **Trigami** itself (the body and hands). The picture shows what you are using right now. Pick a part to change it:

- **Head** opens the model list, with how well each model fits this computer.
- **Heart** opens the engine list, with a plain reason for each.
- **Body and hands** opens the safety settings.

Every part is also a labeled button next to the picture, so it works with the keyboard and a screen reader.

## Find a model for this PC

1. **This computer.** Trigami reads your hardware: graphics cards and their memory, RAM, free disk space (and whether each drive is an SSD), the processor, the operating system and whether WSL2 is installed. It asks only the operating system and `nvidia-smi`; it needs no administrator rights and the result stays on this computer. **Scan again** looks again.
2. **An engine.** The engine is the program that runs the model. Trigami suggests one for your hardware and says why. Ollama and LM Studio are the easiest starts.
3. **A model.** Each model and size is checked against your hardware, and the slider for the context length (how much the model can read at once) updates the answer. The answers are:
   - **Fits fully in GPU**: fastest.
   - **GPU + RAM offload**: part of the model lives in system RAM. Good.
   - **Runs on the CPU (in RAM)**: no graphics card; slower.
   - **Streams from SSD (slow)**: a mixture model too big for memory is read from a fast drive as it works.
   - **Won't fit** and **Not supported here**.

   Speeds marked *estimate* come from memory bandwidth and are rough. A speed marked *measured* was timed on a similar computer. File sizes marked *estimate* are rounded; check the real size before you download.
4. **Get it yourself, then register it.** **What to download** shows the name, the source, the size and the license, and gives step-by-step instructions you can copy. Download it yourself, start the engine, then choose **Register this model**. Trigami shows the exact entry and asks you to confirm before it writes anything to your models list.

If Ollama or LM Studio is already installed, the models they already downloaded are listed first, with no download needed. Trigami reads their folders only; it never starts them.

Automatic downloads with checksum checks are planned for a later version.

## Rig Score

An optional benchmark of your rig, labeled **Trigami's own benchmark** and **Score v2 (public suite)**. It gives three numbers:

- **Rig Score**: correct coding work per time. 1000 means "as good as the reference rig"; there is no upper limit, and a rig that is right more often and faster scores higher.
- **Brain** (0 to 100): how much of the work you got right, harder tasks counting more, with generous time limits so speed barely matters. A long text your model's context window cannot hold counts as a miss.
- **Speed (your model)**: 100 means the same as the reference rig, with no upper limit. It uses writing speed, reading speed and the wait for the first word at an 8k prompt. Cold start is left out because Trigami never stops or starts your engine; the result says so.

Below them you see **Reliability** (valid tool calls, clean finishes, the same result each run; shown, not part of the Rig Score), the spread between runs, and **You vs your class**: bundled reference entries for your memory size (video memory plus RAM), each labeled **measured** or **estimate**. Hosted models are a separate Cloud class. Nothing is a leaderboard and nothing is uploaded.

**Be aware: the reference rig has not been measured.** It is one RTX 4090 24 GB with 64 GB RAM running Qwen3.6-27B Q4_K_M, llama.cpp, thinking off, 32k context. Its numbers are estimates, so every result is labeled "provisional reference, estimated" with a calibration version. Compare your own runs with each other; treat the comparison with the reference as rough until a measured reference replaces the estimate.

It only runs when you press **Score this rig** (three runs, the median is shown; a result is marked **unstable** if the runs differ by more than 10 percent) or **Quick run** (one pass, shown as a quick run) and confirm. The confirm shows how long it should take for both, and it wakes your model. In the terminal view type `/rig score`, then `/rig score start` or `/rig score start quick`.

It runs 21 public coding tasks in four tiers (simple edits, multi-step edits and bug fixes with tests, multi-file fixes and refactors, harder debugging and feature work) and four long-context questions (about 8k, 32k, 64k and 128k tokens of code), in a throwaway folder that is deleted afterward, through the same safety rules as a normal task, so it cannot touch your projects. Each task's tests run with Python inside that folder. Results are saved on this computer with the full rig details (model, quant, engine, context length, reasoning level, graphics cards, RAM, Trigami version), so you can compare two runs. Runs with different conditions are flagged. Old **Score v1** results stay readable under "Earlier scores" but are never compared with v2.

The hidden, signed suite that changes over time, the measured reference rig and the leaderboard are later versions. Online services cannot be scored yet.
