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
def find_table(pattern: str, namespace: str = "") -> str:
    """Find tables by name substring (case-insensitive). Returns name, namespace, repo, column count. Optional namespace filters to a single module. Use this first when unsure of exact table name."""
    return idx.find_table(pattern, namespace)


@mcp.tool()
def describe_table(table: str, namespace: str = "") -> str:
    """Full schema of a table: columns (type, NN=not-null, =default, gen=auto-generated id, {allowed values}, PK, FK targets), indexes, unique keys. Pass namespace only if the name exists in multiple dictionaries."""
    return idx.describe_table(table, namespace)


@mcp.tool()
def find_column(pattern: str, table_pattern: str = "", pk_only: bool = False) -> str:
    """Find which tables contain a column matching the pattern. Optional table_pattern narrows to matching tables. Set pk_only=true to return only tables where the column is a primary key — useful for identifying FK candidates."""
    return idx.find_column(pattern, table_pattern, pk_only)


@mcp.tool()
def table_relations(table: str, direction: str = "both", limit: int = 30) -> str:
    """FK relationships of a table. direction: out (tables it references), in (tables referencing it), both. limit overrides the default cap of 30 rows."""
    return idx.table_relations(table, direction, limit)


@mcp.tool()
def dd_stats() -> str:
    """Index stats: file/table/column counts per repo, last scan time, parse errors."""
    return idx.stats()


@mcp.tool()
def rescan() -> str:
    """Force a full rescan of all data-dictionary files (picks up new files immediately)."""
    idx.full_scan()
    return idx.stats()


@mcp.tool()
def column_conventions(column_name: str) -> str:
    """Show every type/size/nullable variant a column name uses across the codebase, grouped by frequency. Use before adding a column to a new table to verify the canonical definition and find which tables carry it as a PK (FK reference candidates)."""
    return idx.column_conventions(column_name)


@mcp.tool()
def design_table(columns: str) -> str:
    """Suggest FK relationships and type conventions for a new table design. Pass a comma-separated list of column names (or a JSON array). For each column the tool reports: PK tables it could reference (FK candidates), type convention used across existing tables, and a warning when no convention exists."""
    return idx.design_table(columns)


@mcp.tool()
def find_similar_tables(columns: str) -> str:
    """Score existing tables by how many of the proposed columns they share. Helps detect duplicate or near-duplicate tables before designing a new one. Pass a comma-separated list of column names."""
    return idx.find_similar_tables(columns)


@mcp.tool()
def namespace_overview(namespace: str) -> str:
    """List all tables in a namespace with column count, FK-out (tables it references), and FK-in (tables that reference it). Gives a bird's-eye view of a module's schema. Use dd_stats() first if you are unsure of the exact namespace name."""
    return idx.namespace_overview(namespace)


@mcp.tool()
def orphan_fk_hints(table: str) -> str:
    """Find columns in an existing table that look like foreign keys (name ends with Id, Code, No, Key, Num, Ref) but have no FK constraint defined. For each hit, reports matching PK columns in other tables as suggested FK targets."""
    return idx.orphan_fk_hints(table)


if __name__ == "__main__":
    mcp.run()
