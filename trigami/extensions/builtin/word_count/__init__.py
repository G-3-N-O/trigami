"""Example extension: one tool, no file or network access. Copy this folder to start your own.

An extension is a `trigami-extension.toml` manifest plus a `register(api)` function. Everything the
extension does must be declared in the manifest; the user sees the requested permissions before
turning it on."""


def register(api):
    def count(args):
        text = args["text"]
        return f"lines: {len(text.splitlines())}, words: {len(text.split())}, characters: {len(text)}"

    api.tool("count", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}, count)
