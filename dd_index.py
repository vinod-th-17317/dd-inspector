"""dd-inspector core: scans data-dictionary*.xml across repos, serves schema lookups.

Stdlib-only so it can be tested without MCP installed:
    python3 dd_index.py <workspace_root> find <pattern>
    python3 dd_index.py <workspace_root> describe <table>
    python3 dd_index.py <workspace_root> column <pattern>
    python3 dd_index.py <workspace_root> relations <table>
    python3 dd_index.py <workspace_root> stats
"""
from __future__ import annotations

import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

XMLDECL_RE = re.compile(r"<\?xml[^>]*\?>")
DOCTYPE_RE = re.compile(r"<!DOCTYPE[^\[>]*(\[[^\]]*\])?[^>]*>", re.DOTALL)
# &FOO_DATA_DICTIONARY; style entities are file-includes; the included files
# match our glob and are indexed on their own, so refs can be dropped safely
ENTITY_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#)[A-Za-z_][\w.-]*;")

EXCLUDE_DIRS = {".git", ".gradle", ".idea", ".vscode", "build", "builds",
                "node_modules", "classes", "jars", "zips", ".DS_Store"}
# dirs whose name is meaningless as a namespace fallback
GENERIC_DIRS = {"conf", "WEB-INF", "product_package", "webapp", "webapps"}

MAX_LIST = 25
MAX_COL_HITS = 40
MAX_RELATIONS = 30
# column name suffixes that commonly indicate a FK reference
FK_HINT_SUFFIXES = ("id", "code", "no", "key", "num", "ref")


@dataclass
class Column:
    name: str
    dtype: str = ""
    size: str = ""
    nullable: bool = True
    default: str | None = None
    generator: bool = False
    allowed: list = field(default_factory=list)
    description: str = ""

    def brief(self) -> str:
        t = self.dtype + (f"({self.size})" if self.size else "")
        parts = [t]
        if not self.nullable:
            parts.append("NN")
        if self.default is not None:
            parts.append(f"={self.default}")
        if self.generator:
            parts.append("gen")
        if self.allowed:
            shown = ",".join(self.allowed[:12])
            more = ",..." if len(self.allowed) > 12 else ""
            parts.append("{" + shown + more + "}")
        return " ".join(parts)


@dataclass
class FK:
    name: str
    ref_table: str
    cols: list  # [(local, ref)]

    def brief(self) -> str:
        pairs = ",".join(f"{l}->{self.ref_table}.{r}" for l, r in self.cols)
        return pairs


@dataclass
class Table:
    name: str
    namespace: str
    repo: str
    file: str
    columns: list = field(default_factory=list)
    pk: list = field(default_factory=list)
    fks: list = field(default_factory=list)
    indexes: list = field(default_factory=list)   # [(name, [cols])]
    uks: list = field(default_factory=list)       # [(name, [cols])]


def _text(el, tag) -> str | None:
    c = el.find(tag)
    if c is not None and c.text is not None:
        return c.text.strip()
    return None


def _parse_column(el) -> Column:
    col = Column(name=el.get("name", "?"))
    col.dtype = _text(el, "data-type") or ""
    col.size = _text(el, "max-size") or _text(el, "precision") or ""
    nullable = _text(el, "nullable")
    col.nullable = not (nullable and nullable.lower() == "false")
    col.default = _text(el, "default-value")
    col.generator = el.find("uniquevalue-generation") is not None
    av = el.find("allowed-values")
    if av is not None:
        col.allowed = [v.text.strip() for v in av.findall("value") if v.text]
    desc = _text(el, "description")
    if desc:
        col.description = re.sub(r"\s+", " ", desc)
    return col


def _parse_table(el, namespace, repo, relfile) -> Table:
    t = Table(name=el.get("name", "?"), namespace=namespace, repo=repo, file=relfile)
    cols = el.find("columns")
    if cols is not None:
        t.columns = [_parse_column(c) for c in cols.findall("column")]
    pk = el.find("primary-key")
    if pk is not None:
        t.pk = [c.text.strip() for c in pk.findall("primary-key-column") if c.text]
    fks = el.find("foreign-keys")
    if fks is not None:
        for fk in fks.iter("foreign-key"):
            pairs = []
            for fkc in fk.iter("fk-column"):
                local = _text(fkc, "fk-local-column") or "?"
                ref = _text(fkc, "fk-reference-column") or "?"
                pairs.append((local, ref))
            t.fks.append(FK(name=fk.get("name", ""),
                            ref_table=fk.get("reference-table-name", "?"),
                            cols=pairs))
    idxs = el.find("indexes")
    if idxs is not None:
        for ix in idxs.findall("index"):
            t.indexes.append((ix.get("name", ""),
                              [c.text.strip() for c in ix.findall("index-column") if c.text]))
    uks = el.find("unique-keys")
    if uks is not None:
        for uk in uks.findall("unique-key"):
            t.uks.append((uk.get("name", ""),
                          [c.text.strip() for c in uk.findall("unique-key-column") if c.text]))
    return t


def _fallback_namespace(path: str) -> str:
    parent = os.path.basename(os.path.dirname(path))
    if parent not in GENERIC_DIRS:
        return parent
    # derive from filename: data-dictionary-zcm.xml -> zcm
    stem = os.path.splitext(os.path.basename(path))[0]
    suffix = stem.replace("data-dictionary", "").strip("-")
    return suffix or parent


def parse_file(path: str, workspace_root: str) -> list:
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    text = XMLDECL_RE.sub("", text)
    text = DOCTYPE_RE.sub("", text)
    text = ENTITY_RE.sub("", text)
    # many files are bare <table> fragments (several roots) -> wrap before parsing
    root = ET.fromstring(f"<dd-root>{text}</dd-root>")

    relfile = os.path.relpath(path, workspace_root)
    repo = relfile.split(os.sep, 1)[0]
    tables = []
    for dd in root.iter("data-dictionary"):
        ns = dd.get("name") or _fallback_namespace(path)
        for tel in dd.iter("table"):
            tables.append(_parse_table(tel, ns, repo, relfile))
    seen = {id(t) for dd in root.iter("data-dictionary") for t in dd.iter("table")}
    ns = _fallback_namespace(path)
    for tel in root.iter("table"):
        if id(tel) not in seen:
            tables.append(_parse_table(tel, ns, repo, relfile))
    return tables


class DDIndex:
    def __init__(self, workspace_root: str, rescan_minutes: int = 15):
        self.root = os.path.abspath(workspace_root)
        self.rescan_secs = rescan_minutes * 60
        self.files: dict = {}        # path -> mtime
        self.file_tables: dict = {}  # path -> [Table]
        # dict-of-lists: same table name can exist in multiple namespaces
        self.tables: dict = {}       # lower name -> [Table]
        self.col_index: dict = {}    # lower col -> set of table names
        self.refs_in: dict = {}      # lower table -> [(from_table, fk_brief)]
        self.last_scan = 0.0
        self.parse_errors: list = []
        self.full_scan()

    # -- scanning ---------------------------------------------------------
    def _find_dd_files(self) -> list:
        hits = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
            for fn in filenames:
                if fn.startswith("data-dictionary") and fn.endswith(".xml"):
                    hits.append(os.path.join(dirpath, fn))
        return hits

    def full_scan(self):
        self.files.clear()
        self.file_tables.clear()
        self.parse_errors.clear()
        for path in self._find_dd_files():
            self._load(path)
        self._rebuild()
        self.last_scan = time.time()

    def _load(self, path: str):
        try:
            self.file_tables[path] = parse_file(path, self.root)
            self.files[path] = os.path.getmtime(path)
        except (ET.ParseError, OSError) as e:
            self.parse_errors.append(f"{os.path.relpath(path, self.root)}: {e}")

    @staticmethod
    def _signature(t: Table):
        return (t.namespace.lower(), t.name.lower(),
                tuple(c.brief() + c.name for c in t.columns),
                tuple(t.pk), tuple(fk.brief() for fk in t.fks))

    def _rebuild(self):
        self.tables.clear()
        self.col_index.clear()
        self.refs_in.clear()
        seen = set()
        # same dictionary tree is checked out under both subrepo/ and
        # subprojects/ -> dedupe identical tables, keep real divergences
        for path in sorted(self.file_tables):
            for t in self.file_tables[path]:
                sig = self._signature(t)
                if sig in seen:
                    continue
                seen.add(sig)
                self.tables.setdefault(t.name.lower(), []).append(t)
                for c in t.columns:
                    self.col_index.setdefault(c.name.lower(), set()).add(t.name)
                for fk in t.fks:
                    self.refs_in.setdefault(fk.ref_table.lower(), []).append(
                        (t.name, fk.name, fk.brief()))

    def refresh(self):
        if time.time() - self.last_scan > self.rescan_secs:
            self.full_scan()
            return
        changed = False
        for path, mtime in list(self.files.items()):
            try:
                m = os.path.getmtime(path)
            except OSError:
                del self.files[path]
                self.file_tables.pop(path, None)
                changed = True
                continue
            if m != mtime:
                self._load(path)
                changed = True
        if changed:
            self._rebuild()

    # -- queries (all return compact plaintext) ----------------------------
    def _lookup(self, table: str, namespace: str = "") -> list:
        cands = self.tables.get(table.lower().strip(), [])
        if namespace:
            cands = [t for t in cands if t.namespace.lower() == namespace.lower()]
        return cands

    def find_table(self, pattern: str, namespace: str = "") -> str:
        self.refresh()
        p = pattern.lower().strip()
        ns = namespace.lower().strip()
        hits = [t for tl in self.tables.values() for t in tl
                if p in t.name.lower() and (not ns or ns in t.namespace.lower())]
        hits.sort(key=lambda t: (len(t.name), t.name))
        if not hits:
            return f"no table matching '{pattern}'" + (f" in namespace '{namespace}'" if namespace else "")
        out = [f"{t.name} [{t.namespace}] {t.repo} ({len(t.columns)} cols)"
               for t in hits[:MAX_LIST]]
        if len(hits) > MAX_LIST:
            out.append(f"(+{len(hits) - MAX_LIST} more, refine pattern)")
        return "\n".join(out)

    def describe_table(self, table: str, namespace: str = "") -> str:
        self.refresh()
        cands = self._lookup(table, namespace)
        if not cands:
            return f"table '{table}' not found. Try find_table first."
        return "\n\n".join(self._describe_one(t) for t in cands)

    def _describe_one(self, t: Table) -> str:
        width = min(max((len(c.name) for c in t.columns), default=4), 28)
        lines = [f"{t.name} [{t.namespace}] {t.file}"]
        pk = set(t.pk)
        # build list per local col so a column in multiple FK constraints shows all targets
        fk_local: dict = {}
        for fk in t.fks:
            for l, r in fk.cols:
                fk_local.setdefault(l, []).append(f"{fk.ref_table}.{r}")
        for c in t.columns:
            flags = c.brief()
            if c.name in pk:
                flags += " PK"
            if c.name in fk_local:
                flags += f" FK->{','.join(fk_local[c.name])}"
            lines.append(f"  {c.name:<{width}} {flags}")
        if t.indexes:
            lines.append("idx: " + "; ".join(f"{n}({','.join(cs)})" for n, cs in t.indexes))
        # FK columns and PK are auto-indexed in DB even without an <index> entry;
        # MySQL names the auto index after the FK constraint -> show NAME(cols)
        auto = [f"{fk.name or 'unnamed'}({','.join(l for l, _ in fk.cols)})"
                for fk in t.fks]
        if t.pk:
            auto.insert(0, "PRIMARY(" + ",".join(t.pk) + ")")
        if auto:
            lines.append(f"auto-idx ({len(auto)}, PK/FK-derived): " + "; ".join(auto))
        if t.uks:
            lines.append("uk: " + "; ".join(f"{n}({','.join(cs)})" for n, cs in t.uks))
        return "\n".join(lines)

    def find_column(self, pattern: str, table_pattern: str = "", pk_only: bool = False) -> str:
        self.refresh()
        p = pattern.lower().strip()
        tp = table_pattern.lower().strip()
        hits = []
        for cname, tnames in self.col_index.items():
            if p in cname:
                for tn in tnames:
                    if tp and tp not in tn.lower():
                        continue
                    if pk_only:
                        tlist = self.tables.get(tn.lower())
                        if not tlist:
                            continue
                        col_obj = next((c for c in tlist[0].columns if c.name.lower() == cname), None)
                        if not col_obj or col_obj.name not in tlist[0].pk:
                            continue
                    hits.append((tn, cname))
        hits.sort()
        if not hits:
            if tp and any(p in c for c in self.col_index):
                return (f"column matching '{pattern}' exists, but not in tables "
                        f"matching '{table_pattern}'. Retry without table_pattern.")
            return f"no column matching '{pattern}'" + (" as PK" if pk_only else "")
        out = []
        for tn, cn in hits[:MAX_COL_HITS]:
            t = self.tables[tn.lower()][0]
            col = next((c for c in t.columns if c.name.lower() == cn), None)
            out.append(f"{tn}.{col.name if col else cn} {col.brief() if col else ''}".rstrip())
        if len(hits) > MAX_COL_HITS:
            out.append(f"(+{len(hits) - MAX_COL_HITS} more, refine pattern)")
        return "\n".join(out)

    def table_relations(self, table: str, direction: str = "both", limit: int = MAX_RELATIONS) -> str:
        self.refresh()
        cands = self._lookup(table)
        if not cands:
            return f"table '{table}' not found. Try find_table first."
        t = cands[0]
        lines = [f"{t.name} [{t.namespace}]"]
        if direction in ("out", "both"):
            outs = [f"  -> {fk.name + ': ' if fk.name else ''}{fk.brief()}"
                    for fk in t.fks]
            lines.append(f"references ({len(outs)}):")
            lines += outs[:limit]
            if len(outs) > limit:
                lines.append(f"  (+{len(outs) - limit} more)")
        if direction in ("in", "both"):
            # divergent table copies can register the same FK twice -> dedupe
            ins = list(dict.fromkeys(self.refs_in.get(t.name.lower(), [])))
            lines.append(f"referenced-by ({len(ins)}):")
            lines += [f"  <- {src}: {name + ': ' if name else ''}{brief}"
                      for src, name, brief in ins[:limit]]
            if len(ins) > limit:
                lines.append(f"  (+{len(ins) - limit} more)")
        return "\n".join(lines)

    def stats(self) -> str:
        self.refresh()
        per_repo: dict = {}
        total = 0
        for tl in self.tables.values():
            for t in tl:
                total += 1
                per_repo[t.repo] = per_repo.get(t.repo, 0) + 1
        lines = [f"files={len(self.files)} tables={total} "
                 f"columns={sum(len(s) for s in self.col_index.values())} "
                 f"scanned={time.strftime('%H:%M:%S', time.localtime(self.last_scan))}"]
        for repo, n in sorted(per_repo.items(), key=lambda x: -x[1]):
            lines.append(f"  {repo}: {n} tables")
        if self.parse_errors:
            lines.append(f"parse errors ({len(self.parse_errors)}):")
            lines += [f"  {e}" for e in self.parse_errors[:10]]
        return "\n".join(lines)

    def column_conventions(self, column_name: str) -> str:
        self.refresh()
        p = column_name.lower().strip()
        tnames = self.col_index.get(p, set())
        if not tnames:
            return f"column '{column_name}' not found in any table"
        type_groups: dict = {}
        pk_tables = []
        for tn in tnames:
            tlist = self.tables.get(tn.lower())
            if not tlist:
                continue
            t = tlist[0]
            col = next((c for c in t.columns if c.name.lower() == p), None)
            if not col:
                continue
            is_pk = col.name in t.pk
            sig = col.brief() + (" PK" if is_pk else "")
            type_groups.setdefault(sig, []).append(tn)
            if is_pk:
                pk_tables.append(tn)
        lines = [f"'{column_name}' — {len(tnames)} tables:"]
        for sig, tables in sorted(type_groups.items(), key=lambda x: -len(x[1])):
            shown = ", ".join(sorted(tables)[:6])
            more = f" (+{len(tables)-6} more)" if len(tables) > 6 else ""
            lines.append(f"  {sig:<40} {len(tables):>3}x  e.g. {shown}{more}")
        if pk_tables:
            lines.append(f"PK in: {', '.join(sorted(pk_tables))}")
        return "\n".join(lines)

    def design_table(self, columns: str) -> str:
        self.refresh()
        import json as _json
        col_names = []
        try:
            parsed = _json.loads(columns)
            if isinstance(parsed, list):
                col_names = [
                    (item.get("name", "") if isinstance(item, dict) else str(item)).strip()
                    for item in parsed
                ]
        except (_json.JSONDecodeError, ValueError, KeyError):
            col_names = [c.strip() for c in columns.split(",") if c.strip()]
        if not col_names:
            return "no columns provided — pass comma-separated names or a JSON array"
        lines = ["Table design suggestions:"]
        for col_name in col_names:
            p = col_name.lower()
            tnames = self.col_index.get(p, set())
            lines.append(f"\n  {col_name}")
            if not tnames:
                lines.append("    no existing convention — new column")
                continue
            pk_tables = []
            type_dist: dict = {}
            for tn in tnames:
                tlist = self.tables.get(tn.lower())
                if not tlist:
                    continue
                t = tlist[0]
                col = next((c for c in t.columns if c.name.lower() == p), None)
                if not col:
                    continue
                sig = col.dtype + (f"({col.size})" if col.size else "")
                if not col.nullable:
                    sig += " NN"
                type_dist[sig] = type_dist.get(sig, 0) + 1
                if col.name in t.pk:
                    pk_tables.append((tn, col))
            if pk_tables:
                for ref_table, ref_col in pk_tables[:3]:
                    lines.append(f"    FK candidate → {ref_table}.{ref_col.name} (PK, {ref_col.brief()})")
                if len(pk_tables) > 3:
                    lines.append(f"    (+{len(pk_tables)-3} more PK tables)")
            else:
                lines.append("    no PK match found — verify if FK is needed")
            if type_dist:
                top = max(type_dist, key=type_dist.__getitem__)
                pct = type_dist[top] * 100 // len(tnames)
                lines.append(f"    convention: {top} ({pct}% across {len(tnames)} tables)")
        return "\n".join(lines)

    def find_similar_tables(self, columns: str) -> str:
        self.refresh()
        col_names = {c.strip().lower() for c in columns.split(",") if c.strip()}
        if not col_names:
            return "no columns provided"
        scores: dict = {}
        for tname_lower, tlist in self.tables.items():
            t = tlist[0]
            t_cols = {c.name.lower() for c in t.columns}
            overlap = col_names & t_cols
            if overlap:
                scores[t.name] = (len(overlap), overlap, t)
        if not scores:
            return "no tables share any of the proposed columns"
        sorted_tables = sorted(scores.items(), key=lambda x: -x[1][0])
        lines = [f"Tables by column overlap ({len(col_names)} proposed columns):"]
        for tname, (count, overlap, t) in sorted_tables[:15]:
            pct = count * 100 // len(col_names)
            lines.append(
                f"  {tname} [{t.namespace}] — {count}/{len(col_names)} ({pct}%): "
                f"{', '.join(sorted(overlap))}"
            )
        if len(sorted_tables) > 15:
            lines.append(f"(+{len(sorted_tables)-15} more)")
        return "\n".join(lines)

    def namespace_overview(self, namespace: str) -> str:
        self.refresh()
        ns = namespace.lower().strip()
        tables = [t for tl in self.tables.values() for t in tl
                  if t.namespace.lower() == ns]
        if not tables:
            all_ns = sorted({t.namespace for tl in self.tables.values() for t in tl})
            close = [n for n in all_ns if ns in n.lower()]
            if close:
                return f"namespace '{namespace}' not found. Similar: {', '.join(close[:5])}"
            return f"namespace '{namespace}' not found. Use dd_stats() to list repos."
        tables.sort(key=lambda t: t.name)
        lines = [f"namespace '{namespace}' — {len(tables)} tables:"]
        for t in tables:
            fk_in_count = len(self.refs_in.get(t.name.lower(), []))
            lines.append(
                f"  {t.name:<45} {len(t.columns):>3} cols  "
                f"out:{len(t.fks)}  in:{fk_in_count}"
            )
        return "\n".join(lines)

    def orphan_fk_hints(self, table: str) -> str:
        self.refresh()
        cands = self._lookup(table)
        if not cands:
            return f"table '{table}' not found. Try find_table first."
        t = cands[0]
        existing_fk_cols = {l for fk in t.fks for l, _ in fk.cols}
        pk_cols = set(t.pk)
        hints = []
        for col in t.columns:
            if col.name in existing_fk_cols or col.name in pk_cols:
                continue
            col_lower = col.name.lower()
            if len(col_lower) < 4:
                continue
            if not any(col_lower.endswith(suf) for suf in FK_HINT_SUFFIXES):
                continue
            pk_refs = []
            for tn in self.col_index.get(col_lower, set()):
                if tn == t.name:
                    continue
                ref_tlist = self.tables.get(tn.lower())
                if not ref_tlist:
                    continue
                ref_t = ref_tlist[0]
                ref_col = next((c for c in ref_t.columns if c.name.lower() == col_lower), None)
                if ref_col and ref_col.name in ref_t.pk:
                    pk_refs.append(f"{ref_t.name}.{ref_col.name}")
            hints.append((col.name, col.brief(), pk_refs))
        if not hints:
            return f"{t.name}: no orphan FK hints found"
        lines = [f"{t.name} — {len(hints)} potential missing FK constraints:"]
        for col_name, brief, pk_refs in hints:
            if pk_refs:
                lines.append(f"  {col_name} ({brief}) → suggest FK to: {', '.join(pk_refs[:3])}")
            else:
                lines.append(f"  {col_name} ({brief}) → FK-like name, no matching PK in index")
        return "\n".join(lines)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    root, cmd = sys.argv[1], sys.argv[2]
    arg = sys.argv[3] if len(sys.argv) > 3 else ""
    t0 = time.time()
    idx = DDIndex(root)
    print(f"[scan {time.time() - t0:.1f}s]", file=sys.stderr)
    dispatch = {
        "find": lambda: idx.find_table(arg),
        "describe": lambda: idx.describe_table(arg),
        "column": lambda: idx.find_column(arg),
        "relations": lambda: idx.table_relations(arg),
        "stats": lambda: idx.stats(),
        "design": lambda: idx.design_table(arg),
        "similar": lambda: idx.find_similar_tables(arg),
        "conventions": lambda: idx.column_conventions(arg),
        "ns": lambda: idx.namespace_overview(arg),
        "orphans": lambda: idx.orphan_fk_hints(arg),
    }
    print(dispatch.get(cmd, lambda: f"unknown cmd {cmd}")())


if __name__ == "__main__":
    main()
