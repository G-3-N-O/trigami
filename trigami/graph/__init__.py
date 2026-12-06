"""Microsoft Graph (build 72, feature D): OneDrive, SharePoint and Excel as native tools. OFF until the person signs in.

Modules: `config` (validated settings and the OS secret store), `client` (the only code that talks to the network: host allowlist,
timeouts, retries, size caps), `auth` (device code sign-in and token refresh), `service` (one object per config home that the settings
page and every session share), `tools` (the model's tools and the write-folder confinement). Nothing here ever writes a token to a
file, a log or an error message; the refresh token lives only in the OS secret store."""


class GraphError(Exception):
    """A Graph or sign-in problem. The message is fixed text that is safe to show and to log: never a URL query, a token or a body."""

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code
