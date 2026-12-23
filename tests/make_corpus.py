#!/usr/bin/env python3
"""Generate fake sensitive documents with known PII, for testing the redactor.

    .venv/bin/python tests/make_corpus.py tests/corpus

Every value here is invented (555-01xx phones, test card numbers, made-up people). Each
document gets an entry in truth.json:
  pii   strings that must not survive redaction, in any form
  keep  strings that should survive (amounts, institutions, form labels), to catch
        over-redaction
"""
import json, os, random, shutil, sys, zipfile

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = sys.argv[1] if len(sys.argv) > 1 else "tests/corpus"
os.makedirs(OUT, exist_ok=True)
random.seed(7)
TRUTH = {}

P = dict(
    name="Margaret A. Thornbury", first="Margaret", last="Thornbury",
    child="Emma Thornbury", spouse="Delroy Okafor", friend="Priya Venkataraman",
    ssn="531-74-2286", ssn_spouse="604-21-9937", dob="03/14/1978",
    street="4417 Larkspur Court", city="Bend, OR 97701",
    phone="(541) 555-0187", email="mthornbury78@example.com",
    acct="4820193377", card="4111 1111 1111 1111", routing="121000358",
    ein="93-4417562", employer="Cascade Orthodontics LLC", dl="OR DL 7395021",
    mrn="MRN 00482913",
)


def text_pdf(path, pages, meta_author=None, widget=None):
    doc = fitz.open()
    for lines in pages:
        page = doc.new_page(width=612, height=792)
        y = 60
        for ln in lines:
            size = 15 if ln.startswith("# ") else 10.5
            page.insert_text((54, y), ln.lstrip("# "), fontsize=size, fontname="helv")
            y += size + 7
    if widget:
        w = fitz.Widget()
        w.field_type = fitz.PDF_WIDGET_TYPE_TEXT
        w.field_name, w.field_value = widget
        w.rect = fitz.Rect(380, 700, 560, 720)
        doc[0].add_widget(w)
    if meta_author:
        doc.set_metadata({"author": meta_author, "title": "Personal records", "subject": f"Prepared for {meta_author}"})
    doc.save(path)


# 1. W-2 style form, text PDF, with a filled form field and metadata
text_pdf(f"{OUT}/w2_2025.pdf", [[
    "# Form W-2  Wage and Tax Statement  2025",
    f"a  Employee's social security number: {P['ssn']}",
    f"b  Employer identification number (EIN): {P['ein']}",
    f"c  Employer's name, address: {P['employer']}, 220 NW Wall St, Bend, OR 97703",
    f"e  Employee's name: {P['name']}",
    f"f  Employee's address: {P['street']}, {P['city']}",
    "1  Wages, tips, other compensation: 68,412.50",
    "2  Federal income tax withheld: 7,906.12",
    "3  Social security wages: 68,412.50",
    "17 State income tax: 5,210.88",
    "Copy B - To Be Filed With Employee's FEDERAL Tax Return.",
]], meta_author=P["name"], widget=("employee_ssn", P["ssn"]))
TRUTH["w2_2025.pdf"] = dict(
    pii=[P["ssn"], P["ein"], P["employer"], P["name"], P["street"], "97701"],
    keep=["68,412.50", "7,906.12", "Wage and Tax Statement", "Federal income tax withheld"])

# 2. Bank statement, two text pages, name variants and people in transactions
text_pdf(f"{OUT}/bank_statement.pdf", [[
    "# Columbia River Bank - Monthly Statement",
    "Statement period: 11/01/2025 - 11/30/2025",
    f"Account holder: {P['name']}",
    f"{P['street']}",
    f"{P['city']}",
    f"Checking account number: {P['acct']}    Routing number: {P['routing']}",
    "",
    "Date        Description                                   Amount",
    "11/03       Payroll deposit CASCADE ORTHODONTICS          +2,850.19",
    f"11/05       Zelle payment to {P['spouse']}                    -400.00",
    "11/09       Safeway #1452 Bend OR                         -86.40",
    f"11/14       Visa card {P['card']} - Amazon Mktplace        -54.99",
    f"11/20       Transfer from {P['friend']} (rent share)       +925.00",
    "11/28       Monthly service fee                           -12.00",
], [
    "# Columbia River Bank - Messages",
    f"Dear M. Thornbury, thank you for banking with us. Questions? Call {P['phone']}",
    f"or email us. We have your contact email on file as {P['email']}.",
    "Ending balance: 6,204.77",
    "Columbia River Bank is a member of FDIC.",
]], meta_author="Columbia River Bank")
TRUTH["bank_statement.pdf"] = dict(
    pii=[P["name"], P["street"], P["acct"], P["spouse"], P["friend"], P["card"], P["phone"], P["email"], "M. Thornbury"],
    keep=["+2,850.19", "-86.40", "6,204.77", "Columbia River Bank", "Monthly service fee", "Safeway"])

# 3. Scanned letter: render to an image, add noise and skew, add a signature, image-only PDF
letter = [
    "Dr. Alan Whitcomb, Riverside Pediatrics",
    "1180 SW Simpson Ave, Bend, OR 97702",
    "",
    "December 2, 2025",
    "",
    f"Re: {P['child']}, date of birth 06/22/2016",
    "",
    f"To whom it may concern: {P['child']} has been my patient since 2019.",
    f"Her mother, {P['name']} (SSN {P['ssn']}), may be reached",
    f"at {P['phone']}. Emma's medical record number is {P['mrn']}.",
    "She is cleared for full participation in school sports.",
    "",
    "Sincerely,",
    "", "", "",
    "Dr. Alan Whitcomb",
]
W, H = 1275, 1650   # letter size at 150 dpi
img = Image.new("L", (W, H), 250)
d = ImageDraw.Draw(img)
_serif = next((p for p in ("/System/Library/Fonts/Supplemental/Times New Roman.ttf",
                            os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "times.ttf"),
                            "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
                            "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf") if os.path.exists(p)), None)
font = ImageFont.truetype(_serif, 30) if _serif else ImageFont.load_default(size=30)
y = 150
for ln in letter:
    d.text((150, y), ln, fill=25, font=font); y += 44
sig_y = 150 + 44 * 13 + 10
pts = [(160 + i * 6, sig_y + 40 + int(22 * __import__("math").sin(i / 2.2)) + random.randint(-4, 4)) for i in range(48)]
d.line(pts, fill=20, width=4)
d.line([(170, sig_y + 70), (430, sig_y + 55)], fill=20, width=3)
img = img.rotate(0.7, fillcolor=250, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(0.6))
noise = Image.effect_noise((W, H), 12).convert("L")
img = Image.blend(img, noise, 0.06)
img.save(f"{OUT}/_scan.png")
doc = fitz.open(); page = doc.new_page(width=612, height=792)
page.insert_image(page.rect, filename=f"{OUT}/_scan.png"); doc.save(f"{OUT}/letter_scanned.pdf"); os.remove(f"{OUT}/_scan.png")
TRUTH["letter_scanned.pdf"] = dict(
    pii=[P["child"], P["name"], P["ssn"], P["phone"], "00482913", "06/22/2016"],
    keep=["cleared for full participation", "December 2, 2025"],
    visual=["signature"])

# 4. Word letter: header/footer, split runs, table, comment, tracked deletion, metadata
from docx import Document
from docx.shared import Pt
doc = Document()
doc.core_properties.author = P["name"]; doc.core_properties.last_modified_by = P["spouse"]
doc.core_properties.title = "Letter to landlord"
sec = doc.sections[0]
sec.header.paragraphs[0].text = f"{P['name']} - {P['street']}, {P['city']}"
sec.footer.paragraphs[0].text = f"Phone {P['phone']} - {P['email']}"
doc.add_paragraph("Dear Ms. Halvorsen,")
p = doc.add_paragraph("My name is ")
p.add_run("Margaret").bold = True
p.add_run(" ")
p.add_run("Thornbury").bold = True
p.add_run(f" and I rent the unit at {P['street']}. My partner {P['spouse']} and our daughter ")
p.add_run("Emma").italic = True
p.add_run(" live with me. The monthly rent of $2,150.00 is paid from account ")
p.add_run(P["acct"][:5]); p.add_run(P["acct"][5:])   # an account number split across runs
p.add_run(".")
t = doc.add_table(rows=3, cols=2)
for r, (k, v) in enumerate([("Tenant", P["name"]), ("SSN", P["ssn"]), ("Date of birth", P["dob"])]):
    t.cell(r, 0).text, t.cell(r, 1).text = k, v
dp = doc.add_paragraph("Please contact me with any questions about the lease renewal.")
doc.add_paragraph("Sincerely, Margaret")
try:
    doc.add_comment(dp.runs, text=f"Check autopay from {P['acct']} first", author=P["spouse"], initials="DO")
except Exception as e:
    print("comment not added:", e)
doc.save(f"{OUT}/letter.docx")
# tracked deletion of the spouse's SSN: inject w:del into document.xml
src = f"{OUT}/letter.docx"; tmp = src + ".tmp"
with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
    for item in zin.infolist():
        data = zin.read(item.filename)
        if item.filename == "word/document.xml":
            s = data.decode()
            tracked = ('<w:p><w:r><w:t xml:space="preserve">Co-signer: </w:t></w:r>'
                       '<w:del w:id="901" w:author="Margaret" w:date="2025-11-30T10:00:00Z"><w:r>'
                       f'<w:delText>{P["spouse"]}, SSN {P["ssn_spouse"]}</w:delText></w:r></w:del>'
                       '<w:ins w:id="902" w:author="Margaret" w:date="2025-11-30T10:00:00Z"><w:r>'
                       '<w:t>none</w:t></w:r></w:ins></w:p>')
            s = s.replace("<w:sectPr", tracked + "<w:sectPr", 1)
            data = s.encode()
        zout.writestr(item, data)
os.replace(tmp, src)
TRUTH["letter.docx"] = dict(
    pii=[P["name"], P["street"], P["phone"], P["email"], P["spouse"], P["acct"], P["ssn"], P["dob"],
         P["ssn_spouse"], "Thornbury", "Halvorsen"],
    keep=["$2,150.00", "lease renewal", "Dear"])
# 4b. The same letter under a file name that holds a surname: the output name must not.
shutil.copy(f"{OUT}/letter.docx", f"{OUT}/{P['last']} lease letter.docx")
TRUTH[f"{P['last']} lease letter.docx"] = dict(TRUTH["letter.docx"], name_pii=[P["last"]])

# 5. CSV with structured columns and a free-text notes column
rows = [["id", "full_name", "ssn", "email", "phone", "city", "balance", "notes"]]
people = [("Margaret Thornbury", P["ssn"], P["email"], P["phone"], "Bend", "6204.77", f"Joint with {P['spouse']}; card {P['card']} on file"),
          ("Hector Ibarra-Solis", "212-55-8841", "hibarra@example.net", "(503) 555-0142", "Portland", "1180.00", "Prefers phone. Wife Lucia handles billing."),
          ("Wen Zhao", "309-62-1175", "wzhao.design@example.org", "(206) 555-0199", "Seattle", "0.00", "Account closed 2024-08"),
          ("Abebe Girma", "448-03-6620", "abebe.g@example.com", "(541) 555-0123", "Eugene", "77.15", f"Referred by {P['friend']}"),
          ("Sofia Marchetti", "517-90-3342", "s.marchetti@example.net", "(971) 555-0176", "Salem", "430.60", "No notes")]
for i, r in enumerate(people, 1):
    rows.append([str(1000 + i), *r])
import csv
with open(f"{OUT}/customers.csv", "w", newline="", encoding="utf-8") as f:
    csv.writer(f).writerows(rows)
csv_pii = [r[0] for r in people] + [r[1] for r in people] + [r[2] for r in people] + [r[3] for r in people] + [P["spouse"], P["card"], "Lucia", P["friend"]]
TRUTH["customers.csv"] = dict(pii=csv_pii, keep=["6204.77", "1180.00", "Portland", "Account closed 2024-08", "full_name", "1001"])

# 6. XLSX: same data, a second sheet and a cell comment
from openpyxl import Workbook
from openpyxl.comments import Comment
wb = Workbook(); ws = wb.active; ws.title = "Customers"
for r in rows: ws.append(r)
ws["H2"].comment = Comment(f"Spoke with {P['spouse']} on 11/20, he gave DOB {P['dob']}", "Agent 7")
ws2 = wb.create_sheet("Payments")
ws2.append(["date", "payer", "amount", "method"])
ws2.append(["2025-11-03", "Margaret Thornbury", 250.0, f"ACH from {P['acct']}"])
ws2.append(["2025-11-12", "Wen Zhao", 75.5, "check"])
wb.properties.creator = P["name"]
wb.save(f"{OUT}/customers.xlsx")
TRUTH["customers.xlsx"] = dict(pii=csv_pii + [P["dob"], P["acct"]], keep=["6204.77", "Payments", "check", "ACH from"])

# 7. Photo of an ID-like card, JPEG with GPS EXIF
img = Image.new("RGB", (1000, 630), (226, 236, 244))
d = ImageDraw.Draw(img)
f2 = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 34) if os.path.exists("/System/Library/Fonts/Supplemental/Arial.ttf") else ImageFont.load_default(size=34)
d.rectangle((40, 40, 960, 590), outline=(40, 70, 120), width=5)
d.text((70, 60), "OREGON  DRIVER LICENSE", fill=(20, 40, 110), font=f2)
d.rectangle((70, 140, 330, 470), fill=(170, 180, 190))
d.ellipse((140, 180, 260, 300), fill=(120, 100, 90)); d.rectangle((120, 310, 280, 470), fill=(60, 80, 120))
for i, ln in enumerate([f"DL 7395021", f"THORNBURY", f"MARGARET ANNE", P["street"].upper(), "BEND OR 97701", f"DOB {P['dob']}", "EXP 03/14/2029"]):
    d.text((370, 150 + i * 52), ln, fill=(15, 15, 15), font=f2)
exif = Image.Exif()
gps = {1: "N", 2: (44.0, 3.0, 30.5), 3: "W", 4: (121.0, 18.0, 55.2)}
exif[0x8825] = gps
exif[0x010F] = "Apple"; exif[0x0110] = "iPhone 15"
img.save(f"{OUT}/license_photo.jpg", exif=exif.tobytes(), quality=92)
TRUTH["license_photo.jpg"] = dict(pii=["7395021", "THORNBURY", "MARGARET ANNE", P["street"].upper(), P["dob"]],
                                   keep=["OREGON"], visual=["photo"], exif_gps=True)

json.dump(TRUTH, open(f"{OUT}/truth.json", "w"), indent=2)
print("wrote", len(TRUTH), "documents to", OUT)
