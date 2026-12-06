# Recommended models

Trigami's **Find a model for this PC** picks from a built-in catalog and shows exactly what to download. This page explains the catalog in plain words. The numbers are the memory on your graphics card (VRAM); a model that fits entirely in VRAM is fast, and one that spills into system memory is slower.

The catalog is updated with each Trigami release, so the app's list is the one to trust. Newer models appear over time.

Every pick below runs on **Ollama** or **LM Studio**, the two easiest engines. The app's **Recommended models** panel on the Models screen shows the same list, with the row that fits your PC marked and the exact `ollama pull` command or LM Studio search for each.

| Your computer | Good choices | Notes |
| --- | --- | --- |
| No graphics card, or a thin laptop | Qwen3 4B | Works, slowly. Fine for small tasks. A cloud key or a shared model may feel better. |
| 8 GB graphics card | Qwen3 4B or Qwen3 8B | Both fit. In our small test Qwen3 8B on Ollama ran cleanly but did not finish the tasks (see the table below), so give these models small jobs, and pick a 12 GB or larger option if your card allows. |
| 12 to 16 GB card | Qwen3 14B or gpt-oss 20B | 14B is a good balance of quality and speed. gpt-oss 20B is a mixture-of-experts model, so it is quicker than its size suggests. |
| 24 GB card or more | Qwen3 Coder 30B, Qwen3 30B-A3B or Qwen3 32B | The Coder model is tuned for code and tool calls. |
| Lots of system RAM, with or without a big card | Qwen3 30B-A3B, Qwen3 Coder 30B, gpt-oss 120B | Mixture-of-experts models run well with some of the model in system RAM. gpt-oss 120B is offered by Find a model only when the scan says your PC can run it. |

### Advanced: the Basalt engine

| Your computer | Choice | Notes |
| --- | --- | --- |
| An RTX 50-series card with plenty of system RAM | Qwen3.8 Flash-Next, 4-bit (Basalt) or 3-bit (Basalt) | Very large downloads (about 132 GB and 88 GB) for strong PCs only, and the Basalt engine has no public download yet. The Models screen's Basalt section checks whether your PC can run it. Most people should use the picks above. |

## How to read this

- **Mixture of experts** (names with "A3B", "A" followed by a number, or "active parameters") means only a small part of the model works on each word, so it answers faster than a plain model of the same size.
- **Context window** is how much the model can keep in mind at once. Bigger is better for long projects, but uses more memory. Trigami shortens older steps automatically.
- **Tool mode:** most local models do best in `text` mode, where the model writes its tool request as a small block that Trigami reads. Trigami picks this for you and retries if the model writes a bad block.
- **Quantization** (names such as Q4 or 4-bit) shrinks a model to save memory with a small loss of quality. The app chooses a size that fits.

## Try before you trust

After you register a model, press **Check that it answers**, then run a small task in a throwaway folder. The **Rig Score** (under Models) measures your model, engine and hardware together so you can compare choices.

## What we saw in real runs (llama.cpp, one 16 GB card, November 2026)

These come from running the same two small tasks (a command-line calculator and a bug fix) through Trigami. One run per cell, so read them as hints, not rankings.

| Model | Result | Notes |
| --- | --- | --- |
| Qwen3.5 9B (Q4_K_M, about 6.5 GB) | fast (about 60 tokens per second); the bug fix passed every time, the calculator passed once in two tries | a good first model for an 8 GB card |
| Gemma 4 12B (Q4_K_M, about 8.5 GB) | the calculator's code passed its tests but took 20 minutes at 40 tokens per second | fits a 16 GB card with room to spare |
| Devstral Small 2 24B (Q4_K_M, 14.3 GB) | bug fix passed; the calculator ran out of context | on a 16 GB card only about 12K of context fits in video memory. At 24K it spilled into system memory and fell from 27 to 5.6 tokens per second. Find a model for this PC now suggests the context that fits |
| Llama 3.1 8B | not recommended | wrote tests that error, said it was done, and edited the test file |
| Qwen3 8B on Ollama | ran cleanly but did not solve the tasks | it kept to shell commands and never wrote the files |

A model that does not fit in video memory is the most common reason for a slow or stuck run. If a reply never arrives, lower the context first (see Troubleshooting).
