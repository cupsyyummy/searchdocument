"""Build the test document set in testdata/docs/.

- Copies the Gutenberg book (TXT + EPUB) from testdata/raw/.
- Writes three synthetic documents whose facts are invented, so a model
  cannot answer questions about them from memory:
    varrowmere-water-report.pdf  (6 pages, made with PyMuPDF)
    council-minutes.docx         (built with zipfile, no python-docx)
    field-notes.md
Run:  python tests/make_testdocs.py
"""
import shutil
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "testdata" / "raw"
DOCS = ROOT / "testdata" / "docs"

# ---------------------------------------------------------------- PDF
PDF_PAGES = [
    ("Varrowmere Water Authority - Annual Report 2025",
     "This report covers the operation of the Varrowmere water network between "
     "January and December 2025. It was prepared by the Authority's engineering "
     "office for the town council.\n\n"
     "Summary. Demand rose by 6 percent. Two storm events in autumn damaged the "
     "river intake, and the silt barrier programme was the main capital project of the year."),
    ("1. Infrastructure",
     "The Kessington pump station was commissioned on 14 March 2019 at a cost of "
     "4.2 million crowns. It lifts water from the Dunmere river to the Hollin Ridge reservoir, "
     "which holds 310,000 cubic metres when full.\n\n"
     "The network has 212 kilometres of mains. The oldest section, under Tanner Street, "
     "was laid in 1931 and is scheduled for replacement in 2027."),
    ("2. Silt barriers",
     "A silt barrier is a submerged wall of gabion baskets that slows the river upstream "
     "of the intake. The western silt barrier was built in 2022 and performed well. "
     "The eastern silt barrier, built in 2023, was overtopped twice in October.\n\n"
     "Engineers recommend a second eastern silt barrier further upstream, near the "
     "Calloway ford. The estimated cost is 880,000 crowns."),
    ("3. Staff",
     "Chief engineer Odile Marrant led the intake repairs. She joined the Authority in 2016 "
     "from the regional canal board.\n\n"
     "The Authority employs 47 people. Night shifts at the Kessington pump station are "
     "covered by a rota of four operators."),
    ("4. Finances",
     "Operating costs for 2025 were 3.9 million crowns, against a budget of 3.6 million. "
     "The overspend was caused mainly by the autumn intake repairs.\n\n"
     "Water charges will rise by 3 percent from April 2026, subject to council approval."),
    ("5. Outlook",
     "Priorities for 2026: build the second eastern silt barrier, begin design work for the "
     "Tanner Street mains replacement, and install flow meters on the Hollin Ridge outlet.\n\n"
     "No new silt barrier is planned on the western side."),
]


def make_pdf(path: Path) -> None:
    import fitz  # PyMuPDF

    doc = fitz.open()
    for title, body in PDF_PAGES:
        page = doc.new_page(width=595, height=842)  # A4
        page.insert_textbox(fitz.Rect(60, 60, 535, 110), title, fontsize=16, fontname="helv")
        page.insert_textbox(fitz.Rect(60, 120, 535, 780), body, fontsize=11, fontname="helv")
    doc.set_toc([[1, t, i + 1] for i, (t, _) in enumerate(PDF_PAGES)])
    doc.save(str(path))


# ---------------------------------------------------------------- DOCX
DOCX_PARAS = [
    ("Title", "Varrowmere Town Council - Minutes of 9 December 2025"),
    ("Heading1", "Attendance"),
    (None, "Present: nine councillors, the town clerk Petra Lune, and chief engineer Odile Marrant."),
    (None, "Apologies were received from councillor Amos Feld."),
    ("Heading1", "Water budget"),
    (None, "Odile Marrant presented the Water Authority's annual report and explained the autumn overspend."),
    (None, "She asked the council to fund a second eastern silt barrier near the Calloway ford."),
    (None, "Councillor Ines Grieve asked whether the western silt barrier also needed work; the answer was no."),
    ("Heading1", "Decisions"),
    (None, "The council voted 7 to 2 to fund the second eastern silt barrier, with a cap of 900,000 crowns."),
    (None, "The 3 percent rise in water charges was approved, to take effect on 1 April 2026."),
    (None, "The Tanner Street mains replacement was deferred to the next meeting."),
    ("Heading1", "Next meeting"),
    (None, "The next meeting will be held on 20 January 2026 in the Corn Exchange."),
]


def make_docx(path: Path) -> None:
    def para(style, text):
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f'<w:p>{ppr}<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'

    body = "".join(para(s, t) for s, t in DOCX_PARAS)
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document)


# ---------------------------------------------------------------- MD
FIELD_NOTES = """# Field notes - Dunmere intake, autumn 2025

Kept by the intake team. Entries are in date order.

## 12 October 2025

Heavy rain overnight. River level at the intake gauge reached 2.8 m.
The eastern silt barrier was overtopped for about four hours; the western
silt barrier held.

## 27 October 2025

Second storm. The eastern silt barrier was overtopped again and two gabion
baskets shifted. Intake screens blocked with silt by midday; pumps at
Kessington stopped for 90 minutes while the screens were cleared.

## 3 November 2025

Repair crew from Hollin Ridge reset the shifted baskets. Odile Marrant
inspected the work and asked for a survey of the Calloway ford as a site
for a second barrier.

## 19 November 2025

Survey done. The Calloway ford has a firm gravel bed, suitable for gabions.
Estimated build time: ten weeks, best done in late summer when the river is low.
"""


def main() -> None:
    DOCS.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(RAW / "pg1342.txt", DOCS / "pride-and-prejudice.txt")
    shutil.copyfile(RAW / "pg1342.epub", DOCS / "pride-and-prejudice.epub")
    make_pdf(DOCS / "varrowmere-water-report.pdf")
    make_docx(DOCS / "council-minutes.docx")
    (DOCS / "field-notes.md").write_text(FIELD_NOTES, encoding="utf-8")
    for p in sorted(DOCS.iterdir()):
        if p.is_file():
            print(f"{p.name:32} {p.stat().st_size:>9,} bytes")


if __name__ == "__main__":
    main()
