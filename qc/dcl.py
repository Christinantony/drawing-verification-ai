"""Dimension checklists (DCL) against their drawings - C8.

Code finds the facts, the model judges the doubtful ones.

  code    For every row the checklist already has: find the dimension on the
          drawing, read the tolerance printed with it (or take the general
          tolerance), compare with the checklist. Rows are never added - a
          dimension you deleted from the checklist stays deleted.

  model   Looks at a sharp image of one dimension at a time - never the whole
          sheet - and reads the tolerance itself, without being told what the
          checklist or the code say. It is asked only where the code is not
          enough on its own:
            * the checklist's value differs from the drawing (before anything
              is corrected)
            * the dimension was found outside its zone, more than once, on a
              scan, or with an assumed tolerance
            * the dimension or its tolerance could not be read by the code

  decide  A wrong value is replaced only when two independent readings agree
          (the code's and the model's). A value read by the model alone is
          never used to overwrite yours; it may fill an empty cell, shaded
          "please confirm". When the readings disagree nothing is changed and
          the row is reported with both.

Cell colours in the saved copy: yellow = filled, read from the drawing;
orange = filled, please confirm; blue = your value was wrong and was replaced
(the old value is in a Word comment on the cell).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

from .model import ModelError

SYSTEM = ("You read dimensions on sharp images of small parts of engineering drawings. Answer only in JSON. "
          "Copy numbers exactly as printed; never guess a number you cannot read.")
SCHEMA = {"type": "object", "properties": {
    "seen": {"type": "string", "enum": ["tolerance", "none", "not_found", "cannot_read"]},
    "dimension": {"type": "string"}, "upper": {"type": "string"}, "lower": {"type": "string"},
    "fit": {"type": "string"}, "reason": {"type": "string"}},
    "required": ["seen", "dimension", "upper", "lower", "reason"]}
HOW = ("Read the tolerance printed with that dimension, on its own dimension line, right after it:\n"
       "- a ± value (75.4 ±0.1): upper \"+0.1\", lower \"-0.1\"\n"
       "- two limits, one above the other (0.0 above -0.2): upper \"0\", lower \"-0.2\"\n"
       "- nothing: the dimension stands alone\n"
       "Numbers of other dimensions nearby do not count. A frame drawn round the dimension, a Ø, R or * in "
       "front of it and (TYP.) after it are not tolerances.\n")
ANSWER = ("dimension = the number as printed; upper and lower = the limits with their signs (empty if there are "
          "none); fit = a fit code such as f7 or H7 if one is printed after it, else empty; reason = at most 12 words.")


# ---------------------------------------------------------------------------
# Which drawing a checklist belongs to
# ---------------------------------------------------------------------------
def find_drawing(chk: dict, sheets) -> tuple:
    """(sheet or None, how it was matched, notes). The checklist's own
    DRAWING REF № comes first - it does not depend on how the file was named;
    then the file name, with or without F-DCL / DCL in it."""
    from check_coherence import match_checklist, name_key
    notes: List[str] = []
    by_file = {}
    for s in sheets:
        by_file.setdefault(s.file, s)
    by_name = match_checklist(chk, list(by_file))
    ref = chk.get("drawing_ref") or ""
    by_ref = None
    if ref:
        key, _rev = name_key(ref)
        for s in by_file.values():
            for cand in (s.number or "", Path(s.file).stem):
                k, _ = name_key(cand)
                if k and key and (k == key or (min(len(k), len(key)) >= 6 and (k.endswith(key) or key.endswith(k)))):
                    by_ref = s
                    break
            if by_ref:
                break
    if by_ref is not None:
        if by_name and by_file[by_name] is not by_ref:
            notes.append(f"its DRAWING REF № says '{ref}' but its file name matches {by_name} - compared with "
                         f"{by_ref.number or by_ref.file}; check the checklist's header or its file name")
        return by_ref, "DRAWING REF №", notes
    if by_name:
        if ref and not by_file[by_name].ocr:    # a scan's drawing number may be misread; its file name is not
            notes.append(f"its DRAWING REF № '{ref}' matches no drawing in the folder; matched by file name")
        return by_file[by_name], "file name", notes
    return None, "", notes


def _rev(text: str) -> str:
    """'REV.00' / 'REV 0' / '00' -> '0'; 'REV. A' -> 'A'; '' if there is none."""
    t = (text or "").strip()
    m = re.search(r"REV(?:ISION)?\.?\s*[-:_.]?\s*([A-Z]|\d{1,2})\b", t, re.I) or re.fullmatch(r"([A-Z]|\d{1,2})", t, re.I)
    return (m.group(1).upper().lstrip("0") or "0") if m else ""


# ---------------------------------------------------------------------------
# The model's reading of one dimension
# ---------------------------------------------------------------------------
def _limit(text: str) -> Optional[float]:
    t = (text or "").replace("−", "-").replace("–", "-").replace(",", ".").replace(" ", "")
    m = re.search(r"([+\-]?)±?(\d*\.?\d+)", t)
    if not m:
        return None
    v = float(m.group(2))
    return -v if m.group(1) == "-" else v


def _image(ex, r, kind: str):
    """Sharp image(s) of the spot. An anchored dimension is framed in red and
    turned so its text reads left to right."""
    from PIL import Image, ImageDraw
    if kind == "spot":
        x0, y0, x1, y1 = r.spot
        ah = min(r.anchor[2] - r.anchor[0], r.anchor[3] - r.anchor[1])      # text height
        grow = max(30.0, 5 * ah)
        box = (x0 - grow, y0 - grow, x1 + grow, y1 + grow)
    else:
        z = r.zone_box
        box = (z[0] - 24, z[1] - 24, z[2] + 24, z[3] + 24)
    longer = max(box[2] - box[0], box[3] - box[1]) / 72.0
    dpi = int(max(150, min(400, 1100 / max(longer, 0.1))))
    grey, ox, oy = ex.raster.crop(box, dpi)
    if grey.size == 0:
        return []
    im = Image.fromarray(grey).convert("RGB")
    vertical = False
    if kind == "spot":
        k = dpi / 72.0
        a = r.anchor
        ImageDraw.Draw(im).rectangle([(a[0] - ox) * k - 4, (a[1] - oy) * k - 4, (a[2] - ox) * k + 4, (a[3] - oy) * k + 4],
                                     outline=(220, 0, 0), width=3)
        vertical = (a[3] - a[1]) > 1.3 * (a[2] - a[0])
        return [im.rotate(-90, expand=True) if vertical else im]
    return [im, im.rotate(-90, expand=True)]


def read_row(ex, r, client) -> dict:
    """Ask the model for the tolerance of one checklist row. Returns
    {"tol": '±0.1' | None, "none": bool, "seen": ..., "why": ..., "dimension": ...}.
    The model is not told what the checklist or the code say."""
    from dimcheck.dimension_matcher import Tolerance, nominal_value
    kind = "spot" if r.anchor else ("zone" if r.zone_box else "")
    if not kind:
        return {"seen": "nothing_to_look_at", "why": "its zone is not on this drawing's grid"}
    images = _image(ex, r, kind)
    if not images:
        return {"seen": "nothing_to_look_at", "why": "no image"}
    if kind == "spot":
        user = (f"This is a small part of an engineering drawing. One dimension is inside a red frame: "
                f"{r.matched_text or r.dimension}. " + HOW +
                "Answer: seen = tolerance, none, or cannot_read (the image is not clear); " + ANSWER)
    else:
        user = (f"These two images show the same part of an engineering drawing (zone {r.zone}); the second is "
                f"turned so that text written vertically reads normally. Find the dimension {r.dimension}. " + HOW +
                "Answer: seen = tolerance, none, not_found (this dimension is not in the image), or cannot_read; "
                + ANSWER)
    try:
        ans = client.ask(SYSTEM, user, SCHEMA, images=images, max_tokens=140)
    except ModelError as e:
        return {"seen": "error", "why": str(e)}
    seen = ans.get("seen") or "cannot_read"
    out = {"seen": seen, "why": (ans.get("reason") or "").strip()[:120], "dimension": (ans.get("dimension") or "").strip(),
           "fit": (ans.get("fit") or "").strip(), "tol": None, "none": seen == "none", "kind": kind}
    want, got = nominal_value(r.dimension), nominal_value(re.sub(r"[()\[\]|\s]", "", out["dimension"]))
    if seen in ("tolerance", "none") and want is not None and (got is None or abs(got - want) > 1e-9):
        out.update(seen="other_dimension", none=False,
                   why=f"it read '{out['dimension']}', not {r.dimension}")
        return out
    if seen == "tolerance":
        up, lo = _limit(ans.get("upper")), _limit(ans.get("lower"))
        if up is None and lo is None:
            out.update(seen="cannot_read", why="no limits given")
            return out
        if "±" in (ans.get("upper") or "") + (ans.get("lower") or "") or lo is None or up is None:
            v = abs(up if up is not None else lo)
            up, lo = v, -v
        up, lo = max(up, lo), min(up, lo)
        if max(abs(up), abs(lo)) >= 5:
            out.update(seen="cannot_read", why="the limits it gave are too large to be a tolerance")
            return out
        tol = Tolerance("symmetric" if abs(up + lo) < 1e-9 and up > 0 else "limits", up, lo, "")
        out["tol"] = tol.format()
        out["limits"] = (up, lo)
    return out


def _supported(ex, r, reading: dict) -> bool:
    """Are the figures the model read written in the sheet's own text at that
    spot? (A reading that is not in the text may be a number from somewhere
    else, or made up.)"""
    from dimcheck.dimension_matcher import NUM_RE
    if reading.get("tol") is None:
        return False
    if r.anchor:
        ah = min(r.anchor[2] - r.anchor[0], r.anchor[3] - r.anchor[1])
        d = max(30.0, 5 * ah)
        x0, y0, x1, y1 = r.spot[0] - d, r.spot[1] - d, r.spot[2] + d, r.spot[3] + d
    elif r.zone_box:
        x0, y0, x1, y1 = (r.zone_box[0] - 24, r.zone_box[1] - 24, r.zone_box[2] + 24, r.zone_box[3] + 24)
    else:
        return False
    words = list(ex.layout.tokens) + [w for ws in getattr(ex, "reread", {}).values() for w in ws]
    near = set()
    for w in words:
        if x0 <= w.xc <= x1 and y0 <= w.yc <= y1 and NUM_RE.match(w.text):
            try:
                near.add(round(abs(float(re.sub(r"^[+\-±]", "", w.text))), 6))
            except ValueError:
                pass
    return all(abs(v) < 1e-9 or round(abs(v), 6) in near for v in reading["limits"])


def _general(ex, r, reading) -> tuple:
    """The general tolerance for a dimension with no tolerance of its own."""
    from dimcheck.dimension_matcher import printed_decimals
    text = r.matched_text or reading.get("dimension") or r.dimension
    text = re.sub(r"[()\[\]|\s]", "", text)
    if text.endswith("°"):
        return ex.general.angle, "general_table"
    d = printed_decimals(text)
    if d is None:
        return ex.general.one_decimal, "assumed"
    return ex.general.lookup_by_decimals(d), "general_table"


def needs_look(r) -> str:
    """Why the model should look at this row ('' = the code is enough)."""
    if r.verdict == "MISMATCH":
        return "the checklist differs from the drawing"
    if r.verdict == "to fill":
        if r.source == "assumed":
            return "the tolerance is assumed"
        if r.confidence != "high":
            return "found outside its zone, more than once, or re-read"
        if r.ocr:
            return "scanned drawing"
        return ""
    if r.verdict == "not set" or (r.verdict == "kept" and not r.resolved_tolerance):
        return "not read by the code" if (r.anchor or r.zone_box) else ""
    return ""


ORDER = {"MISMATCH": 0, "not set": 1, "kept": 1, "to fill": 2}


def settle(ex, r, m: dict, mode: str = "confirmed") -> None:
    """Combine the code's reading with the model's (see the module doc)."""
    from dimcheck.pipeline import FILL_CONFIRMED, FILL_TO_CONFIRM, same_tolerance
    code, src, K = r.resolved_tolerance, r.source, r.existing_tolerance
    seen = m.get("seen")
    if seen in ("tolerance", "none"):
        if seen == "none":
            mt, msrc = _general(ex, r, m)
            said = "no tolerance printed with it" + (f", so the general tolerance {mt} applies" if mt else
                                                     ", and no general tolerance for it was read")
            backed = True
        else:
            mt, msrc = m["tol"], "explicit"
            backed = _supported(ex, r, m)
            said = f"{mt} printed with it" + ("" if backed else " (these figures are not in the sheet's "
                                              + ("OCR text" if r.ocr else "text") + " at that spot)")
        r.judged = f"On the image the model reads {said}."
    else:
        mt, msrc, backed = None, "", False
        r.judged = {"not_found": "The model did not find this dimension on the image either.",
                    "cannot_read": f"The model could not read it on the image ({m.get('why') or 'not clear'}).",
                    "other_dimension": f"The model's reading was not used: {m.get('why')}.",
                    "error": f"The model was not asked: {m.get('why')}.",
                    "nothing_to_look_at": f"Nothing to show the model: {m.get('why')}."}.get(seen, "")
    if r.judged:
        r.notes.append(r.judged)
    if mt and not backed and not r.ocr:
        mt = None       # a PDF's own text is exact: figures that are not in it were not read from the drawing
    agree = bool(code and mt and same_tolerance(code, mt))

    if r.verdict == "MISMATCH":
        if agree:
            r.confidence = "high"
            if mode != "never":
                r.action = "correct"
            return
        if mt and same_tolerance(K, mt):
            r.verdict, r.confidence = "disputed", "medium"
            r.notes.insert(0, f"The code read {code} ({src}) but the model reads {mt}, the same as the checklist. "
                              "Not changed - check this row.")
            return
        if mode == "always":
            r.action = "correct"
        r.notes.append("Not confirmed by the model, so the checklist's value was not changed."
                       if mode != "always" else "Corrected on the code's reading alone (setting: always).")
        return

    if r.verdict == "kept":                      # the code could not read the drawing
        if mt and same_tolerance(K, mt):
            r.verdict, r.resolved_tolerance, r.source, r.confidence = "match", mt, "model", "medium"
        elif mt and same_tolerance(K, mt) is False:
            r.verdict, r.resolved_tolerance, r.source, r.confidence = "disputed", mt, "model", "medium"
            r.notes.insert(0, f"Checklist says {K}; the model reads {mt} on the image (the code could not read "
                              "it). Not changed - check this row.")
        return

    if r.verdict == "to fill":
        if agree:
            r.confidence = "high"
            r.shade = FILL_TO_CONFIRM if src == "assumed" else FILL_CONFIRMED
        elif mt and backed and msrc == "explicit" and src in ("general_table", "assumed"):
            # the code saw no tolerance beside it; the model sees one and its figures are in the text
            r.notes.append(f"The code found no tolerance beside it ({code} from the general table); "
                           f"the model's reading {mt} is used - confirm.")
            r.resolved_tolerance, r.source, r.confidence, r.shade = mt, "model", "medium", FILL_TO_CONFIRM
        elif mt:
            r.notes.insert(0, f"Two readings disagree: the code {code} ({src}), the model {mt}. Left empty - fill by hand.")
            r.resolved_tolerance, r.verdict, r.source = None, "not set", "unresolved"
        else:
            r.shade = FILL_TO_CONFIRM
        return

    if r.verdict == "not set":
        if mt and (backed or (r.ocr and msrc == "explicit")):
            r.resolved_tolerance, r.source, r.confidence = mt, "model", "medium" if backed else "low"
            r.verdict, r.shade = "to fill", FILL_TO_CONFIRM
            r.notes.append("Filled from the model's reading of the image - confirm."
                           + ("" if backed else " The scan's text does not hold these figures."))


def judge_rows(ex, client, cfg, log, label: str, budget: int) -> int:
    """Second look by the model on the rows that need one. Returns how many
    rows were looked at."""
    mode = (cfg.get("checklists") or {}).get("correct", "confirmed")
    todo = sorted([r for r in ex.reports if needs_look(r)], key=lambda r: ORDER.get(r.verdict, 3))
    n = 0
    for r in todo:
        if n >= budget:
            r.notes.append("Not looked at by the model (the limit of looks per run was reached).")
            continue
        m = read_row(ex, r, client)
        if m.get("seen") != "error":
            n += 1
        settle(ex, r, m, mode)
    if n:
        log(f"    {label}: the model looked at {n} row(s) - "
            f"{sum(r.action == 'correct' for r in ex.reports)} wrong value(s) confirmed, "
            f"{sum(r.verdict == 'disputed' for r in ex.reports)} disputed")
    return n


# ---------------------------------------------------------------------------
def run(docs, sheets, out_dir: Path, cfg, client=None, use_model: bool = False, log=print):
    """Every dimension checklist in the folder against its drawing.
    Returns (results for the report, findings)."""
    from check_coherence import read_checklist
    from dimcheck.pipeline import examine, write_back
    from .checks import Finding
    opts = cfg.get("checklists") or {}
    mode = opts.get("correct", "confirmed")
    budget = int(opts.get("looks_max", 60))
    results, findings = [], []
    for d in docs:
        chk = read_checklist(d)
        if chk is None:
            continue
        s, how, notes = find_drawing(chk, sheets)
        res = {"file": d.name, "rows": chk["rows"], "drawing": None, "matched_by": how, "details": []}
        results.append(res)
        if s is None:
            findings.append(Finding("C8", "look", "fail", f"Checklist {d.name}: no drawing in this folder matches its "
                                    "DRAWING REF № or its file name."))
            continue
        res["drawing"] = s.number
        for note in notes:
            findings.append(Finding("C8", "look", "fail", f"Checklist {d.name}: {note}.", s))
        ref_rev, drw_rev = _rev(chk.get("drawing_ref") or ""), _rev(str(s.record["title_block"].get("revision") or ""))
        if not drw_rev:
            drw_rev = _rev(s.file)
        if ref_rev and drw_rev and ref_rev != drw_rev:
            findings.append(Finding("C8", cfg["severity"]["C8"], "fail",
                                    f"Checklist {d.name} is written for revision {ref_rev} "
                                    f"(DRAWING REF № '{chk['drawing_ref']}'); the drawing is revision {drw_rev}.", s,
                                    chk["drawing_ref"]))
        copy = out_dir / "checklists" / (Path(d.name).stem + "_completed.docx")
        copy.parent.mkdir(parents=True, exist_ok=True)
        try:
            ex = examine(s.path, str(d), page_number=max(0, getattr(s, "page", 1) - 1))
            for note in ex.notes:
                log(f"    {d.name}: {note}")
            looks = 0
            if use_model and client is not None:
                looks = judge_rows(ex, client, cfg, log, d.name, budget)
                budget -= looks
            elif mode == "always":
                for r in ex.reports:
                    if r.verdict == "MISMATCH" and r.confidence == "high":
                        r.action = "correct"
            rows = write_back(ex, str(copy), mark_filled=True)
        except Exception as e:
            findings.append(Finding("C8", "look", "check", f"Checklist {d.name} could not be compared: {e}", s))
            continue
        changed = any(r.verdict in ("filled", "corrected") for r in rows)
        res.update(match=sum(r.verdict == "match" for r in rows),
                   mismatch=sum(r.verdict in ("MISMATCH", "disputed") for r in rows),
                   corrected=sum(r.verdict == "corrected" for r in rows),
                   filled=sum(r.verdict == "filled" for r in rows),
                   confirm=sum(r.verdict == "filled" and r.shade and r.shade != "FFF2CC" for r in rows),
                   empty=sum(r.verdict == "not set" for r in rows),
                   unverified=sum(r.verdict == "kept" for r in rows), looks=looks,
                   copy=str(copy.relative_to(out_dir)) if changed else None)
        if not changed and copy.exists():
            copy.unlink()
        for r in rows:
            where = f"Checklist {d.name}, zone {r.zone} dimension {r.dimension}"
            note = " ".join(x for x in r.notes if x)
            f = None
            if r.verdict == "corrected":
                f = Finding("C8", cfg["severity"]["C8"], "fail",
                            f"{where}: checklist says {r.existing_tolerance}, drawing says {r.resolved_tolerance} "
                            f"({r.source}; confirmed on the image by the model). Corrected in the completed copy "
                            "(blue cell).", s, r.dimension, f"zone {r.zone}", r.spot)
                f.history.append("confirmed on the image by the model")
            elif r.verdict == "MISMATCH":
                f = Finding("C8", cfg["severity"]["C8"], "fail",
                            f"{where}: checklist says {r.existing_tolerance}, drawing says {r.resolved_tolerance} "
                            f"({r.source}). Not changed. {r.judged}".strip(), s, r.dimension, f"zone {r.zone}", r.spot)
            elif r.verdict == "disputed":
                f = Finding("C8", "look", "check", f"{where}: {note}", s, r.dimension, f"zone {r.zone}", r.spot)
            elif r.verdict == "not set":
                f = Finding("C8", "look", "check", f"{where}: tolerance not found on the drawing; fill by hand. {note}",
                            s, r.dimension, f"zone {r.zone}", r.spot)
            elif r.verdict == "kept" and not r.resolved_tolerance and r.judged:
                f = Finding("C8", "look", "check", f"{where}: the checklist's {r.existing_tolerance} could not be "
                            f"compared with the drawing. {note}", s, r.dimension, f"zone {r.zone}", r.spot)
            if f is not None:
                findings.append(f)
            if r.where == "elsewhere" and r.zone_box and r.found_zone and r.verdict in ("match", "filled", "corrected"):
                findings.append(Finding("C8", "look", "fail",
                                        f"{where}: this dimension is in zone {r.found_zone} on the drawing, not "
                                        f"{r.zone}. The zone on the checklist was not changed.", s, r.dimension,
                                        f"zone {r.found_zone}", r.spot))
            if r.verdict != "match" or r.where in ("near", "elsewhere"):
                res["details"].append({
                    "zone": r.zone, "dimension": r.dimension, "was": r.existing_tolerance,
                    "now": r.resolved_tolerance or "", "verdict": r.verdict, "shade": r.shade or "",
                    "source": r.source, "note": note})
    return results, findings
