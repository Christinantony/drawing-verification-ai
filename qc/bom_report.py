"""The BOM check report.

bom_report.html    open in any browser: what must be fixed, what to look at,
                   what the two agree on, and what was left out and why
bom_findings.csv   one row per item, with an empty 'your_verdict' column
bom_findings.json  the same, for tools
"""
from __future__ import annotations

import csv
import html
import json
from pathlib import Path

CSV_HEADER = ["id", "group", "check", "check_name", "where", "document_text", "cad_text", "finding", "found_by",
              "history", "your_verdict (real / false / dont care)", "your_comment"]

SECTIONS = [("must", "Must fix"), ("look", "Please look"), ("check", "Check by hand")]


def write(out_dir: Path, run: dict, result: dict, summary: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    findings = result["findings"]
    order = {"must": 0, "look": 1, "check": 2}
    items = sorted((f for f in findings if f.group), key=lambda f: (order[f.group], f.code, f.where))
    dropped = [f for f in findings if f.status == "dropped"]
    for i, f in enumerate(items + dropped, 1):
        f.id = f"B{i:03d}"

    with open(out_dir / "bom_findings.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(CSV_HEADER)
        for f in items + dropped:
            w.writerow([f.id, f.group or f.status, f.code, f.name, f.where, f.doc_text, f.cad_text, f.message, f.by,
                        " | ".join(f.history), "", ""])
    (out_dir / "bom_findings.json").write_text(json.dumps({
        "run": run, "summary": summary,
        "findings": [{"id": f.id, "group": f.group or f.status, "check": f.code, "name": f.name, "where": f.where,
                      "document": f.doc_text, "cad": f.cad_text, "finding": f.message, "found_by": f.by}
                     for f in items + dropped],
        "pairs": [{"drawing": p.cad.ref_text, "document_row": p.doc.sl, "cad": p.cad.part_number,
                   "paired_by": p.basis, "verdicts": p.verdicts} for p in result["pairs"]]},
        indent=1), encoding="utf-8")

    e = html.escape
    counts = {k: sum(1 for f in items if f.group == k) for k, _ in SECTIONS}
    pairs = result["pairs"]
    same = [p for p in pairs if p.verdicts.get("material") == "same"]
    h = [f"""<!doctype html><html><head><meta charset="utf-8"><title>BOM check report</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;margin:24px auto;max-width:1000px;color:#222;line-height:1.45}}
h1{{font-size:22px}} h2{{font-size:18px;margin-top:32px;border-bottom:1px solid #ccc;padding-bottom:4px}}
.card{{border:1px solid #ddd;border-radius:8px;padding:10px 12px;margin:10px 0}}
.must{{border-left:5px solid #c0392b}} .look{{border-left:5px solid #d68910}} .check{{border-left:5px solid #2471a3}}
.meta{{color:#666;font-size:13px}} .id{{font-weight:600}}
table{{border-collapse:collapse;font-size:13px;width:100%}} td,th{{border:1px solid #ddd;padding:4px 6px;vertical-align:top;text-align:left}}
.pill{{display:inline-block;border-radius:10px;padding:1px 8px;font-size:12px;background:#eee;margin-left:6px}}
.side{{font-size:13px;margin-top:4px}} .side b{{display:inline-block;min-width:78px;color:#555}}
</style></head><body>
<h1>BOM check report</h1>
<p class="meta">{e(run['document'])} &nbsp;against&nbsp; {e(run['export'])} &middot; {run['started']} &middot;
model: {e(run['model'])}{(' &middot; ' + e(run['speed'])) if run.get('speed') else ''} &middot; {run['seconds']} s</p>
<p><b>{counts['must']}</b> must fix &middot; <b>{counts['look']}</b> please look &middot; <b>{counts['check']}</b> check by hand
&middot; {len(pairs)} item(s) paired, {len(same)} with the same material on both sides
&middot; {len(dropped)} left out by the model (listed below)</p>"""]
    if summary:
        h.append(f"<div class='card'><b>Review summary</b> <span class='pill'>written by the model</span><p>{e(summary)}</p></div>")
    if run.get("no_model"):
        h.append("<div class='card check'>Run without the model: only the facts found by the code are reported. "
                 "Materials, coatings and names were paired but not compared.</div>")
    for key, title in SECTIONS:
        group = [f for f in items if f.group == key]
        if not group:
            continue
        h.append(f"<h2>{title} ({len(group)})</h2>")
        for f in group:
            h.append(f"<div class='card {key}'><span class='id'>{f.id}</span> <span class='pill'>{e(f.name)}</span>"
                     f"<span class='pill'>{'judged by the model' if f.by == 'model' else 'found by the code'}</span>"
                     f"<div>{e(f.message)}</div>"
                     + (f"<div class='side'><b>Document</b> {e(f.doc_text)}</div>" if f.doc_text else "")
                     + (f"<div class='side'><b>CAD</b> {e(f.cad_text)}</div>" if f.cad_text else "")
                     + f"<div class='meta'>{e(f.where)}</div></div>")

    h.append(f"<h2>Paired items ({len(pairs)})</h2><table><tr><th>Drawing</th><th>Document row</th><th>CAD</th>"
             "<th>Qty doc / CAD</th><th>Paired by</th><th>Material</th></tr>")
    for p in sorted(pairs, key=lambda p: p.doc.sl):
        h.append(f"<tr><td>{e(p.cad.ref_text)}</td><td>{p.doc.sl}. {e(p.doc.text(['description', 'type', 'standard']))}</td>"
                 f"<td>{e(p.cad.part_number)}<br><span class='meta'>{e(p.cad.prop(run['material_props']))}</span></td>"
                 f"<td>{e(p.doc.cells.get('qty', ''))} / {p.cad.qty}</td><td>{e(p.basis)}</td>"
                 f"<td>{e(p.verdicts.get('material', 'not judged'))}</td></tr>")
    h.append("</table>")
    if dropped:
        h.append(f"<h2>Left out by the model ({len(dropped)})</h2><p class='meta'>Not reported, with the reason. "
                 "Nothing is removed silently.</p><table><tr><th>Id</th><th>Item</th><th>Reason</th></tr>")
        for f in dropped:
            h.append(f"<tr><td>{f.id}</td><td>{e(f.message)}</td><td>{e(' | '.join(f.history))}</td></tr>")
        h.append("</table>")
    h.append("</body></html>")
    path = out_dir / "bom_report.html"
    path.write_text("\n".join(h), encoding="utf-8")
    return path
