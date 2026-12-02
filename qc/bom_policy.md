# BOM policy

The model reads this before it compares a bill-of-materials document with
the BOM exported from the CAD model. Edit it in plain English to change what
is reported; no code changes are needed. Keep each rule short and concrete.

## Purpose
Find where the BOM document and the CAD model disagree, so that the
document, the drawings and the model describe the same parts.

## Severity
- **must**: someone would buy, make or fit the wrong thing. A different part
  number, grade, size, thickness, thread or length; a different coating.
- **look**: the two can both be right but a person should confirm. One side
  is less specific than the other, a different standard for the same item,
  a different name for the same part.

## Rules
1. Capital letters, word order, punctuation and spacing never matter.
   "AA 6082/H30" and "ALUMINIUM ALLOY (H 30/AA 6082)" are the same.
2. British and American spelling are the same (CHROMATISATION /
   CHROMATIZATION, ALUMINIUM / ALUMINUM).
3. A different number is a difference: part numbers, grades, sizes, mil or mm
   thickness, thread size and length. "M3 x 6" and "M3 x 8" differ (**must**).
4. The document names the stock the part is made from; CAD names the
   material. Stock size, thickness and supplier are often only in the
   document. Something missing on the CAD side is **look**, never **must**.
5. The same screw named to two national standards (IS, DIN, ISO) is
   **look** if thread and length agree.
6. A bought-out part (connector, fastener, vendor item) is the same item when
   the part number agrees. Do not compare a CAD material for it.
7. Trade names and their maker's new part number for the same product are
   the same only if the text says so. Otherwise report it (**look**).
8. For names: "COVER" and "COVER PLATE" are the same part (**look** at
   most). A name that is a placeholder (XXXX, TBD) is **must**.
9. Consumables and bulk materials are not modelled in CAD: solder, wire,
   adhesive, sealant, tape, paint, primer, thread locker. A document row for
   one of these with no CAD part is correct.
10. A discrete item (a cap, a label, a gasket, a screw) in the document with
    no CAD part should be looked at: it may be missing from the model.
11. A placeholder is a value nobody filled in: XX, XXXX, TBD, a prefix with
    nothing after it ("AB-"), a unit with no number. A real value that looks
    odd is not a placeholder.
12. Quote the words exactly as they are shown. Word every problem for a busy
    engineer in at most 20 words: what differs and which side says what.
