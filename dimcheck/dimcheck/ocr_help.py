"""
Help for scanned drawings (no text layer, read by OCR).

OCR reads a drawing less well than a title block: the zone letters and
numbers in the border are single characters it usually skips, a "±" comes out
as "+" glued to the dimension ("75.4+0.1"), and small or vertical dimension
text is missed at the resolution used for the whole sheet. Three repairs, all
by code, all marked so the row is confirmed on the image afterwards:

  split_merged    "75.4+0.1", "|312.5|+0.1" -> "75.4" and "±0.1"
  margin_labels   the zone labels, read one character at a time from the border
  reread_box      one zone read again at a higher resolution, in the three
                  directions dimension text is written
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sheetreader import Word  # noqa: E402

# '75.4+0.1', '*64.2+0.1', '|312.5|+0.1', '[88.0]+0.1': a dimension with the
# '±' read as '+' (or '£') and no space. A frame drawn round the number comes
# out as '|', '[' or ']'.
MERGED = re.compile(r"^(\*?)[|\[\](]*(\d+(?:\.\d+)?)[|\]\[)]*[+±£](\d*\.\d+)$")
FRAMED = re.compile(r"^(\*?)[|\[(]+(\d+(?:\.\d+)?)[|\])]*$|^(\*?)[|\[(]*(\d+(?:\.\d+)?)[|\])]+$")

REREAD_DPI = 400
MARGIN = 0.07          # share of the sheet in which the zone labels sit


def _part(w: Word, a: float, b: float, text: str) -> Word:
    """The share a..b (0..1, along the reading direction) of a word's box."""
    dx, dy = w.dir
    if abs(dx) >= abs(dy):
        x0, x1 = (w.x0 + a * (w.x1 - w.x0), w.x0 + b * (w.x1 - w.x0)) if dx >= 0 else \
                 (w.x1 - b * (w.x1 - w.x0), w.x1 - a * (w.x1 - w.x0))
        return Word(text, x0, w.y0, x1, w.y1, w.dir, w.conf)
    y0, y1 = (w.y1 - b * (w.y1 - w.y0), w.y1 - a * (w.y1 - w.y0)) if dy < 0 else \
             (w.y0 + a * (w.y1 - w.y0), w.y0 + b * (w.y1 - w.y0))
    return Word(text, w.x0, y0, w.x1, y1, w.dir, w.conf)


def split_merged(words: List[Word]) -> Tuple[List[Word], int]:
    """OCR words with a dimension and its ± value glued together, split in
    two. Returns (words, how many were split)."""
    out, n = [], 0
    for w in words:
        m = MERGED.match(w.text)
        if m:
            cut = (len(w.text) - len(m.group(3)) - 1) / len(w.text)
            out.append(_part(w, 0.0, cut, m.group(1) + m.group(2)))
            out.append(_part(w, cut, 1.0, "±" + m.group(3)))
            n += 1
            continue
        m = FRAMED.match(w.text)
        if m:
            out.append(Word((m.group(1) or m.group(3) or "") + (m.group(2) or m.group(4)),
                            w.x0, w.y0, w.x1, w.y1, w.dir, w.conf))
            continue
        out.append(w)
    return out, n


# ---------------------------------------------------------------------------
class Raster:
    """The upright page as a grey image, rendered once per resolution."""

    def __init__(self, pdf_path: str, page_number: int, rotation_deg: int):
        self.pdf_path, self.page_number, self.rotation = pdf_path, page_number, rotation_deg
        self._img = {}

    def image(self, dpi: int):
        if dpi not in self._img:
            import numpy as np
            import pymupdf
            from sheetreader.loader import _ink_gray, _np_rotate_cw
            doc = pymupdf.open(self.pdf_path)
            pix = doc[self.page_number].get_pixmap(dpi=dpi)
            rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
            doc.close()
            self._img[dpi] = _np_rotate_cw(_ink_gray(rgb), self.rotation)
        return self._img[dpi]

    def crop(self, box, dpi: int, pad: float = 0.0):
        """box = (x0, y0, x1, y1) in sheet points -> (image, x0, y0 of the crop in points)."""
        img = self.image(dpi)
        k = dpi / 72.0
        h, w = img.shape
        x0, y0 = max(0, int((box[0] - pad) * k)), max(0, int((box[1] - pad) * k))
        x1, y1 = min(w, int((box[2] + pad) * k)), min(h, int((box[3] + pad) * k))
        return img[y0:y1, x0:x1], x0 / k, y0 / k

    def drop(self):
        self._img.clear()


def margin_labels(raster: Raster, dpi: int = 300) -> Tuple[dict, dict]:
    """Zone labels in the border, read one character at a time.
    Returns ({number: x centre}, {letter: y centre}) in sheet points; a label
    that is seen but not read is kept under '?<position>' so the spacing can
    still be measured."""
    import cv2
    from PIL import Image
    from sheetreader.loader import _tesseract
    pt = _tesseract()
    g = raster.image(dpi)
    H, W = g.shape
    k, mm = dpi / 72.0, dpi / 25.4

    def band(sub, along_x, whitelist):
        ink = (sub < 150).astype("uint8")
        n, _lab, st, _cen = cv2.connectedComponentsWithStats(ink, 8)
        boxes = [st[i] for i in range(1, n)]
        got = []
        for b in boxes:
            x, y, w, h, _a = b
            if not (1.8 * mm <= h <= 7 * mm and 0.3 * mm <= w <= 6 * mm):
                continue
            # a zone label stands alone; words of a note or a dimension do not
            if any(o is not b and o[4] > 12 and max(o[2], o[3]) < 12 * mm
                   and abs((o[0] + o[2] / 2) - (x + w / 2)) < 2.5 * h + (o[2] + w) / 2
                   and abs((o[1] + o[3] / 2) - (y + h / 2)) < 2.5 * h + (o[3] + h) / 2 for o in boxes):
                continue
            pad = int(h * 0.6)
            crop = sub[max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad]
            im = Image.fromarray(crop).resize((crop.shape[1] * 2, crop.shape[0] * 2))
            try:
                txt = pt.image_to_string(im, config=f"--psm 10 -c tessedit_char_whitelist={whitelist}").strip()
            except Exception:
                txt = ""
            got.append((txt[:2], ((x + w / 2) if along_x else (y + h / 2)) / k))
        return got

    def merge(*lists):
        out = {}
        for lst in lists:
            for txt, c in lst:
                key = txt if txt else f"?{round(c)}"
                out.setdefault(key, []).append(c)
        return {t: sum(v) / len(v) for t, v in out.items()}

    mh, mw = int(MARGIN * H), int(MARGIN * W)
    cols = merge(band(g[:mh, :], True, "0123456789"), band(g[H - mh:, :], True, "0123456789"))
    rows = merge(band(g[:, :mw], False, "ABCDEFGHJKLMNPQRSTUVWXYZ"),
                 band(g[:, W - mw:], False, "ABCDEFGHJKLMNPQRSTUVWXYZ"))
    return cols, rows


def reread_box(raster: Raster, box, dpi: int = REREAD_DPI, min_conf: float = 40.0) -> List[Word]:
    """Read one area again at a higher resolution, text running left to
    right, bottom to top and top to bottom. box = (x0, y0, x1, y1) in points."""
    from PIL import Image
    from sheetreader.loader import _np_rotate_cw, _ocr_words, _rot_bbox, _tesseract
    pt = _tesseract()
    img, ox, oy = raster.crop(box, dpi)
    if img.size == 0:
        return []
    k = dpi / 72.0
    words: List[Word] = []
    for cw, text_dir in ((0, (1.0, 0.0)), (90, (0.0, -1.0)), (270, (0.0, 1.0))):
        rimg = _np_rotate_cw(img, cw)
        rh, rw = rimg.shape
        try:
            found = _ocr_words(Image.fromarray(rimg), pt, min_conf=min_conf)
        except Exception:
            continue
        for t, l, tp, w, h, conf in found:
            if not re.search(r"\d", t):
                continue
            bx = _rot_bbox((l, tp, l + w, tp + h), rw, rh, (360 - cw) % 360) if cw else (l, tp, l + w, tp + h)
            bb = (bx[0] / k + ox, bx[1] / k + oy, bx[2] / k + ox, bx[3] / k + oy)
            words.append(Word(t, *bb, dir=text_dir, conf=conf))
    return split_merged(words)[0]
