"""Extension template (Trigami extension API 2).

Trigami runs this file in its own process for every call: it imports the file, calls register(api) so you
can say what you offer, then runs the one thing it was asked to run. So: keep register() quick and put
no work, network calls or file writes at import time. Use only the standard library unless you ship
the packages inside this folder.

The `api` object has:  api.tool(...)  api.hook(...)  api.panel(...)  api.deny(reason)  api.confirm(reason)
                       api.log(text)  api.data_dir (your own writable folder)  api.name  api.version
It has no license, settings, policy or secret objects: they do not exist in your process.

Try it without Trigami:   python <trigami_sdk.py> main.py --describe
"""


def register(api):
    # A tool. `parameters` is a small JSON schema: type "object", properties of type string or integer.
    def shout(args):
        return args["text"].upper()

    api.tool("shout", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}, shout)

    # A hook. before_tool_call may return api.deny("why") or api.confirm("why"); anything else is ignored.
    # Trigami can only add stops. Your hook can never turn a "no" or an "ask" into a "yes".
    def before_tool_call(payload):
        if payload["name"] == "shell" and "rm -rf" in str(payload["args"]):
            return api.deny("rm -rf is not allowed in this project")
        return None

    api.hook("before_tool_call", before_tool_call)

    # A panel: plain data that Trigami draws. Block types: text, list, kv (label/value rows).
    def about():
        return {"blocks": [{"type": "text", "text": "This panel comes from my-extension."},
                           {"type": "kv", "rows": [["version", api.version]]}]}

    api.panel("about", about)
