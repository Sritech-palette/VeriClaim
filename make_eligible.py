from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

w = PdfWriter()
page = w.add_blank_page(width=612, height=792)
content = b"BT /F1 12 Tf 72 720 Td (Claimant: Priya Nair. Incident 5 days ago. Policy active. Invoice: $1200.) Tj ET"
stream = DecodedStreamObject()
stream._data = content
page[NameObject("/Contents")] = w._add_object(stream)
font = DictionaryObject({
    NameObject("/Type"): NameObject("/Font"),
    NameObject("/Subtype"): NameObject("/Type1"),
    NameObject("/BaseFont"): NameObject("/Helvetica"),
})
page[NameObject("/Resources")] = DictionaryObject({
    NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)})
})
with open("test_eligible.pdf", "wb") as f:
    w.write(f)
print("Updated test_eligible.pdf")
