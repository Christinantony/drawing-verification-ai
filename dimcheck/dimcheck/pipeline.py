"""
Drawing PDF + dimension checklist (.docx / .doc) -> checklist with the
Tolerance column filled, and every row reported.

Two modes per row, decided by whether the checklist cell is empty:
  * fill    - empty cell: write the tolerance read from the drawing.
  * verify  - cell already filled: compare it with the drawing and report a
              mismatch (never overwritten unless overwrite_existing=True).

This assists a QC engineer, it doesn't replace one: each row says where its
tolerance came from (explicit on the drawing / general table / assumed /
unresolved) and how confident the match was.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from . import checklist_io
from .dimension_matcher import MatchResult, find_dimension, printed_decimals
from .general_tolerance import GeneralToleranceTable, parse_general_tolerance_table
from .pdf_layout import flat_text, load_page_layout
from .zoning import detect_grid

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sheetreader import build_cells, read_title_block  # noqa: E402


@dataclass
class RowReport:
    zone: str
    dimension: str
    existing_tolerance: str
    resolved_tolerance: Optional[str]
    source: str            # "explicit" | "general_table" | "assumed" | "model" | "unresolved"
    confidence: str
    notes: List[str]
    verdict: str = ""      # "filled" | "match" | "MISMATCH" | "corrected" | "kept" | "not set"
    # -- for a second look and for writing back --------------------------------
    row_index: int = -1
    where: str = ""                # "zone" | "near" | "elsewhere" | "" (not found)
    found_zone: str = ""
    matched_text: str = ""
    anchor: Optional[tuple] = None  # box of the dimension text on the sheet (points)
    spot: Optional[tuple] = None    # box of the dimension with its tolerance figures
    zone_box: Optional[tuple] = None
    ocr: bool = False
    reread: bool = False           # found only when the zone was read again at high resolution
    action: str = ""               # "correct": replace the checklist's value when writing back
    judged: str = ""               # what the model read on the image, in words
    shade: Optional[str] = None    # colour of the cell in the saved copy


def parse_tolerance_text(text: str) -> Optional[Tuple[float, float]]:
    """'±0.1' -> (0.1, -0.1); '0/-0.2' -> (0, -0.2); '+0.02/+0.01' -> (0.02, 0.01).
    Returns (upper, lower) with upper >= lower, or None if not numeric."""
    t = (text or "").replace(" ", "").replace("−", "-").replace("+/-", "±")
    m = re.fullmatch(r"±(\d*\.?\d+)", t)
    if m:
        v = float(m.group(1))
        return v, -v
    m = re.fullmatch(r"([+\-]?\d*\.?\d+)/([+\-]?\d*\.?\d+)", t)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        return max(a, b), min(a, b)
    return None


def same_tolerance(a: str, b: str) -> Optional[bool]:
    pa, pb = parse_tolerance_text(a), parse_tolerance_text(b)
    if pa is None or pb is None:
        return None
    return abs(pa[0] - pb[0]) < 1e-9 and abs(pa[1] - pb[1]) < 1e-9


def general_from_sheet(layout) -> GeneralToleranceTable:
    """General tolerance block, read from the title block's own cells
    (falls back to a regex over the page text)."""
    gt = {}
    if layout.sheet is not None:
        try:
            gt = read_title_block(layout.sheet, build_cells(layout.sheet)).general_tolerance or {}
        except Exception:
            gt = {}
    if gt and any(gt.values()):
        return GeneralToleranceTable(without_decimal=gt.get("without_decimal"),
                                     one_decimal=gt.get("one_decimal"),
                                     two_decimal=gt.get("two_decimal"),
                                     angle=gt.get("angle"))
    return parse_general_tolerance_table(flat_text(layout))


def resolve_tolerance(match: MatchResult, general: GeneralToleranceTable) -> Tuple[Optional[str], str, List[str]]:
    notes = list(match.notes)
    if match.tolerance:
        return match.tolerance.format(), "explicit", notes
    if match.fit_code:
        notes.append(f"Fit code '{match.fit_code}' printed next to the dimension; look up its "
                     "limits for this size (ISO 286) - not converted automatically.")
        return None, "unresolved", notes
    if match.matched_token is None:
        return None, "unresolved", notes
    text = match.matched_text
    if text.rstrip().endswith("°"):
        if general.angle:
            return general.angle, "general_table", notes
        return None, "unresolved", notes + ["Angle dimension and no ANGLE general tolerance read."]
    decimals = printed_decimals(text)
    if decimals is None:
        if general.one_decimal:
            notes.append(f"'{text}' isn't a plain number (thread/feature callout) and has no tolerance "
                         f"beside it; ONE DECIMAL general tolerance ({general.one_decimal}) assumed - "
                         "confirm for this feature type.")
            return general.one_decimal, "assumed", notes
        return None, "unresolved", notes
    value = general.lookup_by_decimals(decimals)
    if value is None:
        notes.append(f"No general tolerance for {decimals}-decimal dimensions ('{text}') was read "
                     "from the title block.")
        return None, "unresolved", notes
    return value, "general_table", notes


FILL_CONFIRMED = "FFF2CC"   # light yellow: filled, read from the drawing
FILL_TO_CONFIRM = "F8CBAD"  # light orange: filled, an engineer must confirm
FILL_CORRECTED = "BDD7EE"   # light blue: a wrong value replaced (the old value is in a comment)


@dataclass
class Examined:
    """A checklist compared with its drawing, nothing written yet."""
    pdf_path: str
    layout: object
    grid: object
    general: GeneralToleranceTable
    document: object
    table: object
    rows: list
    reports: List[RowReport]
    tol_col: int
    raster: object = None
    notes: List[str] = field(default_factory=list)
    reread: dict = field(default_factory=dict)   # zone -> words read again at high resolution (scans)


def _box(words, pad=0.0):
    return (min(w.x0 for w in words) - pad, min(w.y0 for w in words) - pad,
            max(w.x1 for w in words) + pad, max(w.y1 for w in words) + pad)


def general_ocr(text: str, general: GeneralToleranceTable) -> GeneralToleranceTable:
    """On a scan the "±" of the general tolerance block is often read as "+",
    "£", "t" or "4" ("ONE DECIMAL : 40.1"). Fill the lines that were not read."""
    def near(pattern, angle=False):
        m = re.search(pattern, text, re.I)
        if not m:
            return None
        v = re.search(r"[:;.]?\s*(?:[+±£t]|4(?=[01]\b|0?\.\d))\s*(1/2|½|\d+(?:\.\d+)?)\s*(°?)", text[m.end(): m.end() + 30])
        if not v:
            return None
        val = "0.5" if v.group(1) in ("1/2", "½") else v.group(1)
        return f"±{val}" + ("°" if angle else "")
    return GeneralToleranceTable(
        without_decimal=general.without_decimal or near(r"WITHOUT\s+DECIMAL"),
        one_decimal=general.one_decimal or near(r"\bONE\s+DECIMAL"),
        two_decimal=general.two_decimal or near(r"\bTWO\s+DECIMAL"),
        angle=general.angle or near(r"\bANGLE\b", angle=True))


def verdict_for(existing: str, tol: Optional[str], source: str, notes: List[str]) -> str:
    """The row's verdict before anything is written."""
    if not existing:
        return "to fill" if tol else "not set"
    same = same_tolerance(existing, tol) if tol else None
    if tol is None:
        notes.append("Checklist already has a value; the drawing value could not be read to verify it.")
        return "kept"
    if same:
        return "match"
    if same is None:
        notes.append(f"Checklist value '{existing}' isn't in a form that can be compared.")
        return "kept"
    notes.insert(0, f"Checklist says {existing}, drawing says {tol} ({source}).")
    return "MISMATCH"


def examine(pdf_path: str, checklist_path: str, page_number: int = 0, zone_col: int = 1, dim_col: int = 2,
            tol_col: int = 3, force_ocr: bool = False, ocr_dpi: int = 300) -> Examined:
    """Compare every row of the checklist with the drawing. Only the rows the
    checklist already has are looked at - a dimension that is on the drawing
    but not on the checklist is never added."""
    from . import ocr_help
    layout = load_page_layout(pdf_path, page_number=page_number, force_ocr=force_ocr, ocr_dpi=ocr_dpi)
    ocr = layout.source == "ocr"
    tokens = layout.tokens
    raster = ocr_help.Raster(pdf_path, page_number, layout.sheet.rotation_deg if layout.sheet is not None else 0)
    info: List[str] = []
    extra_cols = extra_rows = None
    if ocr:
        tokens, n = ocr_help.split_merged(tokens)
        layout.tokens = tokens
        if n:
            info.append(f"Scanned drawing: {n} dimension(s) were read with the ± as '+' and no space "
                        "(75.4+0.1); taken as ±.")
        try:
            extra_cols, extra_rows = ocr_help.margin_labels(raster)
        except Exception as e:           # OCR program missing, image too small...
            info.append(f"Zone labels in the border could not be read ({e}).")
    grid = detect_grid(tokens, layout.page_width, layout.page_height, extra_cols, extra_rows, complete=ocr)
    general = general_from_sheet(layout)
    if ocr:
        general = general_ocr(flat_text(layout), general)

    document, table, rows = checklist_io.load_checklist_rows(
        checklist_path, zone_col=zone_col, dim_col=dim_col, tol_col=tol_col)

    reread_cache: dict = {}
    reports: List[RowReport] = []
    for i, row in enumerate(rows):
        match = find_dimension(tokens, grid, row.zone, row.dimension)
        zone_box = grid.cell_bounds(row.zone)
        zb = (zone_box[0], zone_box[2], zone_box[1], zone_box[3]) if zone_box else None   # x0, y0, x1, y1
        reread = False
        if ocr and zb and match.where != "zone":
            # the sheet-wide OCR missed it in its zone: read the zone again, sharper
            if row.zone not in reread_cache:
                try:
                    reread_cache[row.zone] = ocr_help.reread_box(
                        raster, (zb[0] - 24, zb[1] - 24, zb[2] + 24, zb[3] + 24))
                except Exception:
                    reread_cache[row.zone] = []
            again = reread_cache[row.zone]
            if again:
                m2 = find_dimension(again, grid, row.zone, row.dimension, anywhere=False)
                if m2.matched_token is not None:
                    match, reread = m2, True
                    match.confidence = "medium"
                    match.notes.append("Read when the zone was read again at a higher resolution.")
        tol, source, notes = resolve_tolerance(match, general)
        if i == 0:
            notes = list(grid.warnings) + notes
        verdict = verdict_for(row.existing_tolerance, tol, source, notes)
        t = match.matched_token
        reports.append(RowReport(
            zone=row.zone, dimension=row.dimension, existing_tolerance=row.existing_tolerance,
            resolved_tolerance=tol, source=source, confidence=match.confidence, notes=notes, verdict=verdict,
            row_index=row.row_index, where=match.where, found_zone=match.found_zone, matched_text=match.matched_text,
            anchor=t.bbox if t is not None else None,
            spot=_box([t] + list(match.figures)) if t is not None else None,
            zone_box=zb, ocr=ocr, reread=reread))
    return Examined(pdf_path=pdf_path, layout=layout, grid=grid, general=general, document=document, table=table,
                    rows=rows, reports=reports, tol_col=tol_col, raster=raster, notes=info, reread=reread_cache)


def write_back(ex: Examined, output_path: Optional[str], overwrite_existing: bool = False,
               mark_filled: bool = False) -> List[RowReport]:
    """Write the tolerances into the checklist and save it as output_path.
    Empty cells are filled. A cell that already has a value is replaced only
    if overwrite_existing is set or the row was marked action="correct"; the
    old value is then kept in a Word comment on the cell. No row is added or
    removed."""
    for r in ex.reports:
        tol = r.resolved_tolerance
        if r.verdict == "MISMATCH" and tol and (overwrite_existing or r.action == "correct"):
            shade = FILL_CORRECTED if mark_filled else None
            checklist_io.write_tolerance(ex.table, r.row_index, ex.tol_col, tol, shade=shade)
            if mark_filled:
                checklist_io.comment_cell(ex.document, ex.table, r.row_index, ex.tol_col,
                                          f"Was {r.existing_tolerance}; the drawing shows {tol}. "
                                          + (r.judged or f"Source: {r.source}."))
            r.shade = shade
            r.verdict = "corrected" if r.action == "correct" else "MISMATCH (overwritten)"
        elif r.verdict == "to fill":
            if not tol:
                r.verdict = "not set"
                continue
            shade = None
            if mark_filled:
                shade = r.shade or (FILL_CONFIRMED if (r.source in ("explicit", "general_table")
                                                       and r.confidence == "high") else FILL_TO_CONFIRM)
            checklist_io.write_tolerance(ex.table, r.row_index, ex.tol_col, tol, shade=shade)
            r.shade = shade
            r.verdict = "filled"
    if output_path:
        checklist_io.save(ex.document, output_path)
    if ex.raster is not None:
        ex.raster.drop()
    return ex.reports


def process(pdf_path: str, checklist_path: str, output_path: Optional[str], page_number: int = 0,
            zone_col: int = 1, dim_col: int = 2, tol_col: int = 3, overwrite_existing: bool = False,
            force_ocr: bool = False, ocr_dpi: int = 300,
            mark_filled: bool = False) -> List[RowReport]:
    """mark_filled: shade every changed cell in the saved copy - yellow when
    read from the drawing (explicit or general table) at high confidence,
    orange when assumed or found only near its zone (an engineer must confirm),
    blue when a wrong value was replaced."""
    ex = examine(pdf_path, checklist_path, page_number=page_number, zone_col=zone_col, dim_col=dim_col,
                 tol_col=tol_col, force_ocr=force_ocr, ocr_dpi=ocr_dpi)
    reports = write_back(ex, output_path, overwrite_existing=overwrite_existing, mark_filled=mark_filled)
    if reports and ex.notes:
        reports[0].notes = ex.notes + reports[0].notes
    return reports


def print_report(reports: List[RowReport]) -> None:
    print(f"{'ZONE':<6}{'DIMENSION':<16}{'CHECKLIST':<11}{'DRAWING':<11}{'VERDICT':<10}{'SOURCE':<14}{'CONF':<8}NOTES")
    for r in reports:
        print(f"{r.zone:<6}{r.dimension:<16}{(r.existing_tolerance or '-'):<11}"
              f"{(r.resolved_tolerance or '-- NOT SET --'):<11}{r.verdict:<10}{r.source:<14}"
              f"{r.confidence:<8}{' | '.join(r.notes)}")
