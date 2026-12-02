"""Model judgement for the BOM document check, under qc/bom_policy.md.

Five kinds of short question:

    match        several rows share one drawing: which document row is which CAD item?
    pairs        is the material / coating / name of a pair the same or not?
    leftovers    a document row with no CAD part: consumable, or a part missing from the model?
    placeholders which CAD property values were never filled in?
    summary      the review summary

Guardrails are in code and are generic, not BOM rules:
  * an answer about a row that was not asked about is ignored
  * a difference must quote words that are really in the text shown, on at
    least one side; a quote that is not there drops that difference
  * a question the model cannot answer is asked again in halves; what stays
    unanswered is listed for the engineer as 'check by hand', never dropped
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import List

from .bom import Finding, Pair, cad_text, norm
from .model import ModelError

SYSTEM = ("You check a bill-of-materials document against the BOM exported from the CAD model. You see only "
          "text taken from the two. Follow the policy exactly. Answer only in the JSON format asked for. "
          "Copy quoted words exactly as shown.\n\nPOLICY\n")

DOC_FIELDS = {"material": ["description", "type", "standard"], "coating": ["description", "coating"],
              "name": ["description"]}
CODES = {"material": "G4", "coating": "G5", "name": "G7"}


def load_policy(path) -> str:
    p = Path(path) if path else Path(__file__).with_name("bom_policy.md")
    return p.read_text(encoding="utf-8")


def _flat(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", norm(s).lower()).strip()


def quoted(quote: str, text: str) -> bool:
    """Is the quote really in the text? Case, punctuation and spacing are ignored."""
    q = _flat(quote)
    return bool(q) and q in _flat(text)


def _in_halves(items, size, ask, log, what) -> list:
    """ask(batch) for every batch; a batch the model cannot answer is halved
    and asked again. Returns the single items that still got no answer."""
    todo = [items[i:i + size] for i in range(0, len(items), size)]
    lost = []
    while todo:
        b = todo.pop(0)
        try:
            ask(b)
        except ModelError as e:
            if len(b) > 1:
                h = len(b) // 2
                todo[:0] = [b[:h], b[h:]]
            else:
                log(f"    {what}: one item not judged ({e})")
                lost += b
    return lost


# ---------------------------------------------------------------------------
def match_groups(result, client, system, cfg, log) -> None:
    """Several document rows and several CAD items under one drawing
    reference (the screws and consumables of an assembly): the model says
    which belongs to which. One-to-one, indexes checked."""
    for g in result["groups"]:
        if client.name == "none":
            continue
        docs, cads = g["doc"], g["cad"]
        lines = [f"Drawing {g['ref']}", "DOCUMENT ROWS"]
        lines += [f"{i + 1}. {d.text(['description', 'type', 'standard', 'qty'])}" for i, d in enumerate(docs)]
        lines += ["CAD ITEMS"] + [f"{chr(65 + i)}. {cad_text(c, 'material', cfg)}; quantity {c.qty}"
                                  for i, c in enumerate(cads[:26])]
        schema = {"type": "object", "properties": {"matches": {"type": "array", "items": {
            "type": "object", "properties": {"cad": {"type": "string"}, "row": {"type": "integer"}},
            "required": ["cad", "row"]}}}, "required": ["matches"]}
        user = ("These document rows and CAD items belong to the same drawing. For each CAD item give the number of "
                "the document row that is the same kind of item, or 0 if none is. A row can be used once. "
                "Match by what the item is; sizes may differ.\n" + "\n".join(lines))
        try:
            ans = client.ask(system, user, schema, max_tokens=60 + 20 * len(cads))
        except ModelError as e:
            log(f"    pairing under {g['ref']} not done: {e}")
            continue
        g["answered"] = True
        used = set()
        for m in ans.get("matches", []):
            k = ord(str(m.get("cad", " "))[:1].upper() or " ") - 65
            r = m.get("row", 0) - 1
            if not 0 <= k < len(cads) or not 0 <= r < len(docs) or r in used:
                continue
            c, d = cads[k], docs[r]
            if c not in result["cad_left"] or d not in result["doc_left"]:
                continue
            used.add(r)
            result["pairs"].append(Pair(d, c, "paired by the model (same drawing)"))
            result["cad_left"].remove(c)
            result["doc_left"].remove(d)


def judge_pairs(pairs: List[Pair], what: str, client, system, cfg, log) -> List[Finding]:
    """same / different / unsure for one aspect of each pair."""
    out: List[Finding] = []
    if not pairs:
        return out
    if client.name == "none":
        for p in pairs:
            p.verdicts[what] = "not judged"
        return out
    schema = {"type": "object", "properties": {"pairs": {"type": "array", "items": {
        "type": "object", "properties": {
            "n": {"type": "integer"}, "verdict": {"type": "string", "enum": ["same", "different", "unsure"]},
            "differences": {"type": "array", "items": {"type": "object", "properties": {
                "document": {"type": "string"}, "cad": {"type": "string"}, "problem": {"type": "string"},
                "severity": {"type": "string", "enum": ["must", "look"]}},
                "required": ["document", "cad", "problem", "severity"]}}},
        "required": ["n", "verdict", "differences"]}}}, "required": ["pairs"]}

    def texts(p):
        return p.doc.text(DOC_FIELDS[what]), cad_text(p.cad, what, cfg)

    def ask(batch):
        lines = []
        for i, p in enumerate(batch):
            d, c = texts(p)
            lines += [f"{i + 1}. [{p.cad.ref_text or p.cad.part_number}]", f"DOCUMENT: {d}", f"CAD: {c}"]
        user = (f"Each numbered pair is one item: its row in the BOM document and its entry in CAD. Compare the "
                f"{what} only. verdict: same, different or unsure. For every real difference copy the words from "
                f"each side (leave a side empty if it says nothing), give the problem and the severity. "
                f"No differences when same.\n" + "\n".join(lines))
        ans = client.ask(system, user, schema, max_tokens=80 + 110 * len(batch))
        got = {}
        for a in ans.get("pairs", []):
            k = a.get("n", 0) - 1
            if 0 <= k < len(batch):
                got.setdefault(k, a)
        if len(got) < len(batch):              # nothing is applied until every pair has an answer
            raise ModelError("the model skipped a pair")
        for k, a in sorted(got.items()):
            p = batch[k]
            d, c = texts(p)
            where = f"{p.cad.ref_text or p.cad.part_number} ({p.doc.where})"
            verdict = a.get("verdict")
            if verdict == "same":
                p.verdicts[what] = "same"
                continue
            if verdict == "unsure":
                p.verdicts[what] = "unsure"
                out.append(Finding(CODES[what], "look", "check", f"{where}: the model is unsure whether the {what} "
                                   f"is the same on both sides.", where, d, c, "model"))
                continue
            kept = 0
            for x in a.get("differences") or []:
                dq, cq = norm(x.get("document")), norm(x.get("cad"))
                ok = (dq or cq) and (not dq or quoted(dq, d)) and (not cq or quoted(cq, c))
                if not ok:
                    log(f"    {where}: a difference was dropped, its quote is not in the text shown "
                        f"('{dq[:40]}' / '{cq[:40]}')")
                    continue
                kept += 1
                sides = "; ".join(s for s in (f"document: \"{dq}\"" if dq else "document says nothing",
                                              f"CAD: \"{cq}\"" if cq else "CAD says nothing"))
                out.append(Finding(CODES[what], x.get("severity") if x.get("severity") in ("must", "look") else "look",
                                   "fail", f"{where}: {norm(x.get('problem'))} ({sides})", where, d, c, "model",
                                   [f"model: different - {norm(x.get('problem'))}"]))
            p.verdicts[what] = "different"
            if not kept:
                out.append(Finding(CODES[what], "look", "check", f"{where}: the model says the {what} differs but "
                                   f"quoted nothing that is in the text; compare by hand.", where, d, c, "model"))

    for p in _in_halves(pairs, cfg["bom"]["pairs_per_question"], ask, log, f"{what} comparison"):
        d, c = texts(p)
        p.verdicts[what] = "not judged"
        where = f"{p.cad.ref_text or p.cad.part_number} ({p.doc.where})"
        out.append(Finding(CODES[what], "look", "check", f"{where}: the {what} was not judged by the model; "
                           f"compare by hand.", where, d, c))
    return out


def judge_leftovers(rows, client, system, log) -> List[Finding]:
    """Document rows with no CAD part: a consumable (correct, listed as not
    reported), a discrete part that may be missing from the model, or unsure."""
    out: List[Finding] = []
    fields = ["description", "type", "qty"]
    if client.name == "none":
        return [Finding("G3", "look", "check", f"Materials row {r.sl} ({r.cells.get('description', '')}) has no CAD "
                        f"part; not judged (no model).", r.where, r.text(fields)) for r in rows]
    schema = {"type": "object", "properties": {"rows": {"type": "array", "items": {
        "type": "object", "properties": {
            "n": {"type": "integer"}, "kind": {"type": "string", "enum": ["consumable", "part", "unsure"]},
            "reason": {"type": "string"}}, "required": ["n", "kind", "reason"]}}}, "required": ["rows"]}

    def ask(batch):
        lines = "\n".join(f"{i + 1}. {r.text(fields)}" for i, r in enumerate(batch))
        user = ("These rows of the BOM document have no part in the CAD assembly. For each: is it a consumable or "
                "bulk material that is normally not modelled, a discrete part that should be in the model, or "
                "unsure? Reason in at most 12 words.\n" + lines)
        ans = client.ask(system, user, schema, max_tokens=60 + 40 * len(batch))
        got = {}
        for a in ans.get("rows", []):
            k = a.get("n", 0) - 1
            if 0 <= k < len(batch):
                got.setdefault(k, a)
        if len(got) < len(batch):
            raise ModelError("the model skipped a row")
        for k, a in sorted(got.items()):
            r = batch[k]
            why = norm(a.get("reason"))
            base = f"Materials row {r.sl} ({r.cells.get('description', '')}, {r.cells.get('qty', '')})"
            if a.get("kind") == "consumable":
                out.append(Finding("G3", "look", "dropped", f"{base} has no CAD part: consumable, not modelled.",
                                   r.where, r.text(fields), by="model", history=[f"model: consumable - {why}"]))
            elif a.get("kind") == "part":
                out.append(Finding("G3", "look", "fail", f"{base} has no CAD part and looks like a discrete item: "
                                   f"{why}", r.where, r.text(fields), by="model", history=[f"model: part - {why}"]))
            else:
                out.append(Finding("G3", "look", "check", f"{base} has no CAD part; the model is unsure whether it "
                                   f"should be modelled.", r.where, r.text(fields), by="model"))

    for r in _in_halves(list(rows), 8, ask, log, "document rows with no CAD part"):
        out.append(Finding("G3", "look", "check", f"Materials row {r.sl} ({r.cells.get('description', '')}) has no "
                           f"CAD part; not judged by the model.", r.where, r.text(fields)))
    return out


def judge_placeholders(items, client, system, log) -> List[Finding]:
    """CAD property values that were never filled in. The value quoted must
    be the value of that property on that item."""
    out: List[Finding] = []
    items = [it for it in items if it.kind.lower() != "fastener" and it.props]
    if client.name == "none" or not items:
        return out
    schema = {"type": "object", "properties": {"placeholders": {"type": "array", "items": {
        "type": "object", "properties": {"n": {"type": "integer"}, "property": {"type": "string"},
                                         "value": {"type": "string"}, "problem": {"type": "string"}},
        "required": ["n", "property", "value", "problem"]}}}, "required": ["placeholders"]}

    def ask(batch):
        lines = []
        for i, it in enumerate(batch):
            lines.append(f"{i + 1}. {it.part_number}: " + " | ".join(f"{k} = {v[:60]}" for k, v in it.props.items()))
        user = ("Each line is one CAD item with its custom properties. List only the values that are placeholders "
                "or were never filled in (policy rule 11). Copy the property name and the value exactly. "
                "Problem in at most 12 words. Empty list if all are real values.\n" + "\n".join(lines))
        ans = client.ask(system, user, schema, max_tokens=80 + 45 * len(batch))
        seen = set()
        for a in ans.get("placeholders", []):
            k = a.get("n", 0) - 1
            if not 0 <= k < len(batch):
                continue
            it = batch[k]
            low = {p.lower(): (p, v) for p, v in it.props.items()}
            hit = low.get(norm(a.get("property")).lower())
            if not hit or norm(a.get("value")).lower() != norm(hit[1]).lower() or (k, hit[0]) in seen:
                continue                       # not a property of this item, or not its value
            seen.add((k, hit[0]))
            out.append(Finding("G8", "look", "fail", f"{it.part_number}: property '{hit[0]}' is '{hit[1]}' - "
                               f"{norm(a.get('problem'))}", it.where, cad_text=f"{hit[0]} = {hit[1]}", by="model",
                               history=[f"model: placeholder - {norm(a.get('problem'))}"]))

    for it in _in_halves(items, 5, ask, log, "placeholder check"):
        out.append(Finding("G8", "look", "check", f"{it.part_number}: properties not checked for placeholders by the "
                           f"model.", it.where))
    return out


def draft_summary(findings, client, system, log) -> str:
    rep = [f for f in findings if f.group]
    if not rep or client.name == "none":
        return ""
    lines = "\n".join(f"- [{f.group}] {f.message[:170]}" for f in rep[:60])
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}
    user = ("Write the review summary for the engineer who keeps the BOM document and the CAD model in step. "
            "At most 110 words, most important first, plain English, no headings and no list. Name only items "
            "that are in the findings.\n\nFindings:\n" + lines)
    try:
        return norm(client.ask(system, user, schema, max_tokens=320).get("summary"))
    except ModelError as e:
        log(f"    summary not drafted: {e}")
        return ""


def judge(result, cad, client, cfg, log, policy=None) -> str:
    """All the model steps, in order. Returns the summary text."""
    from .bom import settle
    system = SYSTEM + (policy if policy is not None else load_policy(cfg["bom"].get("policy_file")))
    f = result["findings"]
    if result["groups"]:
        log(f"    pairing rows that share a drawing ({len(result['groups'])} drawing(s))")
        match_groups(result, client, system, cfg, log)
    settle(result, cfg)
    log(f"    {len(result['pairs'])} pair(s): material")
    f += judge_pairs(result["pairs"], "material", client, system, cfg, log)
    if result["coat_pairs"]:
        log(f"    {len(result['coat_pairs'])} pair(s): coating")
        f += judge_pairs(result["coat_pairs"], "coating", client, system, cfg, log)
    if result["name_pairs"]:
        log(f"    {len(result['name_pairs'])} pair(s): name")
        f += judge_pairs(result["name_pairs"], "name", client, system, cfg, log)
    if result["doc_left"]:
        log(f"    {len(result['doc_left'])} document row(s) with no CAD part")
        f += judge_leftovers(result["doc_left"], client, system, log)
    log("    placeholder values in CAD properties")
    f += judge_placeholders(cad["tree"][:1] + cad["parts"], client, system, log)
    return draft_summary(f, client, system, log)
