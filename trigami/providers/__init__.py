from .anthropic import AnthropicProvider
from .base import AssistantTurn, Provider, ProviderError, ToolCall
from .ollama import OllamaProvider
from .openai_compat import OpenAICompatProvider


def make_provider(entry, *, trust_env: bool = True):
    if getattr(entry, "pair", ""):
        from ..share.client import PairedProvider  # lazy: only paired models need it
        return PairedProvider(entry)
    if entry.protocol == "claude-cli":
        from .cli import ClaudeCliProvider
        return ClaudeCliProvider(entry, trust_env=trust_env)
    if entry.protocol == "codex-cli":
        from .cli import CodexCliProvider
        return CodexCliProvider(entry, trust_env=trust_env)
    if entry.protocol == "chatgpt":
        from .chatgpt import ChatGptProvider
        return ChatGptProvider(entry, trust_env=trust_env)
    if entry.protocol == "anthropic":
        provider = AnthropicProvider(entry, trust_env=trust_env)
        from .. import apispend
        if apispend.is_metered(entry):  # a Claude API key model: counted against the monthly cap
            from .metered import MeteredProvider
            return MeteredProvider(provider, entry.model)
        return provider
    if entry.protocol == "ollama":
        return OllamaProvider(entry, trust_env=trust_env)
    from .waking import wrap  # wake on demand: only models with wake_start are wrapped
    return wrap(OpenAICompatProvider(entry, trust_env=trust_env), entry)


__all__ = [
    "AnthropicProvider", "AssistantTurn", "OllamaProvider", "OpenAICompatProvider", "Provider",
    "ProviderError", "ToolCall", "make_provider",
]
