"""Dimension checklists (DCL): which drawing a checklist belongs to, the
repairs for scanned drawings, and the model's second look before a wrong
tolerance is replaced. All drawings and names here are made up."""
import re
import sys
from pathlib import Path

import docx
import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("", "dimcheck", "coherence", "tests"):
    p = str(ROOT / sub) if sub else str(ROOT)
    if p not in sys.path:
        sys.path.insert(0, p)

from check_coherence import match_checklist, name_key, read_checklist  # noqa: E402
from conftest import requires_tesseract  # noqa: E402
from dimcheck import ocr_help  # noqa: E402
from dimcheck.dimension_matcher import find_dimension  # noqa: E402
from dimcheck.pdf_layout import load_page_layout  # noqa: E402
from dimcheck.pipeline import (FILL_CONFIRMED, FILL_CORRECTED, FILL_TO_CONFIRM, examine, general_ocr,  # noqa: E402
                               process, write_back)
from dimcheck.general_tolerance import GeneralToleranceTable  # noqa: E402
from dimcheck.zoning import detect_grid, fit_labels  # noqa: E402
from make_cad_like_drawing import make_cad_like_drawing  # noqa: E402
from qc import config as qc_config  # noqa: E402
from qc import dcl  # noqa: E402
from sheetreader import Word  # noqa: E402

SCAN = ROOT / "examples" / "XY-100-01_REV.01_sideways_scan.pdf"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def build_checklist(path, rows, drawing_ref=None):
    """rows: (zone, dimension, tolerance-or-''). drawing_ref goes in the page
    header, where the real form has it."""
    document = docx.Document()
    if drawing_ref:
        t = document.sections[0].header.add_table(rows=1, cols=4, width=docx.shared.Cm(16))
        for c, text in zip(t.rows[0].cells, ("PART №", "100-01", "DRAWING REF №", drawing_ref)):
            c.text = text
    table = document.add_table(rows=len(rows) + 1, cols=4)
    for c, h in zip(table.rows[0].cells, ("Sl No", "ZONE", "DIMENSIONS", "TOLERANCE")):
        c.text = h
    for i, (zone, dim, tol) in enumerate(rows, start=1):
        cells = table.rows[i].cells
        cells[0].text, cells[1].text, cells[2].text, cells[3].text = str(i), zone, dim, tol
    document.save(str(path))
    return path


def cell_fill(cell):
    shd = cell._tc.get_or_add_tcPr().find(docx.oxml.ns.qn("w:shd"))
    return shd.get(docx.oxml.ns.qn("w:fill")) if shd is not None else None


class Reader:
    """Stand-in for the model: reads what `truth` says is printed on the
    image. truth: {nominal: (upper, lower)}; a nominal that is not in it has
    no tolerance printed. mode: 'truth', 'blind' (cannot read), 'liar'."""
    name, vision = "fake", True

    def __init__(self, truth, mode="truth", printed=None):
        self.truth, self.mode, self.printed, self.asked, self.images = truth, mode, printed or {}, [], []

    def ask(self, system, user, schema, images=None, max_tokens=300):
        m = re.search(r"red frame: (\S+)\. ", user) or re.search(r"Find the dimension (\S+)\. ", user)
        text = m.group(1)
        v = float(re.sub(r"[^\d.]", "", text))
        self.asked.append(text)
        self.images.append(images or [])
        assert "±0.2" not in user and "checklist" not in user.lower()     # the model reads blind
        if self.mode == "blind":
            return {"seen": "cannot_read", "dimension": "", "upper": "", "lower": "", "reason": "blurred"}
        if self.mode == "liar":
            return {"seen": "tolerance", "dimension": text, "upper": "+0.3", "lower": "-0.3", "reason": "made up"}
        shown = self.printed.get(v, text)
        if v in self.truth:
            up, lo = self.truth[v]
            return {"seen": "tolerance", "dimension": shown, "upper": up, "lower": lo, "reason": "after it"}
        return {"seen": "none", "dimension": shown, "upper": "", "lower": "", "reason": "stands alone"}

    def speed(self):
        return {"calls": len(self.asked)}


TRUTH = {50.0: ("0.0", "-0.2"), 30.5: ("+0.1", "-0.1"), 40.0: ("0", "-0.1")}


@pytest.fixture()
def cad_pdf(tmp_path):
    p = tmp_path / "XY-100-01_REV.01.pdf"
    make_cad_like_drawing(str(p))
    return p


def run_one(pdf, chk, tmp_path, client=None, **opts):
    from qc.sheets import read_pdf
    cfg = qc_config.load(None)
    cfg["checklists"].update(opts)
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    results, findings = dcl.run([chk], read_pdf(pdf), out, cfg, client=client, use_model=client is not None,
                                log=lambda *_: None)
    copy = out / results[0]["copy"] if results and results[0].get("copy") else None
    return results[0], findings, (docx.Document(str(copy)).tables[0] if copy else None)


# ---------------------------------------------------------------------------
# Which drawing a checklist belongs to
# ---------------------------------------------------------------------------
DRAWINGS = ["XY-PX 2B 40-03 REV. 00.pdf", "XY-PX 2B 40-E-03 REV. 00.pdf", "XY-PX 3B 40-03 REV. 00.pdf",
            "XY-PX 2B 40-04 REV. 01.pdf"]


@pytest.mark.parametrize("name", [
    "XY-F-DCL-PX 2B 40-03 REV. 00.doc",          # the usual form number
    "XY-PX 2B 40-03 REV. 00.docx",                # no F-DCL at all
    "XY-PX_2B_40-03_REV._00_DCL.docx",            # DCL at the end
    "DCL XY-PX 2B 40-03.docx",                    # DCL in front, no revision
    "F-DCL-PX 2B 40-03 REV. 00.doc",              # company prefix left out
    "XY-PX 2B 40-03 Dimension Checklist.docx",
    "XY-F-DCL-PX 2B 40-03 REV. 00_completed.docx",
])
def test_checklist_name_with_or_without_f_dcl_finds_its_drawing(name):
    assert match_checklist({"_file": name}, DRAWINGS) == DRAWINGS[0]


def test_checklist_name_is_not_matched_to_a_similar_drawing():
    assert match_checklist({"_file": "XY-F-DCL-PX 2B 40-E-03 REV.00 (1).docx"}, DRAWINGS) == DRAWINGS[1]
    # same revision, same ending - but another part: no drawing, not the nearest one
    assert match_checklist({"_file": "XY-F-DCL-PX 2B 40-09 REV. 00.doc"}, DRAWINGS) is None
    assert match_checklist({"_file": "XY-F-DCL-PX 7C 40-03 REV. 00.doc"}, DRAWINGS) is None
    # a drawing whose revision moved on is still its drawing
    assert match_checklist({"_file": "XY-F-DCL-PX 2B 40-04 REV. 00.doc"}, DRAWINGS) == DRAWINGS[3]
    assert name_key("XY-F-DCL-PX 2B 40-03 REV. 00") == name_key("XY-PX_2B_40-03_REV._00")


def test_drawing_ref_inside_the_checklist_beats_its_file_name(cad_pdf, tmp_path):
    chk = build_checklist(tmp_path / "some other name.docx", [("C4", "50.0", "0/-0.2")],
                          drawing_ref="XY-100-01 REV.01")
    assert read_checklist(chk)["drawing_ref"] == "XY-100-01 REV.01"
    res, findings, _ = run_one(cad_pdf, chk, tmp_path)
    assert res["drawing"] == "XY-100-01" and res["matched_by"] == "DRAWING REF №"
    assert res["match"] == 1 and not findings


def test_checklist_written_for_another_revision_is_reported(cad_pdf, tmp_path):
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.00.docx", [("C4", "50.0", "0/-0.2")],
                          drawing_ref="XY-100-01 REV.00")
    _res, findings, _ = run_one(cad_pdf, chk, tmp_path)
    assert any("written for revision 0" in f.message and "revision 1" in f.message for f in findings)


# ---------------------------------------------------------------------------
# Code: rows are never added; a wrong zone no longer hides the dimension
# ---------------------------------------------------------------------------
def test_rows_are_never_added_and_deleted_dimensions_stay_deleted(cad_pdf, tmp_path):
    # the drawing also has 30.5 and 40.0; the checklist was cut down to two rows
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx", [("C4", "50.0", ""), ("B3", "12", "±0.5")])
    res, _f, table = run_one(cad_pdf, chk, tmp_path, client=Reader(TRUTH), correct="always")
    assert len(table.rows) == 3
    assert [r.cells[2].text for r in table.rows[1:]] == ["50.0", "12"]
    assert res["filled"] == 1 and res["rows"] == 2


def test_dimension_in_another_zone_is_found_and_the_zone_reported(cad_pdf, tmp_path):
    layout = load_page_layout(str(cad_pdf))
    grid = detect_grid(layout.tokens, layout.page_width, layout.page_height)
    m = find_dimension(layout.tokens, grid, "A1", "50.0")
    assert m.where == "elsewhere" and m.found_zone == "C4" and m.confidence == "medium"
    assert m.tolerance.format() == "0/-0.2" and "found in zone C4" in " ".join(m.notes)
    assert find_dimension(layout.tokens, grid, "A1", "50.0", anywhere=False).matched_token is None
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx", [("A1", "50.0", "0/-0.2")])
    res, findings, _ = run_one(cad_pdf, chk, tmp_path)
    assert res["match"] == 1
    assert any("is in zone C4 on the drawing, not A1" in f.message for f in findings)


def test_dimension_written_twice_with_different_tolerances_is_not_guessed():
    grid = detect_grid([Word(str(n), 100 * n, 5, 100 * n + 5, 12) for n in (1, 2, 3)]
                       + [Word(c, 2, 100 * i + 100, 8, 100 * i + 108) for i, c in enumerate("BA")], 400, 400)
    words = [Word("25.0", 220, 250, 240, 258), Word("±0.1", 242, 250, 258, 258),
             Word("25.0", 320, 300, 340, 308), Word("±0.3", 342, 300, 358, 308)]
    m = find_dimension(words, grid, "B1", "25.0")
    assert m.matched_token is None and m.several and "different tolerances" in " ".join(m.notes)


# ---------------------------------------------------------------------------
# The model's second look
# ---------------------------------------------------------------------------
ROWS = [("C4", "50.0", "0/-0.2"), ("C3", "30.5", "±0.2"), ("B3", "12", ""), ("B4", "40.0", "")]


def test_wrong_value_is_replaced_when_the_model_reads_the_same_as_the_code(cad_pdf, tmp_path):
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx", ROWS)
    client = Reader(TRUTH)
    res, findings, table = run_one(cad_pdf, chk, tmp_path, client=client)
    assert client.asked == ["30.5"]                 # only the doubtful row is shown to the model
    assert res["corrected"] == 1 and res["mismatch"] == 0 and res["filled"] == 2 and res["looks"] == 1
    cell = table.rows[2].cells[3]
    assert cell.text == "±0.1" and cell_fill(cell) == FILL_CORRECTED
    assert cell_fill(table.rows[3].cells[3]) == FILL_CONFIRMED
    f = next(f for f in findings if "30.5" in f.message)
    assert f.severity == "must" and "Corrected in the completed copy" in f.message
    copy = docx.Document(str(tmp_path / "out" / res["copy"]))
    if hasattr(copy, "comments"):                   # python-docx 1.2+: the old value is kept in a comment
        assert any("Was ±0.2" in c.text for c in copy.comments)
    # the original is not touched
    assert docx.Document(str(chk)).tables[0].rows[2].cells[3].text == "±0.2"


@pytest.mark.parametrize("mode", ["blind", "liar"])
def test_wrong_value_is_not_replaced_without_a_confirming_reading(cad_pdf, tmp_path, mode):
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx", ROWS)
    res, findings, table = run_one(cad_pdf, chk, tmp_path, client=Reader(TRUTH, mode))
    assert res["corrected"] == 0 and res["mismatch"] == 1
    assert table.rows[2].cells[3].text == "±0.2" and cell_fill(table.rows[2].cells[3]) is None
    f = next(f for f in findings if "30.5" in f.message)
    assert f.severity == "must" and "Not changed" in f.message


def test_without_the_model_wrong_values_are_reported_and_empty_cells_filled(cad_pdf, tmp_path):
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx", ROWS)
    res, _f, table = run_one(cad_pdf, chk, tmp_path)
    assert (res["corrected"], res["mismatch"], res["filled"]) == (0, 1, 2)
    assert table.rows[2].cells[3].text == "±0.2" and table.rows[4].cells[3].text == "0/-0.1"


def test_setting_never_reports_and_always_replaces(cad_pdf, tmp_path):
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx", ROWS)
    res, _f, table = run_one(cad_pdf, chk, tmp_path, client=Reader(TRUTH), correct="never")
    assert res["corrected"] == 0 and table.rows[2].cells[3].text == "±0.2"
    res, _f, table = run_one(cad_pdf, chk, tmp_path, correct="always")       # no model at all
    assert res["corrected"] == 1 and table.rows[2].cells[3].text == "±0.1"


def test_model_reading_the_checklists_value_makes_the_row_disputed_not_changed(cad_pdf, tmp_path):
    # the drawing prints 30.5 ±0.1 and, right next to it in the text, nothing
    # that says ±0.2: a reading of ±0.2 is not in the sheet's text -> not used
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx", [("C3", "30.5", "±0.2")])
    res, _f, table = run_one(cad_pdf, chk, tmp_path, client=Reader({30.5: ("+0.2", "-0.2")}))
    assert res["corrected"] == 0 and table is None
    # the checklist says 0/-0.2 where the code reads 0/-0.2 too: nothing to ask
    chk = build_checklist(tmp_path / "b.docx", [("C4", "50.0", "0/-0.2")], drawing_ref="XY-100-01 REV.01")
    client = Reader(TRUTH)
    run_one(cad_pdf, chk, tmp_path, client=client)
    assert client.asked == []


def test_settle_disputes_when_the_model_backs_the_checklist():
    from dimcheck.pipeline import Examined, RowReport

    class Lay:
        tokens = [Word("25.0", 100, 100, 120, 108), Word("±0.1", 122, 100, 138, 108), Word("0.2", 140, 100, 150, 108)]
    ex = Examined("x.pdf", Lay(), None, GeneralToleranceTable(one_decimal="±0.1"), None, None, [], [], 3)
    r = RowReport("B2", "25.0", "±0.2", "±0.1", "explicit", "high", [], "MISMATCH", anchor=(100, 100, 120, 108),
                  spot=(100, 100, 138, 108), matched_text="25.0")
    dcl.settle(ex, r, {"seen": "tolerance", "tol": "±0.2", "limits": (0.2, -0.2), "dimension": "25.0"})
    assert r.verdict == "disputed" and r.action == "" and "same as the checklist" in r.notes[0]


def test_vertical_dimension_is_turned_upright_and_framed_for_the_model(cad_pdf, tmp_path):
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx", [("B4", "40.0", "±0.5")])
    client = Reader(TRUTH)
    res, _f, table = run_one(cad_pdf, chk, tmp_path, client=client)
    assert res["corrected"] == 1 and table.rows[1].cells[3].text == "0/-0.1"
    (im,) = client.images[0]
    px = im.load()
    assert any(px[x, y][0] > 200 and px[x, y][1] < 60 for x in range(0, im.width, 2) for y in range(0, im.height, 2))
    assert im.width > 300 and im.height > 200


def test_cli_overwrite_marks_the_cell_and_keeps_the_old_value(cad_pdf, tmp_path):
    chk = build_checklist(tmp_path / "c.docx", ROWS)
    out = tmp_path / "o.docx"
    rows = process(str(cad_pdf), str(chk), str(out), overwrite_existing=True, mark_filled=True)
    assert [r.verdict for r in rows] == ["match", "MISMATCH (overwritten)", "filled", "filled"]
    table = docx.Document(str(out)).tables[0]
    assert table.rows[2].cells[3].text == "±0.1" and cell_fill(table.rows[2].cells[3]) == FILL_CORRECTED
    assert len(table.rows) == 5


# ---------------------------------------------------------------------------
# Scanned drawings
# ---------------------------------------------------------------------------
def test_ocr_glued_plus_minus_and_framed_dimensions_are_split():
    words, n = ocr_help.split_merged([
        Word("75.4+0.1", 100, 50, 145, 56, conf=90), Word("|312.5|+0.1", 200, 50, 255, 56, conf=80),
        Word("*64.2+0.1", 300, 50, 350, 56, conf=90), Word("[88.0]", 400, 50, 430, 56, conf=70),
        Word("61.7", 10, 300, 15, 320, (0.0, -1.0), 95), Word("18.5+0.1", 30, 300, 35, 340, (0.0, -1.0), 90)])
    assert [w.text for w in words] == ["75.4", "±0.1", "312.5", "±0.1", "*64.2", "±0.1", "88.0", "61.7", "18.5", "±0.1"]
    assert n == 4
    nominal, tol = words[0], words[1]
    assert nominal.x0 == 100 and abs(nominal.x1 - tol.x0) < 1e-6 and tol.x1 == 145
    v_nom, v_tol = words[8], words[9]             # reads bottom to top: the number is the lower part
    assert v_nom.y1 == 340 and v_tol.y0 == 300 and abs(v_nom.y0 - v_tol.y1) < 1e-6


def test_zone_grid_is_completed_from_the_labels_a_scan_gives():
    # 8 columns numbered right to left; OCR read 3 of them and one wrong mark
    got = fit_labels({"3": 807.0, "2": 949.0, "1": 1091.0, "7": 60.0, "?524": 524.0}, 1190.0, numeric=True)
    assert list(got) == ["1", "2", "3", "4", "5", "6", "7", "8"]
    assert abs(got["8"] - 97) < 3 and abs(got["5"] - 523) < 3
    rows = fit_labels({"F": 96.0, "E": 226.0, "D": 357.0, "C": 487.0, "B": 617.0, "K": 392.0}, 842.0, numeric=False)
    assert list(rows) == ["A", "B", "C", "D", "E", "F"] and abs(rows["A"] - 748) < 3
    assert fit_labels({"K": 392.0, "A": 426.0}, 842.0, numeric=False) is None      # two stray marks are not a grid
    assert fit_labels({"3": 807.0}, 1190.0, numeric=True) is None


def test_general_tolerance_with_the_plus_minus_misread_on_a_scan():
    g = general_ocr("WITHOUT DECIMAL : 41 ONE DECIMAL : 40.1 TWO DECIMAL : +0.05 ANGLE : £1/2°", GeneralToleranceTable())
    assert (g.without_decimal, g.one_decimal, g.two_decimal, g.angle) == ("±1", "±0.1", "±0.05", "±0.5°")
    g = general_ocr("ONE DECIMAL : 40.1", GeneralToleranceTable(one_decimal="±0.2"))
    assert g.one_decimal == "±0.2"                 # a line that was read is not replaced


def test_ocr_boxes_are_given_more_room_and_a_neighbour_dimension_is_ignored():
    from dimcheck.dimension_matcher import read_tolerance
    # OCR boxes hug the glyphs: the upper limit sits 1.6 text heights above
    a = Word("260.4", 320, 344, 340, 349, conf=85)
    words = [a, Word("-0.2", 342, 344, 351, 349, conf=85), Word("0.0", 342, 336, 351, 341, conf=95),
             Word("27.9", 356, 344, 372, 349, conf=95)]
    tol, _fit, _n = read_tolerance(words, a)
    assert tol.format() == "0/-0.2"


@requires_tesseract
def test_scanned_drawing_zone_labels_and_second_look(tmp_path):
    chk = build_checklist(tmp_path / "XY-F-DCL-100-01 REV.01.docx",
                          [("C4", "50.0", "0/-0.2"), ("C3", "30.5", "±0.2"), ("B3", "12", ""), ("B4", "40.0", "")])
    ex = examine(str(SCAN), str(chk))
    assert ex.layout.source == "ocr"
    assert ex.grid.col_labels == ["4", "3", "2", "1"] and ex.grid.row_labels == ["C", "B", "A"]
    by = {r.dimension: r for r in ex.reports}
    assert by["30.5"].verdict == "MISMATCH" and by["30.5"].resolved_tolerance == "±0.1"
    assert all(dcl.needs_look(r) for r in ex.reports if r.verdict != "match")     # on a scan every doubtful row
    write_back(ex, None)

    import shutil
    scan = tmp_path / "XY-100-01 REV.01.pdf"
    shutil.copy(SCAN, scan)
    client = Reader(TRUTH, printed={12.0: "12"})
    res, findings, table = run_one(scan, chk, tmp_path, client=client)
    assert "30.5" in client.asked
    assert res["corrected"] == 1 and table.rows[2].cells[3].text == "±0.1"
    assert len(table.rows) == 5
    # a value only the model could read fills an empty cell as "please confirm", never overwrites
    for row in table.rows[1:]:
        if row.cells[2].text == "40.0" and row.cells[3].text:
            assert cell_fill(row.cells[3]) == FILL_TO_CONFIRM
