"""MCP/dd_index vs raw dd-XML cross-check for FK constraint names.

Independently extracts FKs with regex (no shared code with dd_index's ET
parser) and verifies dd_index output exposes the same names everywhere.

    python3 test_fk_names.py <workspace_root>
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dd_index import DDIndex

# attribute order varies across dd files -> capture the tag, read attrs separately
FK_RE = re.compile(r"<foreign-key\b([^>]*)>(.*?)</foreign-key>", re.S)
# (?<![-\w]) so 'name=' doesn't match inside 'reference-table-name='
ATTR_RE = {k: re.compile(r"(?<![-\w])" + k + r'\s*=\s*"([^"]*)"')
           for k in ("name", "reference-table-name")}
LOCAL_RE = re.compile(r"<fk-local-column>\s*([^<\s]+)\s*</fk-local-column>")
TABLE_RE = re.compile(r'<table name="([^"]+)"\s*>(.*?)</table>', re.S)

PASS = FAIL = 0
def check(label, ok, detail=""):
    global PASS, FAIL
    PASS, FAIL = PASS + ok, FAIL + (not ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f" -- {detail}" if detail and not ok else ""))


def raw_fks(xml_text, table):
    """{(fk_name, ref_table, local_cols_csv)} for one table, via regex only."""
    out = set()
    for tname, body in TABLE_RE.findall(xml_text):
        if tname != table:
            continue
        for attrs, fkbody in FK_RE.findall(body):
            name = (ATTR_RE["name"].search(attrs) or [None, ""])[1]
            ref = (ATTR_RE["reference-table-name"].search(attrs) or [None, "?"])[1]
            out.add((name, ref, ",".join(LOCAL_RE.findall(fkbody))))
    return out


def main(root):
    idx = DDIndex(root)
    raw_cache = {}
    def xml_of(t):
        path = os.path.join(root, t.file)
        if path not in raw_cache:
            raw_cache[path] = open(path, encoding="utf-8", errors="replace").read()
        return raw_cache[path]

    # -- Scenario 1: full sweep, every table in every dd file --------------
    print("S1: full sweep — parsed FK (name, ref, cols) == raw XML, all tables")
    mismatches, total_fk, unnamed = [], 0, 0
    for tl in idx.tables.values():
        for t in tl:
            got = {(fk.name, fk.ref_table, ",".join(l for l, _ in fk.cols))
                   for fk in t.fks}
            want = raw_fks(xml_of(t), t.name)
            total_fk += len(got)
            unnamed += sum(1 for n, _, _ in got if not n)
            # raw regex sees every copy of the table in the file; index entry
            # is one copy -> index FKs must be a subset of raw, and non-empty
            # raw must not name-mismatch
            if not got <= want and want:
                mismatches.append((t.name, t.file, got - want))
    check(f"{sum(len(tl) for tl in idx.tables.values())} tables, {total_fk} FKs, "
          f"{unnamed} unnamed", not mismatches, str(mismatches[:3]))

    # -- Scenario 2: describe_table auto-idx carries FK names --------------
    print("S2: describe_table auto-idx shows NAME(cols)")
    for tbl in ["InvoiceTable", "PayInvoiceTable", "InvoiceItemTable",
                "CustomerTable", "GeneralLedger"]:
        t = idx._lookup(tbl)[0]
        out = idx.describe_table(tbl)
        missing = [fk.name for fk in t.fks if fk.name and
                   f"{fk.name}({','.join(l for l, _ in fk.cols)})" not in out]
        check(f"{tbl} ({len(t.fks)} FKs)", not missing, f"missing {missing}")

    # -- Scenario 3: composite FK keeps full column list -------------------
    print("S3: composite FK")
    out = idx.describe_table("InvoiceTable")
    check("InvoiceTable_AddressID_FK(CustomerID,AddressID)",
          "InvoiceTable_AddressID_FK(CustomerID,AddressID)" in out)

    # -- Scenario 4: table_relations 'out' direction has names -------------
    print("S4: relations out")
    rel = idx.table_relations("InvoiceTable", "out")
    t = idx._lookup("InvoiceTable")[0]
    missing = [fk.name for fk in t.fks if fk.name and f"{fk.name}: " not in rel]
    check(f"InvoiceTable -> ({len(t.fks)})", not missing, f"missing {missing}")

    # -- Scenario 5: relations 'in' direction has names ---------------------
    print("S5: relations in")
    rel = idx.table_relations("CustomerTable", "in")
    named = re.findall(r"<- \S+ (\S+_FK\w*):", rel)
    check(f"CustomerTable <- shows FK names ({len(named)} named)", len(named) > 0)
    check("InvoiceTable_CustID_FK present", "InvoiceTable_CustID_FK" in rel)

    # -- Scenario 6: table with no FKs -> no auto-idx noise, no crash ------
    print("S6: FK-less table")
    nofk = next(t for tl in idx.tables.values() for t in tl
                if not t.fks and t.pk)
    out = idx.describe_table(nofk.name, nofk.namespace)
    check(f"{nofk.name}: only PRIMARY in auto-idx",
          "PRIMARY(" in out and "unnamed" not in out)

    # -- Scenario 7: unnamed FKs render as 'unnamed', not blank ------------
    print("S7: unnamed FK rendering")
    anon = next((t for tl in idx.tables.values() for t in tl
                 if any(not fk.name for fk in t.fks)), None)
    if anon:
        out = idx.describe_table(anon.name, anon.namespace)
        check(f"{anon.name}: 'unnamed(' rendered", "unnamed(" in out)
    else:
        check("no unnamed FKs exist in any dd (nothing to render)", True)

    # -- Scenario 8: explicit <index>/<unique-key> output unchanged --------
    print("S8: explicit idx/uk regression")
    out = idx.describe_table("InvoiceTable")
    for frag in ["INVOICETABLE_CreatedTime_IDX(CreatedTime)",
                 "INVOICETABLE_LF_FCBAL_IDX(LFCalTime,FCBalance)"]:
        check(frag, frag in out)

    print(f"\n{PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main(sys.argv[1])
