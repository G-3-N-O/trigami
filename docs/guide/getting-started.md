# Getting started

Ten minutes from install to a first task. You need a Windows PC, an internet connection for the downloads, and about 10 GB of free disk for a small model (more for a big one).

Trigami is the assistant. It does not contain a model. A **model** is the AI itself. An **engine** is the program that runs a model on your computer. You pick one engine and one model, tell Trigami where they are, and give it a task. Everything it does stays inside a project folder you choose, and it asks before it does anything risky.

## 1. Install

1. Download `Trigami-Setup-<version>.exe` from the project site. Next to the download is a SHA-256 value. In PowerShell, run `Get-FileHash .\Trigami-Setup-<version>.exe` and check the two match.
2. Run the installer. It installs for your user only and does not ask for administrator approval. If Windows says "Windows protected your PC", choose **More info**, then **Run anyway** (only when the checksum matched).
3. Open **Trigami** from the Start menu. The very first start can take about 10 seconds while Windows checks the program.

A portable `trigami.exe` is also offered. It runs from any folder and still keeps its settings in `%USERPROFILE%\.trigami`.

## 2. Look around

The sidebar shows **Chat** and **Projects**. A button below them opens **Machines**, **Models**, **Activity** and **Wisdom**. The gear at the bottom is Settings, the question mark is Help, and the colored dot shows whether your model answers. **Ctrl+K** searches every screen, setting and help page.

Settings has seven tabs: **General**, **Safety**, **Phone and alerts**, **Connections**, **Wisdom and memory**, **Advanced** and **About**. **About** shows the version and build number. Most people change nothing in Settings.

The welcome checklist has three steps: connect a model, choose a project folder, keep the safe setting.

## 3. Connect a model

Press **Find a model for this PC**. Trigami reads your hardware and shows which engine suits it and which models fit. Nothing is started or sent anywhere.

Pick your path:

| If you... | Use | Why |
| --- | --- | --- |
| want the least work | **Ollama** or **LM Studio** | One installer; models are one command or one click away |
| have a strong NVIDIA card and lots of RAM | the setup Find a model recommends (it may be **Basalt**) | Only offered when your PC can run it |
| want the most control, or have an AMD or Intel card | **llama.cpp server** | Runs on almost anything |
| have no strong PC | a **cloud key**, or a model **shared from another computer you own** | A cloud key costs money per use; sharing uses a PC you already have |

Take Find a model's top pick unless you have a reason not to. See [Recommended models](recommended-models.md) for what fits which graphics card.

### With Ollama

1. Install Ollama from ollama.com. It then runs in the background.
2. In Trigami, **Models**, **Find a model**, pick one, press **What to download**. It shows a command such as `ollama pull qwen3:8b`.
3. Paste that command into Windows Terminal and wait for it to finish (a few GB).
4. Back in Trigami press **Register this model**, then **Check that it answers**. The first answer can take a minute while Ollama loads the model.

### With LM Studio

1. Install LM Studio from lmstudio.ai and download a model that Trigami's list said fits.
2. In LM Studio's **Developer** tab load the model and turn on **Start server**. It shows an address, normally `http://127.0.0.1:1234`.
3. In Trigami, **Models**, **Add a model**: kind of server `openai`, address `http://127.0.0.1:1234/v1`, the model name LM Studio shows. Save, then **Check that it answers**.

### With the llama.cpp server

1. Download a Windows build of llama.cpp (the CUDA build for NVIDIA, Vulkan for AMD or Intel) and a model file in GGUF format.
2. Start the server in a terminal and leave it open: `llama-server -m C:\models\your-model.gguf --port 8080`.
3. In Trigami, **Models**, **Add a model**: kind `openai`, address `http://127.0.0.1:8080/v1`. Save and check.

### With a cloud key

Add a model of the right kind and give it the name of the environment variable that holds your key. Trigami never stores the key in a file. Cloud use costs money; set a monthly cap under Models.

## 4. Choose a project folder

Trigami works only inside one folder. For your first try pick a new empty folder, not a folder with work you cannot lose.

## 5. Run a first task

Press **Fill in a first task**, then **Send**. Watch the **Live work** panel on the right. When Trigami wants to do something risky, an approval card appears. Read it, then press Y to allow or N to deny.

## What to do next

- Read [Safety settings and Braveheart](safety-and-braveheart.md).
- Try a longer goal as a [job](jobs-and-milestones.md).
- Watch a long run: [The progress line, project tokens and live files](progress-and-usage.md).
- Learn why a run stops and how its limit grows: [Step limits](step-limits.md).
- If the model does not answer, see [Troubleshooting](troubleshooting.md).
