"""Ready-made registry entries for the hosted fallback models, shown in Settings -> Models.

Nothing here holds a key. API-key presets name an environment variable (the key itself is the variable's value,
or a key pasted in Settings and kept only in the OS secret store, providers/keystore.py); the two program presets
(`claude -p`, `codex exec`) use the user's own sign-in and are written only after the notice was accepted.
"Continue with ChatGPT" (kind "signin") signs in with the user's ChatGPT account through OpenAI's open-source
flow (providers/chatgpt_auth.py); its tokens live in the OS secret store, never in the registry.
"""

from __future__ import annotations

PRESETS = [
    {"id": "claude-api", "label": "Claude (API key)", "kind": "api", "env": "ANTHROPIC_API_KEY",
     "entry_name": "claude-api",
     "entry": {"protocol": "anthropic", "base_url": "https://api.anthropic.com", "model": "claude-sonnet-5-5",
               "api_key_env": "ANTHROPIC_API_KEY", "tool_mode": "text", "hosted": True, "probe": False,
               "context_window": 200000, "max_tokens": 4096, "timeout": 300},
     "note": "Sonnet 5.5; change it under Edit if you want Opus.",
     "steps": ["Create an API key in the Anthropic console (console.anthropic.com), under API keys.",
               "Paste it into the key box and press the button. Trigami keeps it in this computer's secure store, "
               "never in a file. (Or set the environment variable ANTHROPIC_API_KEY and restart Trigami.)"]},
    {"id": "claude-cli", "label": "Claude (my sign-in)", "kind": "cli",
     "entry_name": "claude-code",
     "entry": {"protocol": "claude-cli", "model": "default", "tool_mode": "text", "context_window": 200000,
               "max_tokens": 4096, "timeout": 300}},
    {"id": "openai-api", "label": "OpenAI (API key)", "kind": "api", "env": "OPENAI_API_KEY",
     "entry_name": "openai-api",
     "entry": {"protocol": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-5",
               "api_key_env": "OPENAI_API_KEY", "tool_mode": "text", "hosted": True, "probe": False,
               "context_window": 128000, "max_tokens": 4096, "timeout": 300},
     "note": "Change the model id under Edit if you want another OpenAI model.",
     "steps": ["Create an API key at platform.openai.com, under API keys.",
               "Paste it into the key box and press the button. Trigami keeps it in this computer's secure store, "
               "never in a file. (Or set the environment variable OPENAI_API_KEY and restart Trigami.)"]},
    {"id": "codex-cli", "label": "Codex CLI (opt-in)", "kind": "cli", "entry_name": "codex",
     "entry": {"protocol": "codex-cli", "model": "default", "tool_mode": "text", "context_window": 128000,
               "max_tokens": 4096, "timeout": 300}},
    {"id": "chatgpt-signin", "label": "ChatGPT (my sign-in)", "kind": "signin",
     "entry_name": "chatgpt-plan",
     "entry": {"protocol": "chatgpt", "model": "default", "tool_mode": "text", "context_window": 128000,
               "max_tokens": 4096, "timeout": 300},
     "notice": "This signs in with your own ChatGPT account (Plus or Pro) in your web browser, so fallback requests "
               "run on your ChatGPT plan and no API key is needed. Eligible requests share your plan's usage limit "
               "with your other ChatGPT apps. Trigami keeps the sign-in only in this computer's secure store "
               "(never in a file), never sees your password, and you can disconnect it here or in ChatGPT "
               "settings at any time."},
]

CLOUD_NOTICE = "This sends your task to a cloud service."


def _openai_compatible(pid, label, env, base_url, model, window, site, key_page, note):
    """An OpenAI-compatible paid API: off until a key is pasted (post_setup refuses without one), capped by the same
    daily limit as the other paid presets, and the key goes only to this provider's own host (keystore.ALLOWED_HOSTS)."""
    return {"id": pid, "label": label, "kind": "api", "env": env, "entry_name": pid,
            "entry": {"protocol": "openai", "base_url": base_url, "model": model, "api_key_env": env,
                      "tool_mode": "text", "hosted": True, "probe": False, "context_window": window,
                      "max_tokens": 4096, "timeout": 300},
            "notice": CLOUD_NOTICE, "note": note,
            "steps": [f"1. Make an API key at {site}, {key_page}.",
                      "2. Paste it into the key box and press the button. Trigami keeps it in this computer's secure "
                      f"store, never in a file. (Or set the environment variable {env} and restart Trigami.)",
                      "3. " + CLOUD_NOTICE + " Trigami asks before it hands a task over and stops at the daily limit."]}


# OpenAI-compatible cloud services (build 69, Hermes gap item 6). Base URLs and model ids were read from each provider's
# own docs on 2026-11-15; the model id is only a starting point and is editable under Edit.
#   OpenRouter  https://openrouter.ai/docs/quickstart   (base https://openrouter.ai/api/v1; the docs example id is a
#               "~openai/...-latest" alias, so the preset uses OpenRouter's own "openrouter/auto" router)
#   Gemini      https://aistudio.google.com/docs/openai  (moved from ai.google.dev/gemini-api/docs/openai)
#   Mistral     https://docs.mistral.ai/api/  and  https://docs.mistral.ai/getting-started/models/models_overview/
#   DeepSeek    https://api-docs.deepseek.com/
#   Groq        https://console.groq.com/docs/openai  and  https://console.groq.com/docs/models
#   xAI         https://docs.x.ai/docs/overview  and  https://docs.x.ai/developers/models
#   Qwen        https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope
#               (international/Singapore; the docs prefer https://{WorkspaceId}.ap-southeast-1.maas.aliyuncs.com/
#               compatible-mode/v1 and say the older dashscope-intl.aliyuncs.com domain "remains available")
PRESETS += [
    _openai_compatible("openrouter-api", "OpenRouter (API key)", "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1",
                       "openrouter/auto", 128000, "openrouter.ai", "under Keys",
                       "OpenRouter routes to many models. Pick a model id from openrouter.ai/models under Edit if you "
                       "do not want its automatic choice."),
    _openai_compatible("gemini-api", "Google Gemini (API key)", "GEMINI_API_KEY",
                       "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-hydrogen", 128000,
                       "aistudio.google.com", "under Get API key",
                       "Uses Google's OpenAI-compatible address. Change the model id under Edit for another Gemini model."),
    _openai_compatible("mistral-api", "Mistral (API key)", "MISTRAL_API_KEY", "https://api.mistral.ai/v1",
                       "mistral-large-latest", 128000, "console.mistral.ai", "under API keys",
                       "mistral-large-latest always points at Mistral's current large model."),
    _openai_compatible("deepseek-api", "DeepSeek (API key)", "DEEPSEEK_API_KEY", "https://api.deepseek.com",
                       "deepseek-v4-pro", 128000, "platform.deepseek.com", "under API keys",
                       "Change the model id under Edit (for example deepseek-flash for the cheaper model)."),
    _openai_compatible("groq-api", "Groq (API key)", "GROQ_API_KEY", "https://api.groq.com/openai/v1",
                       "llama-3.3-70b-versatile", 128000, "console.groq.com", "under API Keys",
                       "Groq is fast and has a free tier with limits. Change the model id under Edit."),
    _openai_compatible("xai-api", "xAI Grok (API key)", "XAI_API_KEY", "https://api.x.ai/v1", "grok-4.7", 128000,
                       "console.x.ai", "under API Keys", "Change the model id under Edit for another Grok model."),
    _openai_compatible("qwen-api", "Qwen (API key)", "DASHSCOPE_API_KEY",
                       "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen4-max", 128000,
                       "Alibaba Cloud Model Studio (modelstudio.console.alibabacloud.com), International (Singapore)",
                       "under API Key",
                       "Qwen's cloud service. The key must be made in the Singapore region. Alibaba's docs list "
                       "qwen4-max as the current id (check their Supported models page and change it under Edit if "
                       "it moved). If Alibaba gave you a workspace address of the form "
                       "https://<workspace>.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1, put it under Edit."),
]

# Servers on this computer or your network (no key, no cost). Not fallback presets: Settings -> Models can offer them
# as "add a model" starting points. LM Studio's install is already found by "Find a model"; these give the running
# server's usual address. Sources: https://lmstudio.ai/docs/developer/openai-compat (port 1234) and
# https://docs.vllm.ai/en/latest/serving/openai_compatible_server.html (port 8000).
LOCAL_SERVERS = [
    {"id": "lmstudio-server", "label": "LM Studio (local server)", "entry_name": "lmstudio",
     "entry": {"protocol": "openai", "base_url": "http://127.0.0.1:1234/v1", "model": "lmstudio", "tool_mode": "native",
               "engine": "lmstudio"},
     "note": "Start the server in LM Studio (Developer tab), then set the model id it shows under Edit."},
    {"id": "vllm-server", "label": "vLLM (local server)", "entry_name": "vllm",
     "entry": {"protocol": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": "vllm", "tool_mode": "native",
               "engine": "vllm"},
     "note": "Start `vllm serve <model>`, then set the same model id under Edit."},
]


def preset(pid: str) -> dict | None:
    return next((p for p in PRESETS if p["id"] == pid), None)
