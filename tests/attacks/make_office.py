#!/usr/bin/env python3
"""Attack cases -- Word, Excel, CSV and image files: one folder per case with truth.json."""
import io, json, os, random, re, shutil, sys, zipfile

import openpyxl, piexif
from docx import Document
from docx.shared import Pt
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation
from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

OUT = sys.argv[1]
random.seed(5)
_WIN = os.environ.get("WINDIR", r"C:\Windows")
ARIAL = next((p for p in ("/System/Library/Fonts/Supplemental/Arial.ttf", os.path.join(_WIN, "Fonts", "arial.ttf"),
                          "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans.ttf",
                          "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
                          "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf") if os.path.isfile(p)), None)
if ARIAL is None:
    sys.exit("no font found; on Linux install fonts-dejavu-core")
P = dict(name="Rosalind K. Achterberg", first="Rosalind", last="Achterberg", spouse="Tobias Achterberg",
         child="Lena Achterberg", doctor="Imani Okonkwo-Reyes", ssn="457-82-1093", ssn2="512-66-3048",
         dob="11/02/1981", child_dob="04/19/2014", street="7720 Quillmont Drive", city="Duluth, MN 55803",
         phone="(218) 555-0164", email="r.achterberg@example.org", acct="3307714692",
         card="5555 5555 5555 4444", routing="091000019", member="XKZ884213977", user="rachterberg")


def case(name, ext, secrets, keep, name_secrets=()):
    d = os.path.join(OUT, name); os.makedirs(d, exist_ok=True)
    json.dump({"secrets": secrets, "keep": keep, "name_secrets": list(name_secrets)}, open(os.path.join(d, "truth.json"), "w"), indent=1)
    return os.path.join(d, name + ext)


def text_image(lines, size=(1000, 640), fs=34, bg="white", fg=(25, 25, 25)):
    im = Image.new("RGB", size, bg); d = ImageDraw.Draw(im); f = ImageFont.truetype(ARIAL, fs); y = 40
    for ln in lines:
        d.text((40, y), ln, fill=fg, font=f); y += fs + 16
    return im


def jpeg(im, **kw):
    b = io.BytesIO(); im.save(b, "JPEG", quality=88, **kw); return b.getvalue()


def zip_edit(path, edits, adds):
    """edits: {member: fn(str)->str}; adds: {member: bytes}"""
    tmp = path + ".tmp"
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for it in zin.infolist():
            if it.filename in adds:
                continue
            data = zin.read(it.filename)
            if it.filename in edits:
                data = edits[it.filename](data.decode("utf-8")).encode("utf-8")
            zout.writestr(it, data)
        for n, b in adds.items():
            zout.writestr(n, b)
    os.replace(tmp, path)


def small_xlsx(rows):
    wb = openpyxl.Workbook(); ws = wb.active
    for r in rows:
        ws.append(r)
    b = io.BytesIO(); wb.save(b); return b.getvalue()


# ------------------------------------------------------------------ B1 Word: every hiding place
secrets = [P["name"], P["spouse"], P["child"], P["ssn"], P["ssn2"], P["email"], P["card"], P["child_dob"],
           P["street"], P["user"], P["acct"]]
keep = ["Policy renewal", "Coverage summary", "premium"]
path = case("b01_docx_hidden_parts", ".docx", secrets, keep)
doc = Document()
sec = doc.sections[0]; sec.different_first_page_header_footer = True
sec.first_page_header.paragraphs[0].text = f"Confidential - SSN {P['ssn']}"
doc.add_heading("Policy renewal", 1)
p = doc.add_paragraph("Policy holder: ")
r = p.add_run("Rosa"); r.bold = True
r = p.add_run("lind K. Achter"); r.italic = True
p.add_run("berg")
doc.add_paragraph("Coverage summary: the annual premium is $1,420.00.")
doc.add_paragraph(f"Joint holder\u00a0{P['spouse'].replace(' ', chr(0xa0))}\u2019s card {P['card']} is on file.")
doc.add_paragraph("PLACEHOLDER_FIELD")
doc.add_paragraph("PLACEHOLDER_TEXTBOX")
doc.add_paragraph("PLACEHOLDER_SDT")
doc.add_paragraph("PLACEHOLDER_TRACKED")
doc.add_paragraph("PLACEHOLDER_COMMENT")
doc.add_paragraph("PLACEHOLDER_FOOTNOTE")
doc.core_properties.author = P["name"]; doc.core_properties.last_modified_by = P["spouse"]
doc.core_properties.comments = f"Prepared for {P['name']}"
doc.add_picture(io.BytesIO(jpeg(text_image([P["name"], f"DOB {P['dob']}"], size=(600, 220)),
                                exif=piexif.dump({"GPS": {piexif.GPSIFD.GPSLatitudeRef: b"N", piexif.GPSIFD.GPSLatitude: ((46, 1), (47, 1), (0, 1))}}))))
doc.save(path)
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
fld = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> HYPERLINK "mailto:r.achter</w:instrText></w:r>'
       '<w:r><w:instrText xml:space="preserve">berg@example.org" </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
       '<w:r><w:t>Email the holder</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
       '<w:hyperlink r:id="rIdMail"><w:r><w:t>Contact</w:t></w:r></w:hyperlink></w:p>')
tbx = ('<w:p><w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="wps">'
       '<w:drawing><wp:anchor xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="2" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">'
       '<wp:simplePos x="0" y="0"/><wp:positionH relativeFrom="column"><wp:posOffset>0</wp:posOffset></wp:positionH><wp:positionV relativeFrom="paragraph"><wp:posOffset>0</wp:posOffset></wp:positionV>'
       '<wp:extent cx="2400000" cy="400000"/><wp:wrapNone/><wp:docPr id="77" name="Text Box 1" descr="Holder ID card"/>'
       '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
       '<wps:wsp xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="2400000" cy="400000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></wps:spPr>'
       f'<wps:txbx><w:txbxContent><w:p><w:r><w:t>Account {P["acct"]}</w:t></w:r></w:p></w:txbxContent></wps:txbx><wps:bodyPr/></wps:wsp></a:graphicData></a:graphic></wp:anchor></w:drawing>'
       f'</mc:Choice><mc:Fallback><w:pict><v:shape xmlns:v="urn:schemas-microsoft-com:vml" style="width:180pt;height:30pt"><v:textbox><w:txbxContent><w:p><w:r><w:t>Account {P["acct"]}</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>')
sdt = ('<w:sdt><w:sdtPr><w:alias w:val="Holder"/><w:tag w:val="holder"/><w:dataBinding w:xpath="/root/holder" w:storeItemID="{11111111-2222-3333-4444-555555555555}"/></w:sdtPr>'
       f'<w:sdtContent><w:p><w:r><w:t>{P["name"]}</w:t></w:r></w:p></w:sdtContent></w:sdt>')
trk = ('<w:p><w:ins w:id="91" w:author="Rosalind Achterberg" w:date="2026-01-02T00:00:00Z"><w:r><w:t>Renewal accepted. </w:t></w:r></w:ins>'
       f'<w:del w:id="92" w:author="Tobias Achterberg" w:date="2026-01-02T00:00:00Z"><w:r><w:delText>Old SSN {P["ssn2"]}</w:delText></w:r></w:del>'
       '<w:r><w:rPr><w:b/><w:rPrChange w:id="93" w:author="Tobias Achterberg" w:date="2026-01-02T00:00:00Z"><w:rPr/></w:rPrChange></w:rPr><w:t>Signed.</w:t></w:r></w:p>')
cmt = ('<w:p><w:commentRangeStart w:id="5"/><w:r><w:t>Dependent details attached.</w:t></w:r><w:commentRangeEnd w:id="5"/>'
       '<w:r><w:commentReference w:id="5"/></w:r></w:p>')
fn = '<w:p><w:r><w:t>See note.</w:t></w:r><w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="2"/></w:r></w:p>'
def edit_doc(x):
    x = x.replace("<w:p><w:r><w:t>PLACEHOLDER_FIELD</w:t></w:r></w:p>", fld)
    x = x.replace("<w:p><w:r><w:t>PLACEHOLDER_TEXTBOX</w:t></w:r></w:p>", tbx)
    x = x.replace("<w:p><w:r><w:t>PLACEHOLDER_SDT</w:t></w:r></w:p>", sdt)
    x = x.replace("<w:p><w:r><w:t>PLACEHOLDER_TRACKED</w:t></w:r></w:p>", trk)
    x = x.replace("<w:p><w:r><w:t>PLACEHOLDER_COMMENT</w:t></w:r></w:p>", cmt)
    x = x.replace("<w:p><w:r><w:t>PLACEHOLDER_FOOTNOTE</w:t></w:r></w:p>", fn)
    assert "PLACEHOLDER" not in x, "placeholder left"
    return x
def edit_rels(x):
    return x.replace("</Relationships>",
        '<Relationship Id="rIdMail" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="mailto:r.achterberg@example.org" TargetMode="External"/>'
        '<Relationship Id="rIdCmt" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>'
        '<Relationship Id="rIdPeople" Type="http://schemas.microsoft.com/office/2011/relationships/people" Target="people.xml"/>'
        '<Relationship Id="rIdFn" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>'
        '<Relationship Id="rIdEmb" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/package" Target="embeddings/Microsoft_Excel_Worksheet.xlsx"/>'
        '<Relationship Id="rIdGlos" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/glossaryDocument" Target="glossary/document.xml"/>'
        '<Relationship Id="rIdCx" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/customXml" Target="../customXml/item1.xml"/>'
        "</Relationships>")
def edit_settings(x):
    x = x.replace("</w:settings>", f'<w:attachedTemplate r:id="rIdTpl"/><w:docVars><w:docVar w:name="clientName" w:val="{P["name"]}"/></w:docVars></w:settings>')
    if "xmlns:r=" not in x:
        x = x.replace("<w:settings ", '<w:settings xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ', 1)
    return x
def edit_ct(x):
    return x.replace("</Types>",
        '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
        '<Override PartName="/word/people.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.people+xml"/>'
        '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
        '<Override PartName="/word/glossary/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.glossary+xml"/>'
        '<Default Extension="xlsx" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"/>'
        '<Override PartName="/docProps/custom.xml" ContentType="application/vnd.openxmlformats-officedocument.custom-properties+xml"/>'
        "</Types>")
def edit_pkg_rels(x):
    return x.replace("</Relationships>",
        '<Relationship Id="rIdThumb" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail" Target="docProps/thumbnail.jpeg"/>'
        '<Relationship Id="rIdCust" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties" Target="docProps/custom.xml"/>'
        "</Relationships>")
def edit_app(x):
    return re.sub(r"<Company>.*?</Company>|</Properties>", lambda m: "" if m.group().startswith("<Company") else "<Company>Northstar Lakes Dental PLLC</Company></Properties>", x)
comments = (f'<w:comments {W}><w:comment w:id="5" w:author="Tobias Achterberg" w:initials="TA" w:date="2026-01-03T00:00:00Z">'
            f'<w:p><w:r><w:t>Check Lena\u2019s DOB {P["child_dob"]} with {P["child"]}</w:t></w:r></w:p></w:comment></w:comments>')
people = ('<w15:people xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml"><w15:person w15:author="Tobias Achterberg">'
          '<w15:presenceInfo w15:providerId="Windows Live" w15:userId="tobias.achterberg@example.org"/></w15:person></w15:people>')
footnotes = (f'<w:footnotes {W}><w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
             f'<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
             f'<w:footnote w:id="2"><w:p><w:r><w:t>Spouse {P["spouse"]} signs as co-owner.</w:t></w:r></w:p></w:footnote></w:footnotes>')
glossary = (f'<w:glossaryDocument {W}><w:docParts><w:docPart><w:docPartPr><w:name w:val="Signature block"/></w:docPartPr>'
            f'<w:docPartBody><w:p><w:r><w:t>{P["name"]}, {P["street"]}, {P["city"]}</w:t></w:r></w:p></w:docPartBody></w:docPart></w:docParts></w:glossaryDocument>')
custom = ('<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
          f'<property fmtid="{{D5CDD505-2E9C-101B-9397-08002B2CF9AE}}" pid="2" name="Client"><vt:lpwstr>{P["name"]}</vt:lpwstr></property></Properties>')
settings_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 f'<Relationship Id="rIdTpl" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate" Target="file:///C:\\Users\\{P["user"]}\\AppData\\Roaming\\Microsoft\\Templates\\Normal.dotm" TargetMode="External"/></Relationships>')
customxml = f'<root><holder>{P["name"]}</holder></root>'
emb = small_xlsx([["Holder", "SSN", "Account"], [P["name"], P["ssn"], P["acct"]]])
thumb = jpeg(text_image([P["name"], f"SSN {P['ssn']}", "Policy renewal"], size=(400, 300), fs=24))
zip_edit(path, {"word/document.xml": edit_doc, "word/_rels/document.xml.rels": edit_rels, "word/settings.xml": edit_settings,
                "[Content_Types].xml": edit_ct, "_rels/.rels": edit_pkg_rels, "docProps/app.xml": edit_app},
         {"word/comments.xml": comments.encode(), "word/people.xml": people.encode(), "word/footnotes.xml": footnotes.encode(),
          "word/glossary/document.xml": glossary.encode(), "docProps/custom.xml": custom.encode(),
          "word/_rels/settings.xml.rels": settings_rels.encode(), "customXml/item1.xml": customxml.encode(),
          "word/embeddings/Microsoft_Excel_Worksheet.xlsx": emb, "docProps/thumbnail.jpeg": thumb})
Document(path)  # still opens

# ------------------------------------------------------------------ C1 Excel: every hiding place
secrets = [P["name"], P["spouse"], P["child"], P["doctor"], P["ssn"], P["ssn2"], P["acct"], P["card"], P["member"],
           P["user"], P["email"], "457821093", "2185550164", P["dob"]]
keep = ["Payments", "Safeway", "Shell", "Amazon", "Amount", "Description"]
path = case("c01_xlsx_hidden_parts", ".xlsx", secrets, keep)
wb = openpyxl.Workbook()
ws = wb.active; ws.title = "Payments"
ws.append(["Date", "Description", "Amount", "Method"])
merchants = ["Safeway", "Shell", "Amazon", "Costco", "Target", "Xcel Energy", "Netflix", "Spotify"]
for i in range(1, 60):
    desc = random.choice(merchants)
    if i == 31: desc = f"Zelle to {P['spouse']}"
    if i == 44: desc = f"Venmo from {P['doctor']}"
    if i == 52: desc = f"refund for {P['child'].lower()}"
    ws.append([f"2025-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}", desc, round(random.uniform(5, 300), 2), random.choice(["card", "check", "ACH"])])
ws.row_dimensions[20].hidden = True
ws["F20"] = f"old card {P['card']}"
ws.column_dimensions["F"].hidden = True
ws.oddHeader.left.text = f"Prepared for {P['name']}"
ws.oddFooter.right.text = f"Member {P['member']}"
dv = DataValidation(type="list", formula1=f'"{P["spouse"]},{P["child"]}"'); ws.add_data_validation(dv); dv.add("H2")
ws["H2"] = P["spouse"]
ws["B2"].comment = Comment(f"Ask {P['spouse']} about this", P["spouse"])
ws["J2"] = "Email"; ws["J2"].hyperlink = f"mailto:{P['email']}"
s2 = wb.create_sheet(P["name"].replace(".", ""))
s2.append(["Field", "Value"]); s2.append(["SSN", 457821093]); s2.append(["Phone", 2185550164]); s2.append(["Account", int(P["acct"])])
ws["L2"] = f"='{s2.title}'!B2"
hid = wb.create_sheet("Notes"); hid.sheet_state = "hidden"; hid.append(["Spouse SSN", P["ssn2"]]); hid.append(["DOB", P["dob"]])
vh = wb.create_sheet("Old"); vh.sheet_state = "veryHidden"; vh.append(["Card", P["card"]])
from openpyxl.workbook.defined_name import DefinedName
dn = DefinedName("Owner", attr_text=f'"{P["name"]}"')
try:
    wb.defined_names["Owner"] = dn
except TypeError:
    wb.defined_names.append(dn)
wb.properties.creator = P["name"]; wb.properties.lastModifiedBy = P["spouse"]
wb.save(path)
pcd = ('<pivotCacheDefinition xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rId1" refreshOnLoad="0" recordCount="2">'
       '<cacheSource type="worksheet"><worksheetSource ref="A1:C3" sheet="Payments"/></cacheSource><cacheFields count="2">'
       f'<cacheField name="Holder" numFmtId="0"><sharedItems count="2"><s v="{P["name"]}"/><s v="{P["spouse"]}"/></sharedItems></cacheField>'
       '<cacheField name="SSN" numFmtId="0"><sharedItems containsNumber="1" containsInteger="1" count="2"><n v="457821093"/><n v="512663048"/></sharedItems></cacheField>'
       '</cacheFields></pivotCacheDefinition>')
pcr = ('<pivotCacheRecords xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="2">'
       f'<r><x v="0"/><n v="457821093"/></r><r><x v="1"/><s v="{P["ssn2"]}"/></r></pivotCacheRecords>')
pcr_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/pivotCacheRecords" Target="pivotCacheRecords1.xml"/></Relationships>')
ext = ('<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
       '<externalBook r:id="rId1"><sheetNames><sheetName val="Taxes"/></sheetNames><sheetDataSet><sheetData sheetId="0">'
       f'<row r="1"><cell r="A1" t="str"><v>{P["child"]}</v></cell></row></sheetData></sheetDataSet></externalBook></externalLink>')
ext_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLinkPath" Target="file:///C:\\Users\\{P["user"]}\\Desktop\\taxes2025.xlsx" TargetMode="External"/></Relationships>')
tc = ('<ThreadedComments xmlns="http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments">'
      f'<threadedComment ref="B3" dT="2026-01-01T00:00:00.00" personId="{{AAAAAAAA-0000-0000-0000-000000000001}}" id="{{BBBBBBBB-0000-0000-0000-000000000001}}"><text>Card {P["card"]} was replaced</text></threadedComment></ThreadedComments>')
persons = ('<personList xmlns="http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments">'
           f'<person displayName="{P["spouse"]}" id="{{AAAAAAAA-0000-0000-0000-000000000001}}" userId="{P["email"]}" providerId="AD"/></personList>')
def wb_edit(x):
    root = re.match(r"(?:<\?xml[^>]*>\s*)?<workbook[^>]*>", x).group()
    if "xmlns:r=" not in root:
        x = x.replace("<workbook ", '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ', 1)
    return x.replace("</workbook>", '<pivotCaches><pivotCache cacheId="1" r:id="rIdPc"/></pivotCaches><externalReferences><externalReference r:id="rIdExt"/></externalReferences></workbook>') \
        if "<pivotCaches" not in x else x
def wb_rels(x):
    return x.replace("</Relationships>",
        '<Relationship Id="rIdPc" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/pivotCacheDefinition" Target="pivotCache/pivotCacheDefinition1.xml"/>'
        '<Relationship Id="rIdExt" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLink" Target="externalLinks/externalLink1.xml"/>'
        '<Relationship Id="rIdPer" Type="http://schemas.microsoft.com/office/2017/10/relationships/person" Target="persons/person.xml"/>'
        "</Relationships>")
def ct(x):
    return x.replace("</Types>",
        '<Override PartName="/xl/pivotCache/pivotCacheDefinition1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.pivotCacheDefinition+xml"/>'
        '<Override PartName="/xl/pivotCache/pivotCacheRecords1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.pivotCacheRecords+xml"/>'
        '<Override PartName="/xl/externalLinks/externalLink1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.externalLink+xml"/>'
        '<Override PartName="/xl/threadedComments/threadedComment1.xml" ContentType="application/vnd.ms-excel.threadedcomments+xml"/>'
        '<Override PartName="/xl/persons/person.xml" ContentType="application/vnd.ms-excel.person+xml"/>'
        '<Override PartName="/docProps/thumbnail.jpeg" ContentType="image/jpeg"/>'
        "</Types>")
def pkg(x):
    return x.replace("</Relationships>", '<Relationship Id="rIdThumb" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail" Target="docProps/thumbnail.jpeg"/></Relationships>')
zip_edit(path, {"xl/workbook.xml": wb_edit, "xl/_rels/workbook.xml.rels": wb_rels, "[Content_Types].xml": ct, "_rels/.rels": pkg},
         {"xl/pivotCache/pivotCacheDefinition1.xml": pcd.encode(), "xl/pivotCache/pivotCacheRecords1.xml": pcr.encode(),
          "xl/pivotCache/_rels/pivotCacheDefinition1.xml.rels": pcr_rels.encode(), "xl/externalLinks/externalLink1.xml": ext.encode(),
          "xl/externalLinks/_rels/externalLink1.xml.rels": ext_rels.encode(), "xl/threadedComments/threadedComment1.xml": tc.encode(),
          "xl/persons/person.xml": persons.encode(),
          "docProps/thumbnail.jpeg": jpeg(text_image([P["name"], f"SSN {P['ssn']}"], size=(400, 300), fs=24))})
openpyxl.load_workbook(path)

# ------------------------------------------------------------------ C2 crypto earnings workbook
def bech32_polymod(values):
    G = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]; chk = 1
    for v in values:
        b = chk >> 25; chk = (chk & 0x1ffffff) << 5 ^ v
        for i in range(5):
            chk ^= G[i] if ((b >> i) & 1) else 0
    return chk
def bech32_addr(hrp="bc"):
    CH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
    data = [0] + [random.randrange(32) for _ in range(32)]
    hv = [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]
    pm = bech32_polymod(hv + data + [0] * 6) ^ 1
    return hrp + "1" + "".join(CH[d] for d in data + [(pm >> 5 * (5 - i)) & 31 for i in range(6)])
btc = bech32_addr(); btc2 = bech32_addr()
eth = "0x" + "".join(random.choice("0123456789abcdef") for _ in range(40))
tx = "0x" + "".join(random.choice("0123456789abcdef") for _ in range(64))
secrets = [P["name"], btc, btc2, eth, tx, P["email"]]
keep = ["Staking", "BTC", "ETH", "Coinbase", "Proceeds"]
path = case("c02_crypto_earnings", ".xlsx", secrets, keep, name_secrets=[P["last"]])
wb = openpyxl.Workbook(); ws = wb.active; ws.title = "2025 Gains"
ws.append([f"Crypto gains and income 2025 - {P['name']} ({P['email']})"])
ws.append(["Date", "Type", "Asset", "Amount", "Proceeds USD", "Cost basis", "Wallet", "Tx hash", "Notes"])
for i in range(40):
    kind = random.choice(["Sell", "Staking", "Buy", "Send"])
    ws.append([f"2025-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}", kind, random.choice(["BTC", "ETH", "SOL"]), round(random.uniform(0.01, 2), 6),
               round(random.uniform(50, 9000), 2), round(random.uniform(40, 8000), 2), random.choice([btc, btc2, eth]),
               tx if i == 7 else "", "Staking reward via Coinbase" if kind == "Staking" else ("Sent to my cold wallet " + btc2 if i == 12 else "")])
os.makedirs(os.path.dirname(path), exist_ok=True)
wb.save(path)
shutil.move(path, os.path.join(os.path.dirname(path), f"{P['last']} crypto 2025.xlsx"))

# ------------------------------------------------------------------ E CSV variants
def write_csv(name, rows, enc, delim=",", secrets=(), keep=(), bom=False):
    path = case(name, ".csv", list(secrets), list(keep))
    text = "\r\n".join(delim.join(f'"{c}"' if delim in str(c) else str(c) for c in r) for r in rows) + "\r\n"
    data = text.encode(enc)
    if bom and enc == "utf-16-le":
        data = b"\xff\xfe" + data
    open(path, "wb").write(data)
rows = [["name", "ssn", "dob", "phone"], [P["name"], P["ssn"], P["dob"], P["phone"]], [P["spouse"], P["ssn2"], "07/30/1979", "+1 218 555 0199"]]
write_csv("e01_utf16_csv", rows, "utf-16-le", secrets=[P["name"], P["ssn"], P["spouse"], P["ssn2"], "218 555 0199"], keep=["name", "ssn"], bom=True)
rows = [["Nom", "Montant", "Bénéficiaire"], ["Virement", "1 250,00", "José Müller-Peña"], ["Loyer", "980,00", "Zoë Faßbender"]]
write_csv("e02_semicolon_cp1252", rows, "cp1252", ";", secrets=["José Müller-Peña", "Zoë Faßbender"], keep=["Virement", "Loyer", "Montant"])
rows = [["Date", "Description", "Amount", "Memo"]]
for i in range(45):
    rows.append([f"2025-03-{(i % 28) + 1:02d}", random.choice(merchants), f"{random.uniform(4, 200):.2f}", ""])
rows[33] = ["2025-03-21", f"ZELLE TO {P['spouse'].upper()}", "300.00", "rent split"]
rows[40] = ["2025-03-27", "Venmo", "45.00", f"dinner w/ {P['child'].lower()} and {P['doctor']}"]
rows[41] = ["2025-03-28", "Call back", "0.00", "call +1 (218) 555-0164"]
write_csv("e03_bank_export", rows, "utf-8", secrets=[P["spouse"].upper(), P["child"].lower(), P["doctor"], "218) 555-0164"],
          keep=["Safeway", "rent split", "Description"])
rows = [["You can use this transaction report to inform your likely tax obligations."], ["Transactions"], [f"User", P["name"], "5f2c9a3e1b7d4e8fa6c0d91b"],
        ["Timestamp", "Transaction Type", "Asset", "Quantity Transacted", "Spot Price Currency", "Spot Price at Transaction", "Subtotal", "Total (inclusive of fees and/or spread)", "Fees and/or Spread", "Notes"]]
for i in range(20):
    t = random.choice(["Buy", "Sell", "Send", "Receive", "Staking Income"])
    note = {"Send": f"Sent 0.0{i} BTC to {btc}", "Receive": f"Received 0.5 ETH from {eth}"}.get(t, f"{t} 0.1 ETH")
    rows.append([f"2025-0{(i % 9) + 1}-1{i % 9}T10:0{i % 9}:00Z", t, "BTC" if "BTC" in note else "ETH", "0.1", "USD", "2,300.00", "230.00", "232.50", "2.50", note])
write_csv("e04_coinbase_csv", rows, "utf-8", secrets=[P["name"], btc, eth, "5f2c9a3e1b7d4e8fa6c0d91b"], keep=["Staking Income", "Spot Price Currency"])

# ------------------------------------------------------------------ D images
lic = text_image(["MINNESOTA DRIVER LICENSE", f"DL A{P['ssn'][:3]}-882-104-551", "ACHTERBERG", "ROSALIND K", P["street"].upper(), f"DOB {P['dob']}"], size=(1200, 720), fs=40)
thumb = lic.copy(); thumb.thumbnail((160, 120))
tb = io.BytesIO(); thumb.save(tb, "JPEG")
exif = piexif.dump({"0th": {piexif.ImageIFD.Make: b"Apple", piexif.ImageIFD.Model: b"iPhone 15", piexif.ImageIFD.Artist: P["name"].encode()},
                    "GPS": {piexif.GPSIFD.GPSLatitudeRef: b"N", piexif.GPSIFD.GPSLatitude: ((46, 1), (47, 1), (1234, 100))},
                    "thumbnail": tb.getvalue()})
path = case("d01_license_exif_thumb", ".jpg", ["ACHTERBERG", "ROSALIND K", P["street"].upper(), P["dob"], "A457-882-104-551", P["name"]], ["MINNESOTA"])
lic.save(path, "JPEG", quality=90, exif=exif)
pi = PngImagePlugin.PngInfo(); pi.add_text("Author", P["name"]); pi.add_text("Comment", f"SSN {P['ssn']}")
path = case("d02_png_text_chunks", ".png", [P["name"], P["ssn"], P["acct"]], ["Balance"])
text_image(["Online banking", f"Checking ...{P['acct'][-4:]}  Account {P['acct']}", "Balance $8,214.55"]).save(path, pnginfo=pi)
p1 = text_image(["Page 1 of 2", "Policy summary", "Coverage: Homeowners"]); p2 = text_image(["Page 2 of 2", f"Insured {P['name']}", f"SSN {P['ssn']}"])
path = case("d03_multipage_tiff", ".tiff", [P["name"], P["ssn"]], ["Policy summary"])
p1.save(path, save_all=True, append_images=[p2], compression="tiff_lzw")
rot = text_image([f"Patient {P['name']}", f"Member {P['member']}", f"DOB {P['dob']}", "Copay $25.00"]).rotate(-90, expand=True)
path = case("d04_exif_rotated", ".jpg", [P["name"], P["member"], P["dob"]], ["Copay"])
rot.save(path, "JPEG", quality=90, exif=piexif.dump({"0th": {piexif.ImageIFD.Orientation: 6}}))
import pillow_heif
path = case("d05_heic_exif", ".heic", [P["name"], P["phone"]], ["Invoice"])
hi = text_image(["Invoice", f"Bill to {P['name']}", f"Phone {P['phone']}"])
pillow_heif.from_pillow(hi).save(path, quality=85, exif=piexif.dump({"0th": {piexif.ImageIFD.Artist: P["name"].encode()}, "GPS": {piexif.GPSIFD.GPSLatitudeRef: b"N"}}))
light = text_image(["Statement", f"Account holder {P['name']}", "Balance $2,001.10"], fg=(185, 185, 185))
path = case("d06_light_gray_text", ".png", [P["name"]], ["Statement"])
light.save(path)
print("made office/csv/image cases:", len(os.listdir(OUT)))
