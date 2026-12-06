"""A catalog-shaped entry whose secret is an environment variable (the real Postgres entry was dropped in build 41:
its server pins a dependency PyPI no longer has). Used to keep the secret-env path under test."""

import copy

_ENTRY = {
    "id": "dbtest",
    "title": "Database test entry",
    "description": "Lets the AI look at and analyze a Postgres database, in read-only mode.",
    "category": "Data",
    "transport": "stdio",
    "command": "uvx",
    "args": [
        "postgres-mcp@0.3.0",
        "--access-mode=restricted"
    ],
    "url": "",
    "inputs": [
        {
            "key": "connection",
            "kind": "secret-env",
            "label": "database connection string",
            "hint": "Looks like postgresql://user:password@host:5432/dbname. It holds a password, so it is kept in the secret store and passed to the server as a setting.",
            "name": "DATABASE_URI",
            "prefix": "",
            "required": True
        }
    ],
    "needs": [
        "uv"
    ],
    "safety": "It connects to the database you name with the account in the connection string and can read everything that account can see. It starts in read-only mode, but a read-only mode is only as strong as the program enforcing it: use a database account that has read-only rights, not an administrator account.",
    "package": "postgres-mcp",
    "version": "0.3.0",
    "source": "https://github.com/crystaldba/postgres-mcp",
    "checked": "2026-11-03",
    "note": "The official @modelcontextprotocol/server-postgres package is archived and deprecated and takes the password as an argument; this maintained server reads it from the DATABASE_URI setting instead. Needs Python 3.12 or newer, which uvx fetches by itself.",
    "keywords": [
        "postgres",
        "postgresql",
        "sql",
        "database",
        "query",
        "data",
        "postgres"
    ]
}


def secret_env_entry() -> dict:
    return copy.deepcopy(_ENTRY)
