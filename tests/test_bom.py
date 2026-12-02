"""BOM document check: planted disagreements between a made-up Word BOM and a
made-up CAD export; the model steps with a fake model; the guardrails."""
import csv
import json
import re

import pytest

from make_bom_set import make_bom_set
from qc import bom, bom_judge, config
from qc.__main__ import main
from qc.model import ModelError, NoModel


@pytest.fixture(scope="module")
def bomset(tmp_path_factory):
    folder = tmp_path_factory.mktemp("bomset")
    doc_path, xls_path = make_bom_set(folder)
    return doc_path, xls_path


def _load(bomset):
    cfg = config.load(None)
    doc = bom.read_word_bom(bomset[0], cfg)
    cad = bom.read_export(bomset[1], cfg)
    result = bom.compare(doc, cad, cfg)
    result["findings"] += bom.property_name_facts(cad, cfg)
    return cfg, doc, cad, result


def _codes(findings, group=None):
    return sorted({f.code for f in findings if (f.group == group if group else f.group)})


class BomModel:
    """Answers each kind of question the way a careful reader would, and
    records the prompts."""
    name = "fake"
    vision = False

    def __init__(self):
        self.asked, self.calls = [], 0

    def ask(self, system, user, schema, images=None, max_tokens=300):
        self.calls += 1
        self.asked.append((system, user))
        kind = list(schema["properties"])[0]
        if kind == "matches":
            rows = re.findall(r"^(\d+)\. (.*)$", user, re.M)
            screw = next((int(n) for n, t in rows if "Screw" in t), 0)
            return {"matches": [{"cad": "A", "row": screw}, {"cad": "Z", "row": 1}, {"cad": "A", "row": 99}]}
        if kind == "pairs":
            out = []
            for n, d, c in re.findall(r"^(\d+)\. \[.*\]\nDOCUMENT: (.*)\nCAD: (.*)$", user, re.M):
                diffs = []
                for a, b in (("FOAM AB-20", "FOAM AB-13"), ("M3 x 6", "M3 x 8")):
                    if a in d and b in c:
                        diffs.append({"document": a, "cad": b, "problem": f"document says {a}, CAD says {b}",
                                      "severity": "must"})
                if "XXXX" in c:
                    diffs.append({"document": "", "cad": "XXXX", "problem": "CAD name is a placeholder",
                                  "severity": "must"})
                out.append({"n": int(n), "verdict": "different" if diffs else "same", "differences": diffs})
            return {"pairs": out + [{"n": 77, "verdict": "different", "differences": []}]}
        if kind == "rows":
            out = []
            for n, t in re.findall(r"^(\d+)\. (.*)$", user, re.M):
                part = "Vent Cap" in t
                out.append({"n": int(n), "kind": "part" if part else "consumable",
                            "reason": "a discrete cap" if part else "bulk material"})
            return {"rows": out}
        if kind == "placeholders":
            out = []
            for n, t in re.findall(r"^(\d+)\. (.*)$", user, re.M):
                if "Weight = XX g" in t:
                    out.append({"n": int(n), "property": "Weight", "value": "XX g", "problem": "no number"})
                out.append({"n": int(n), "property": "Colour", "value": "TBD", "problem": "not a property here"})
                out.append({"n": int(n), "property": "Material", "value": "UNOBTAINIUM", "problem": "wrong value"})
            return {"placeholders": out}
        return {"summary": "The absorber material and the screw length differ; the spacer quantity is wrong."}

    def speed(self):
        return {"calls": self.calls}


# ---------------------------------------------------------------------------
def test_tables_and_export_are_read(bomset):
    cfg, doc, cad, _ = _load(bomset)
    assert [len(doc[k]) for k in ("materials", "outsourcing", "coatings")] == [11, 4, 2]
    assert doc["materials"][3].count == 3 and doc["materials"][7].count is None       # '3 Nos' / '5 g'
    assert doc["materials"][0].cells["standard"] == "AA 6082/ H30"                    # header with a line break
    parts = {p.part_number: p for p in cad["parts"]}
    assert len(parts) == 9 and parts["XY-100-05 REV. 00"].qty == 2
    assert parts["XY-100-02 REV. 00"].ref_text == "XY-100-02"
    assert parts["7700-1234-000"].ref_text == "XY-100-09"            # bought-out part: its assembly's drawing
    assert parts["IS 7483 - M3 x 8 - Z -- 8N"].ref_text == "XY-100-01"


def test_rows_are_paired_and_exact_facts_found(bomset):
    cfg, doc, cad, result = _load(bomset)
    bom.settle(result, cfg)
    by = {p.cad.part_number: p for p in result["pairs"]}
    assert by["7700-1234-000"].basis == "same part number" and by["7700-1234-000"].doc.sl == 7
    assert by["XY-100-06 REV. 00"].doc.sl == 5                # paired by the file name, not the wrong property
    f = result["findings"]
    msgs = {x.code: x.message for x in f}
    assert _codes(f, "must") == ["G1", "G2", "G6"]
    assert "says 3" in msgs["G1"] and "has 2" in msgs["G1"]
    assert "XY-100-08" in msgs["G2"]
    assert "Ref material # 3" in msgs["G6"] and "Absorber" in msgs["G6"]
    assert "XY-100-016" in msgs["G9"] and "'Tile'" in msgs["G10"]
    g5 = [x.message for x in f if x.code == "G5"]
    assert any("XY-100-06" in m and "no Finish" in m for m in g5)
    assert any("XY-100-07" in m and "no row" in m for m in g5)
    # the screw shares a drawing with four document rows: without the model it is not called missing
    assert [x.status for x in f if x.code == "G11"] == ["check"]


def test_no_model_reports_facts_only_and_says_so(bomset):
    cfg, doc, cad, result = _load(bomset)
    summary = bom_judge.judge(result, cad, NoModel(), cfg, lambda *_: None)
    assert summary == ""
    assert all(p.verdicts.get("material") == "not judged" for p in result["pairs"])
    assert not [f for f in result["findings"] if f.by == "model"]
    assert sum(f.code == "G3" and f.status == "check" for f in result["findings"]) == 4


def test_model_judges_pairs_under_the_policy(bomset):
    cfg, doc, cad, result = _load(bomset)
    m = BomModel()
    summary = bom_judge.judge(result, cad, m, cfg, lambda *_: None)
    f = result["findings"]
    assert "POLICY" in m.asked[0][0] and "British and American spelling" in m.asked[0][0]
    # the screw was paired by the model, then found different; out-of-range answers were ignored
    by = {p.cad.part_number: p for p in result["pairs"]}
    screw = by["IS 7483 - M3 x 8 - Z -- 8N"]
    assert screw.doc.cells["description"] == "M3 x 6 Pan Head Screw" and "model" in screw.basis
    assert not [x for x in f if x.code in ("G2", "G11") and "IS 7483" in x.message]
    g4 = [x for x in f if x.code == "G4" and x.status == "fail"]
    assert len(g4) == 2 and all(x.severity == "must" and x.by == "model" for x in g4)
    assert any('"FOAM AB-20"' in x.message and '"FOAM AB-13"' in x.message for x in g4)
    assert by["XY-100-02 REV. 00"].verdicts["material"] == "same"          # H30/AA 6082 either way round
    g7 = [x for x in f if x.code == "G7"]
    assert len(g7) == 1 and "XY-100-07" in g7[0].message and "placeholder" in g7[0].message
    # consumables are left out with a reason, the vent cap is reported
    g3 = {x.status: x for x in f if x.code == "G3"}
    assert sum(x.code == "G3" and x.status == "dropped" for x in f) == 2
    assert "Vent Cap" in g3["fail"].message
    assert "screw length" in summary


def test_placeholder_must_be_a_real_property_value(bomset):
    cfg, doc, cad, result = _load(bomset)
    got = bom_judge.judge_placeholders(cad["parts"], BomModel(), "sys", lambda *_: None)
    assert [x.message for x in got] == ["XY-100-07 REV. 00: property 'Weight' is 'XX g' - no number"]


def test_difference_needs_a_quote_that_is_in_the_text(bomset):
    cfg, doc, cad, result = _load(bomset)

    class Inventor(BomModel):
        def ask(self, system, user, schema, images=None, max_tokens=300):
            n = len(re.findall(r"^\d+\. \[", user, re.M))
            return {"pairs": [{"n": i + 1, "verdict": "different", "differences": [
                {"document": "TITANIUM GRADE 5", "cad": "", "problem": "invented", "severity": "must"}]}
                for i in range(n)]}
    logged = []
    got = bom_judge.judge_pairs(result["pairs"][:2], "material", Inventor(), "sys", cfg, logged.append)
    assert [x.status for x in got] == ["check", "check"] and not [x for x in got if x.severity == "must"]
    assert any("quote is not in the text" in line for line in logged)
    assert bom_judge.quoted("aa 6082 / h30", "Standard/Grade: AA 6082/ H30") and not bom_judge.quoted("", "x")


def test_skipped_or_failed_answers_are_asked_again_then_left_for_the_engineer(bomset):
    cfg, doc, cad, result = _load(bomset)

    class OneAtATime(BomModel):
        def ask(self, system, user, schema, images=None, max_tokens=300):
            self.calls += 1
            n = len(re.findall(r"^\d+\. \[", user, re.M))
            if n > 1:
                return {"pairs": [{"n": 1, "verdict": "same", "differences": []}]}     # skips the rest
            if "XY-100-04" in user:
                raise ModelError("answer cut off by the output limit")
            return {"pairs": [{"n": 1, "verdict": "same", "differences": []}]}
    m = OneAtATime()
    pairs = result["pairs"]
    got = bom_judge.judge_pairs(pairs, "material", m, "sys", cfg, lambda *_: None)
    verdicts = {p.cad.part_number: p.verdicts["material"] for p in pairs}
    assert verdicts["XY-100-04 REV. 00"] == "not judged"
    assert sum(v == "same" for v in verdicts.values()) == len(pairs) - 1
    assert [x.status for x in got] == ["check"] and "not judged" in got[0].message


def test_policy_is_plain_text():
    text = bom_judge.load_policy(None)
    assert "## Rules" in text and "consumable" in text.lower()
    assert len(bom_judge.SYSTEM + text) / 3.6 < 1500          # leaves room in an 8192-token context


def test_bom_cli_writes_report_csv_and_json(bomset, tmp_path, monkeypatch):
    import qc.model as qm

    class Fake(BomModel):
        def __init__(self, *a, **k):
            super().__init__()
            self.name, self.host = a[0], "fake"

        def installed(self):
            return ["gemma4:26b"]
    monkeypatch.setattr(qm, "Client", Fake)
    code = main(["bom", str(bomset[0]), str(bomset[1]), "--out", str(tmp_path)])
    assert code == 1                                           # there are must-fix items
    out = next(tmp_path.glob("bom-*"))
    html = (out / "bom_report.html").read_text(encoding="utf-8")
    assert "Must fix" in html and "Review summary" in html and "Left out by the model" in html
    rows = list(csv.DictReader(open(out / "bom_findings.csv", encoding="utf-8-sig")))
    assert {"must", "look", "dropped"} <= {r["group"] for r in rows}
    assert "your_verdict (real / false / dont care)" in rows[0]
    data = json.loads((out / "bom_findings.json").read_text(encoding="utf-8"))
    assert len(data["pairs"]) == 8 and data["summary"]


def test_bom_cli_without_model_and_bad_input(bomset, tmp_path):
    assert main(["bom", str(bomset[0]), str(bomset[1]), "--no-model", "--out", str(tmp_path)]) == 1
    assert "Run without the model" in next(tmp_path.glob("bom-*/bom_report.html")).read_text(encoding="utf-8")
    assert main(["bom", str(bomset[1]), str(bomset[0]), "--no-model", "--out", str(tmp_path)]) == 3
    assert main(["bom", "nothing.docx", str(bomset[1]), "--no-model", "--out", str(tmp_path)]) == 3
