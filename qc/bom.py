"""BOM document check: the Word BOM against the BOM exported from CAD.

    python -m qc bom  BOM.docx  EXPORT.xlsx

The same split as the drawing review: code finds facts, the model decides.

Code (this file):
    read   the tables of the Word BOM (materials, outsourcing, coatings) and
           the 'Parts Only' / 'Indented' sheets of the CAD export
    pair   a document row with a CAD part by drawing reference, then by a
           part number that appears on both sides
    facts  quantities that differ, parts on one side only, a 'Ref material #'
           that points at the wrong row, a drawing number that disagrees
           with the file name, property names that look misspelt

Model (bom_judge.py), under the plain-English rules in qc/bom_policy.md:
    is the material / coating / name of a pair the same thing or not, which
    document rows with no CAD part are just consumables, which CAD property
    values are placeholders, and the review summary.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

NAMES = {
    "G1": "Quantity differs",
    "G2": "CAD part not in the BOM document",
    "G3": "Document row with no CAD part",
    "G4": "Material or item differs",
    "G5": "Coating differs",
    "G6": "'Ref material' points at the wrong row",
    "G7": "Name differs",
    "G8": "Placeholder or leftover value in CAD",
    "G9": "Drawing number disagrees with the file name",
    "G10": "Property name looks misspelt",
    "G11": "Rows could not be paired",
}

FIXED_COLUMNS = {"item", "level", "part number", "configuration", "type", "pdf", "drawing / pdf status", "model file"}


def norm(s) -> str:
    return re.sub(r"\s+", " ", str("" if s is None else s).replace("\xa0", " ")).strip()


def ref_key(s) -> str:
    """Drawing references are compared on letters and digits only."""
    return re.sub(r"[^A-Z0-9]", "", norm(s).upper())


def strip_rev(name: str) -> str:
    """'XY-100-03 REV. 00 REF' -> 'XY-100-03'."""
    m = re.search(r"[ _]REV", name, re.I)
    return norm(name[:m.start()] if m and m.start() > 0 else name)


def count_of(qty: str) -> Optional[int]:
    """'65 x 65 mm - 1 No' -> 1, '4 Nos' -> 4, '5 g' -> None (not a count)."""
    m = re.search(r"(\d+)\s*Nos?\b\.?", qty or "", re.I)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"\s*(\d+)\s*", qty or "")
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------------------
@dataclass
class DocRow:
    table: str                 # materials / outsourcing / coatings
    sl: int                    # running row number (Word numbers the column itself)
    cells: Dict[str, str]      # meaning -> text (description, type, standard, qty, drawing, ...)

    @property
    def ref(self) -> str:
        return ref_key(self.cells.get("drawing", ""))

    @property
    def count(self) -> Optional[int]:
        return count_of(self.cells.get("qty", ""))

    @property
    def where(self) -> str:
        return f"{self.table} row {self.sl}"

    def text(self, fields) -> str:
        labels = {"description": "Description", "type": "Type/Part No", "standard": "Standard/Grade",
                  "coating": "Coating", "process": "Process", "qty": "Qty", "manufacturer": "Manufacturer"}
        return "; ".join(f"{labels.get(f, f)}: {self.cells[f]}" for f in fields
                         if self.cells.get(f) and self.cells[f] not in ("-", "--"))


@dataclass
class CadItem:
    part_number: str
    config: str
    kind: str                  # Part / Assembly / Fastener
    qty: Optional[int]
    props: Dict[str, str]
    file: str = ""
    drawing_status: str = ""
    level: str = ""
    parent: Optional["CadItem"] = None
    own_ref: str = ""          # its own drawing number ('' if it has none)

    @property
    def ref_text(self) -> str:
        it = self
        for _ in range(50):
            if it.own_ref or it.parent is None:
                return it.own_ref
            it = it.parent
        return ""

    @property
    def ref(self) -> str:
        return ref_key(self.ref_text)

    def prop(self, names) -> str:
        low = {k.lower(): v for k, v in self.props.items()}
        for n in names:
            v = low.get(n.lower(), "")
            if v:
                return v
        return ""

    @property
    def where(self) -> str:
        return f"CAD {self.part_number}"


@dataclass
class Pair:
    doc: DocRow
    cad: CadItem
    basis: str
    verdicts: Dict[str, str] = field(default_factory=dict)   # what was compared -> same / different / unsure / not judged


@dataclass
class Finding:
    code: str
    severity: str              # must / look
    status: str                # fail / check / dropped
    message: str
    where: str = ""
    doc_text: str = ""
    cad_text: str = ""
    by: str = "code"           # code / model
    history: List[str] = field(default_factory=list)
    id: str = ""

    @property
    def name(self) -> str:
        return NAMES.get(self.code, self.code)

    @property
    def group(self) -> Optional[str]:
        if self.status == "check":
            return "check"
        return self.severity if self.status == "fail" else None


# ---------------------------------------------------------------------------
# Reading the Word BOM
# ---------------------------------------------------------------------------
def _canon(header: str, columns: dict) -> Optional[str]:
    h = norm(header).lower()
    for meaning, words in columns.items():
        if any(w in h for w in words):
            return meaning
    return None


def _row_cells(row) -> List[str]:
    seen, out = [], []
    for c in row.cells:
        if any(c._tc is s for s in seen):      # a merged cell is listed once per column
            continue
        seen.append(c._tc)
        out.append(norm(" ".join(p.text for p in c.paragraphs)))
    return out


def read_word_bom(path, cfg) -> Dict[str, List[DocRow]]:
    """The BOM tables of the document. A table is recognised by its header
    row (a description column and a drawing-reference column); its kind by
    whether it has a Process or a Coating column."""
    import docx
    columns = cfg["bom"]["columns"]
    out: Dict[str, List[DocRow]] = {"materials": [], "outsourcing": [], "coatings": []}
    for t in docx.Document(str(path)).tables:
        rows = [_row_cells(r) for r in t.rows]
        if len(rows) < 2:
            continue
        head = [_canon(h, columns) for h in rows[0]]
        if "description" not in head or "drawing" not in head:
            continue
        kind = "outsourcing" if "process" in head else "coatings" if "coating" in head else "materials"
        for cells in rows[1:]:
            got = {}
            for meaning, text in zip(head, cells):
                if meaning and meaning not in got:
                    got[meaning] = text
            if not any(v for k, v in got.items()):
                continue
            out[kind].append(DocRow(kind, len(out[kind]) + 1, got))
    return out


# ---------------------------------------------------------------------------
# Reading the CAD export (the workbook written by the GenerateBOM macro)
# ---------------------------------------------------------------------------
def _read_sheet(wb, name) -> List[CadItem]:
    if name not in wb.sheetnames:
        return []
    ws = wb[name]
    rows = [[norm(c) for c in r] for r in ws.iter_rows(values_only=True)]
    hdr = next((i for i, r in enumerate(rows[:25]) if any(c.lower() == "part number" for c in r)), None)
    if hdr is None:
        return []
    head = [c.lower() for c in rows[hdr]]
    col = {h: i for i, h in enumerate(head) if h}
    qty_col = next((i for i, h in enumerate(head) if h.startswith("qty")), None)
    first = 0
    prop_cols = [(i, rows[hdr][i]) for i, h in enumerate(head)
                 if h and h not in FIXED_COLUMNS and not h.startswith("qty")]
    items = []
    for r in rows[hdr + 1:]:
        r = r + [""] * (len(head) - len(r))
        file = r[col["model file"]] if "model file" in col else ""
        pn = r[col["part number"]]
        if not pn or not file:
            continue                       # section headings and blank lines
        try:
            qty = int(float(r[qty_col])) if qty_col is not None and r[qty_col] else None
        except ValueError:
            qty = None
        items.append(CadItem(
            part_number=pn, config=r[col["configuration"]] if "configuration" in col else "",
            kind=(r[col["type"]] if "type" in col else "Part") or "Part", qty=qty,
            props={name_: r[i] for i, name_ in prop_cols if r[i]},
            file=file, drawing_status=r[col["drawing / pdf status"]] if "drawing / pdf status" in col else "",
            level=r[first]))
    return items


def read_export(path, cfg) -> dict:
    """Parts (flat, total quantities) and the assembly tree, with each item's
    drawing reference worked out the same way as on the Word BOM sheet: its
    own drawing number, else the drawing of the assembly it sits in."""
    import openpyxl
    b = cfg["bom"]
    wb = openpyxl.load_workbook(str(path), data_only=True)
    parts = _read_sheet(wb, b["export_sheet"])
    tree = _read_sheet(wb, b["tree_sheet"])
    if not parts:
        raise ValueError(f"no '{b['export_sheet']}' sheet with a 'Part Number' header in {Path(path).name}")

    by_level = {t.level: t for t in tree}
    for t in tree:
        if t.level == "0":
            continue
        up = t.level.rsplit(".", 1)[0] if "." in t.level else "0"
        t.parent = by_level.get(up)
    top = by_level.get("0")
    first_seen = {}
    for t in tree:
        first_seen.setdefault((t.part_number, t.config), t)
    for p in parts:
        t = first_seen.get((p.part_number, p.config))
        p.parent = t.parent if t else top

    stem = ""
    if top:
        name = strip_rev(top.part_number)
        if "-" in name[1:]:
            stem = name[:name.rindex("-") + 1]
    facts = []
    seen = set()
    for it in tree + parts:
        if it.kind.lower() == "fastener":
            continue
        prop = norm(it.prop(b["cad"]["drawing"]))
        name = strip_rev(it.part_number)

        def has(s):
            return bool(stem) and len(s) > len(stem) and ref_key(s).startswith(ref_key(stem))
        if not stem:
            it.own_ref = prop or name
        elif has(name):
            # the file name is the part number; a property that disagrees with it is reported, not used
            it.own_ref = name
            if prop and ref_key(prop) != ref_key(name) and it.part_number not in seen:
                seen.add(it.part_number)
                facts.append(Finding("G9", b["severity"]["G9"], "fail",
                                     f"{it.part_number}: the Drawing No property is '{prop}', but the file name gives "
                                     f"'{name}'.", it.where, cad_text=f"Drawing No: {prop}"))
        elif has(prop):
            it.own_ref = prop
    return {"parts": parts, "tree": tree, "top": top, "facts": facts}


# ---------------------------------------------------------------------------
# Facts
# ---------------------------------------------------------------------------
def cad_text(it: CadItem, what: str, cfg) -> str:
    c = cfg["bom"]["cad"]
    if it.kind.lower() == "fastener":
        head = Path(it.file.replace("\\", "/")).stem.split("_")[0]
        return f"Toolbox fastener: {it.part_number}; {head}"
    if what == "coating":
        return f"Finish: {it.prop(c['finish'])}"
    if what == "name":
        return f"Title: {it.prop(c['title'])}"
    out = [f"Material: {it.prop(c['material'])}" if it.prop(c["material"]) else "",
           f"Part number: {strip_rev(it.part_number)}"]
    return "; ".join(x for x in out if x)


def compare(doc: dict, cad: dict, cfg) -> dict:
    """Pair the rows and list the facts. Nothing here judges wording: a pair
    is two texts for the model, a fact is something exact."""
    sev = cfg["bom"]["severity"]
    findings: List[Finding] = list(cad["facts"])
    parts: List[CadItem] = cad["parts"]

    # ---- materials: pair by drawing reference, then by a shared part number
    mats = doc["materials"]
    pairs: List[Pair] = []
    doc_left = list(mats)
    cad_left = list(parts)

    def take(d, c, basis):
        pairs.append(Pair(d, c, basis))
        doc_left.remove(d)
        cad_left.remove(c)

    for c in list(cad_left):                       # part number written in the document row
        pn = ref_key(strip_rev(c.part_number))
        if c.kind.lower() == "fastener" or len(pn) < 5:
            continue
        hits = [d for d in doc_left if pn in ref_key(" ".join(d.cells.values()).replace(d.cells.get("drawing", ""), ""))]
        if len(hits) == 1:
            take(hits[0], c, "same part number")
    by_ref: Dict[str, dict] = {}
    for d in doc_left:
        by_ref.setdefault(d.ref, {"doc": [], "cad": []})["doc"].append(d)
    for c in cad_left:
        by_ref.setdefault(c.ref, {"doc": [], "cad": []})["cad"].append(c)
    groups = []                                    # same drawing, several rows: the model pairs these
    for ref, g in by_ref.items():
        if ref and len(g["doc"]) == 1 and len(g["cad"]) == 1:
            take(g["doc"][0], g["cad"][0], "same drawing reference")
        elif ref and g["doc"] and g["cad"]:
            groups.append({"ref": g["cad"][0].ref_text or g["doc"][0].cells.get("drawing", ""),
                           "doc": list(g["doc"]), "cad": list(g["cad"])})

    # ---- coatings and outsourcing rows against the CAD part of the same drawing
    own = {}
    for c in parts:
        if c.own_ref:
            own.setdefault(ref_key(c.own_ref), c)
    coat_pairs, name_pairs = [], []
    fin = cfg["bom"]["cad"]["finish"]
    coated_refs = set()
    for d in doc["coatings"]:
        c = own.get(d.ref)
        if c is None:
            findings.append(Finding("G3", "look", "check", f"Coatings row {d.sl} ({d.cells.get('description', '')}, "
                                    f"{d.cells.get('drawing', '')}): no CAD part has this drawing reference.",
                                    d.where, d.text(["description", "coating"])))
            continue
        coated_refs.add(d.ref)
        if c.prop(fin):
            coat_pairs.append(Pair(d, c, "same drawing reference"))
        else:
            findings.append(Finding("G5", sev["G5_missing"], "fail",
                                    f"{c.ref_text}: the document gives a coating ({d.cells.get('coating', '')}) but the "
                                    f"CAD part has no Finish.", d.where, d.text(["description", "coating"]),
                                    f"{c.part_number}: Finish is empty"))
        name_pairs.append(Pair(d, c, "same drawing reference"))
    if doc["coatings"]:
        for c in parts:
            if c.kind.lower() == "part" and c.prop(fin) and c.ref not in coated_refs:
                findings.append(Finding("G5", sev["G5_missing"], "fail",
                                        f"{c.part_number}: CAD has a Finish ({c.prop(fin)}) but the "
                                        f"document's coatings table has no row for it.", c.where,
                                        cad_text=f"{c.part_number}: Finish: {c.prop(fin)}"))
    by_sl = {d.sl: d for d in mats}
    for d in doc["outsourcing"]:
        c = own.get(d.ref)
        if c is not None:
            name_pairs.append(Pair(d, c, "same drawing reference"))
        m = re.search(r"#\s*(\d+)", d.cells.get("process", ""))
        if m:
            target = by_sl.get(int(m.group(1)))
            if target is None or target.ref != d.ref:
                findings.append(Finding(
                    "G6", sev["G6"], "fail",
                    f"Outsourcing row {d.sl} ({d.cells.get('description', '')}, {d.cells.get('drawing', '')}) says "
                    f"'{d.cells.get('process', '')}', but materials row {m.group(1)} is "
                    + (f"{target.cells.get('description', '')} ({target.cells.get('drawing', '')})." if target else "not in the table."),
                    d.where, d.text(["description", "process"]),
                    target.text(["description", "type"]) if target else ""))

    return {"pairs": pairs, "groups": groups, "doc_left": doc_left, "cad_left": cad_left,
            "coat_pairs": coat_pairs, "name_pairs": _unique_names(name_pairs), "findings": findings}


def _unique_names(pairs: List[Pair]) -> List[Pair]:
    """A part named in both the outsourcing and the coatings table is asked about once per different name."""
    seen, out = set(), []
    for p in pairs:
        k = (p.cad.part_number, norm(p.doc.cells.get("description", "")).lower())
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def settle(result: dict, cfg) -> None:
    """After the model has paired what it can: quantities of every pair, and
    what is still on one side only."""
    sev = cfg["bom"]["severity"]
    f = result["findings"]
    for p in result["pairs"]:
        dc = p.doc.count
        if dc is not None and p.cad.qty is not None and dc != p.cad.qty:
            f.append(Finding("G1", sev["G1"], "fail",
                             f"{p.cad.ref_text or p.cad.part_number}: the document says {dc}, the CAD assembly has "
                             f"{p.cad.qty}.", p.doc.where, f"Qty: {p.doc.cells.get('qty', '')}",
                             f"{p.cad.part_number}: quantity {p.cad.qty}"))
    paired = {id(p.cad) for p in result["pairs"]}
    open_groups = {id(c) for g in result["groups"] if not g.get("answered") for c in g["cad"]}
    for c in result["cad_left"]:
        if id(c) in paired:
            continue
        if id(c) in open_groups:           # several rows under one drawing and no model to pair them
            f.append(Finding("G11", "look", "check",
                             f"{c.part_number} (quantity {c.qty}) shares drawing {c.ref_text} with several document "
                             f"rows; they were not paired (this needs the model). Compare by hand.", c.where,
                             cad_text=cad_text(c, "material", cfg)))
        else:
            f.append(Finding("G2", sev["G2"], "fail",
                             f"{c.part_number} (quantity {c.qty}) is in the CAD assembly but no row of the document's "
                             f"materials table matches it.", c.where, cad_text=cad_text(c, "material", cfg)))


def property_name_facts(cad: dict, cfg) -> List[Finding]:
    """Two property names one letter apart, never filled on the same part
    (TITLE on the assemblies, TILE on the parts): almost always a typo."""
    items = cad["tree"] + cad["parts"]
    names: Dict[str, set] = {}
    for it in items:
        for k in it.props:
            names.setdefault(k, set()).add(it.part_number)
    out, keys = [], sorted(names)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if _one_apart(a.lower(), b.lower()) and not (names[a] & names[b]):
                few, many = sorted((a, b), key=lambda k: len(names[k]))
                out.append(Finding("G10", cfg["bom"]["severity"]["G10"], "fail",
                                   f"Properties '{a}' and '{b}' look like the same property spelt two ways: "
                                   f"'{few}' is used on {len(names[few])} item(s), '{many}' on {len(names[many])}.",
                                   "CAD properties", cad_text=f"{few}: {', '.join(sorted(names[few])[:6])}"))
    return out


def _one_apart(a: str, b: str) -> bool:
    if a == b or abs(len(a) - len(b)) > 1 or min(len(a), len(b)) < 3:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    s, l = sorted((a, b), key=len)
    return any(l[:i] + l[i + 1:] == s for i in range(len(l)))
