"""dd-inspector MCP server (stdio).

Run: python3 server.py
Workspace root resolution: $DD_WORKSPACE env var, else parent of this folder.
Hot-reload: edits to dd_index.py are picked up automatically without restarting
            the server process (and without breaking the MCP stdio connection).
"""
import importlib
import os
import threading
import time

from fastmcp import FastMCP

import dd_index as _dd_mod

WORKSPACE = os.environ.get(
    "DD_WORKSPACE",
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

mcp = FastMCP("dd-inspector")

# Proxy so tools always delegate to the latest idx instance after a hot-reload
class _IdxProxy:
    def __init__(self):
        self._rebuild()

    def _rebuild(self):
        self._idx = _dd_mod.DDIndex(
            WORKSPACE,
            rescan_minutes=int(os.environ.get("DD_RESCAN_MIN", "15")),
        )

    def __getattr__(self, name):
        return getattr(self._idx, name)


idx = _IdxProxy()


def _watch_dd_index():
    """Background thread: reload dd_index.py when its mtime changes."""
    path = os.path.abspath(_dd_mod.__file__)
    # .pyc path → use the .py source
    if path.endswith(".pyc"):
        path = path[:-1]
    last_mtime = os.path.getmtime(path)
    while True:
        time.sleep(1)
        try:
            mtime = os.path.getmtime(path)
            if mtime != last_mtime:
                last_mtime = mtime
                importlib.reload(_dd_mod)
                idx._rebuild()
        except Exception:
            pass  # keep watching even if reload fails


threading.Thread(target=_watch_dd_index, daemon=True).start()


@mcp.tool()
def find_table(pattern: str) -> str:
    """Find tables by name substring (case-insensitive). Returns name, namespace, repo, column count. Use this first when unsure of exact table name."""
    return idx.find_table(pattern)


@mcp.tool()
def describe_table(table: str, namespace: str = "") -> str:
    """Full schema of a table: columns (type, NN=not-null, =default, gen=auto-generated id, {allowed values}, PK, FK targets), indexes, unique keys. Pass namespace only if the name exists in multiple dictionaries."""
    return idx.describe_table(table, namespace)


@mcp.tool()
def find_column(pattern: str, table_pattern: str = "") -> str:
    """Find which tables contain a column matching the pattern. Optional table_pattern narrows to matching tables."""
    return idx.find_column(pattern, table_pattern)


@mcp.tool()
def table_relations(table: str, direction: str = "both") -> str:
    """FK relationships of a table. direction: out (tables it references), in (tables referencing it), both."""
    return idx.table_relations(table, direction)


@mcp.tool()
def dd_stats() -> str:
    """Index stats: file/table/column counts per repo, last scan time, parse errors."""
    return idx.stats()


@mcp.tool()
def rescan() -> str:
    """Force a full rescan of all data-dictionary files (picks up new files immediately)."""
    idx.full_scan()
    return idx.stats()


if __name__ == "__main__":
    mcp.run()
