"""A made-up BOM document and CAD export with planted disagreements, for the
BOM check (no real project data). Project 'XY-100', like the drawing sets.

The export is laid out like the workbook the GenerateBOM macro writes
('Parts Only' and 'Indented' sheets); the document like a Word BOM with a
materials, an outsourcing and a coatings table.

Planted:
  * XY-100-04  absorber: document FOAM AB-20, CAD says FOAM AB-13      (different material)
  * XY-100-05  spacer: document 3 Nos, CAD has 2                        (quantity)
  * XY-100-06  card: document gold coating, CAD Finish empty            (coating missing in CAD)
  * XY-100-07  name plate: CAD has a Finish, no coatings row            (coating missing in document)
  * XY-100-07  CAD title XXXX, weight 'XX g'                            (placeholders)
  * XY-100-06  Drawing No property 'XY-100-016'                         (disagrees with the file name)
  * outsourcing row 'Cover' says Ref material # 3; the cover is row 2   (wrong reference)
  * the parts use a property 'Tile', the assemblies 'Title'             (misspelt property name)
  * screws under the assembly drawing: document M3 x 6, CAD M3 x 8      (paired by the model, then different)
  * solder and adhesive rows (consumables) and a vent cap (a part) with no CAD part
  * XY-100-08  bracket: in CAD, not in the document
"""
from pathlib import Path

MATERIALS = [
    # description, type/part, manufacturer, standard, qty, drawing, temp
    ("Aluminium Alloy", "*40 mm thick", "Metal House", "AA 6082/ H30", "60 x 60 mm - 1 No", "XY-100-02", "-"),
    ("Acetal", "*6 mm thick", "Poly Works", "Acetal (white)", "50 x 50 mm - 1 No", "XY-100-03", "-"),
    ("Absorber", "FOAM AB-20", "Foam Co", "-", "50 x 50 mm - 1 No", "XY-100-04", "+200 C"),
    ("PTFE", "*1 mm thick Sheet", "Seal Mart", "-", "20 x 20 mm - 3 Nos", "XY-100-05", "-"),
    ("Laminate", "LAM 300 20 mil", "Board Corp", "IPC TM 650", "45 x 10 mm - 1 No", "XY-100-06", "-"),
    ("Aluminium alloy sheet", "0.5 mm thick", "Metal House", "-", "35 x 20 mm - 1 No", "XY-100-07", "-"),
    ("Connector", "7700-1234-000", "Conn Inc", "MIL-PRF-39012", "1 No", "XY-100-09", "-65 to +165 C"),
    ("Solder", "SLD-18", "Chem Co", "J-STD-006", "5 g", "XY-100-09", "MP: 217 C"),
    ("Epoxy Adhesive", "Bond 77", "Glue Ltd", "ISO 4587", "2 g", "XY-100-01", "Up to 140 C"),
    ("Vent Cap", "VC-10, 3 mm Dia", "Vent Co", "IP 67", "1 No", "XY-100-01", "-40 to +125 C"),
    ("M3 x 6 Pan Head Screw", "PN-5521", "Fix Supplies", "DIN 7985", "4 Nos", "XY-100-01", "-"),
]
OUTSOURCING = [
    ("Housing", "Ref material # 1", "Mill Shop", "1 No", "XY-100-02"),
    ("Cover", "Ref material # 3", "Mill Shop", "1 No", "XY-100-03"),
    ("Card", "Ref material # 5", "Etch Shop", "1 No", "XY-100-06"),
    ("Name plate", "Ref material # 6", "Anodise Shop", "1 No", "XY-100-07"),
]
COATINGS = [
    ("Housing", "Yellow chromatisation (ASTM B449)", "Plate Shop", "1 No", "XY-100-02"),
    ("Card", "Gold coating (MIL-DTL-45204)", "Plate Shop", "1 No", "XY-100-06"),
]

FOLDER = r"C:\cad\XY-100"
HEAD = ["Material", "Finish", "Weight", "Title", "Drawing No", "Tile"]
# part number, type, qty, {properties}
PARTS = [
    ("7700-1234-000", "Part", 1, {"Material": "BRASS", "Tile": "7700-1234-000", "Drawing No": "CONNECTOR"}),
    ("XY-100-02 REV. 00", "Part", 1, {"Material": "ALUMINIUM ALLOY (H 30/AA 6082)", "Weight": "40±2 g",
                                      "Finish": "YELLOW CHROMATIZATION (ASTM B449)", "Tile": "HOUSING",
                                      "Drawing No": "XY-100-02"}),
    ("XY-100-03 REV. 00", "Part", 1, {"Material": "ACETAL (WHITE)", "Weight": "2±1 g", "Tile": "COVER",
                                      "Drawing No": "XY-100-03"}),
    ("XY-100-04 REV. 00", "Part", 1, {"Material": "FOAM AB-13", "Weight": "2±1 g", "Tile": "ABSORBER",
                                      "Drawing No": "XY-100-04"}),
    ("XY-100-05 REV. 00", "Part", 2, {"Material": "PTFE", "Weight": "1 g (MAX)", "Tile": "SPACER",
                                      "Drawing No": "XY-100-05"}),
    ("XY-100-06 REV. 00", "Part", 1, {"Material": "LAM 300", "Weight": "3±1 g", "Tile": "CARD",
                                      "Drawing No": "XY-100-016"}),
    ("XY-100-07 REV. 00", "Part", 1, {"Material": "ALUMINIUM ALLOY", "Weight": "XX g", "Tile": "XXXX",
                                      "Finish": "CLEAR CHROMATIZATION", "Drawing No": "XY-100-07"}),
    ("XY-100-08 REV. 00", "Part", 1, {"Material": "STEEL", "Weight": "5±1 g", "Tile": "BRACKET",
                                      "Drawing No": "XY-100-08"}),
]
FASTENERS = [("IS 7483 - M3 x 8 - Z -- 8N", 4, r"C:\toolbox\browser\IS\bolts and screws\cr pan head screw_is.sldprt")]
ASSEMBLIES = {
    "0": ("XY-100-01 REV. 00", {"Material": "SEE TABLE", "Title": "FINAL ASSEMBLY", "Drawing No": "XY-100-01"}),
    "1": ("XY-100-09 REV. 00", {"Material": "SEE TABLE", "Title": "CONNECTOR ASSEMBLY", "Drawing No": "XY-100-09"}),
}


def make_document(path) -> Path:
    import docx
    d = docx.Document()
    d.add_paragraph("BILL OF MATERIALS FOR XY-100")
    t = d.add_table(rows=2, cols=2)                 # a cover table that is not a BOM table
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "REVISION / INDEX", "DESCRIPTION"
    t.rows[1].cells[0].text, t.rows[1].cells[1].text = "00", "Creation of document"

    def table(head, rows):
        t = d.add_table(rows=1, cols=len(head))
        for c, h in zip(t.rows[0].cells, head):
            c.text = h
        for r in rows:
            cells = t.add_row().cells              # Sl. No is left empty: Word numbers it
            for c, v in zip(cells[1:], r):
                c.text = v
    table(["Sl. No", "Material Description", "Type/Part №", "Manufacturer", "Standard /\nGrade", "Qty",
           "Drawing Reference", "Temp.\nCharacteristic"], MATERIALS)
    d.add_paragraph("OUTSOURCING COMPONENTS")
    table(["Sl. No", "Material Description", "Process", "Manufacturer", "Qty", "Drawing Reference"], OUTSOURCING)
    d.add_paragraph("COATINGS FOR COMPONENTS")
    table(["Sl. No", "Material Description", "coating", "Manufacturer", "Qty", "Drawing Reference"], COATINGS)
    d.save(str(path))
    return Path(path)


def make_export(path) -> Path:
    import openpyxl
    wb = openpyxl.Workbook()

    def sheet(ws, first, qty_head, rows):
        ws.append([f"BOM - XY-100-01 REV. 00"])
        ws.append(["Generated from " + FOLDER])
        ws.append([])
        ws.append([first, "Part Number", "Configuration", "Type", qty_head] + HEAD
                  + ["Drawing / PDF Status", "PDF", "Model File"])
        for r in rows:
            ws.append(r)

    def line(first, pn, kind, qty, props, file=None):
        ext = ".SLDASM" if kind == "Assembly" else ".SLDPRT"
        return ([first, pn, "Default" if kind != "Fastener" else pn, kind, qty]
                + [props.get(h, "") for h in HEAD] + ["PDF up to date", "", file or f"{FOLDER}\\{pn}{ext}"])

    ws = wb.active
    ws.title = "Parts Only"
    rows = [["MODELLED PARTS"]]
    rows += [line(str(i), pn, kind, qty, props) for i, (pn, kind, qty, props) in enumerate(PARTS, 1)]
    rows += [["FASTENERS (TOOLBOX)"]]
    rows += [line(str(len(PARTS) + i), pn, "Fastener", qty, {}, file) for i, (pn, qty, file) in enumerate(FASTENERS, 1)]
    sheet(ws, "Item", "Qty (total)", rows)

    ws = wb.create_sheet("Indented")
    by_pn = {p[0]: p for p in PARTS}
    tree = [line("0", ASSEMBLIES["0"][0], "Assembly", 1, ASSEMBLIES["0"][1]),
            line("1", ASSEMBLIES["1"][0], "Assembly", 1, ASSEMBLIES["1"][1]),
            line("1.1", *by_pn["7700-1234-000"])]
    n = 1
    for pn, kind, qty, props in PARTS[1:]:
        n += 1
        tree.append(line(str(n), pn, kind, qty, props))
    for pn, qty, file in FASTENERS:
        n += 1
        tree.append(line(str(n), pn, "Fastener", qty, {}, file))
    sheet(ws, "Level", "Qty (per parent)", tree)
    wb.save(str(path))
    return Path(path)


def make_bom_set(folder):
    folder = Path(folder)
    return make_document(folder / "XY-100_BOM.docx"), make_export(folder / "XY-100-01 REV. 00_BOM.xlsx")


if __name__ == "__main__":
    import sys
    print(make_bom_set(sys.argv[1] if len(sys.argv) > 1 else "."))
