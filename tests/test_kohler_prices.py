"""1.78.0 — Kohler's price list uploaded on the Pricing Sheet (the user, Dec 11, 2026: "on the pricing sheet id like to be able to uplaod
this document to add / update kohler generator pricing to the sheet"). Review first; Apply writes only the ticked rows."""
import io
import os
import re
import sys
import zipfile
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402


def col(n):
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def make_xlsx(sheets):
    """A minimal .xlsx in Kohler's layout (inline strings and numbers)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        sheet_tags, rels = [], []
        for i, (name, rows) in enumerate(sheets.items(), 1):
            sheet_tags.append(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>')
            rels.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
            body = []
            for r, row in enumerate(rows, 1):
                cells = []
                for c, value in enumerate(row):
                    if value is None or value == "":
                        continue
                    ref = f"{col(c)}{r}"
                    if isinstance(value, (int, float)):
                        cells.append(f'<c r="{ref}"><v>{value}</v></c>')
                    else:
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>')
                body.append(f'<row r="{r}">{"".join(cells)}</row>')
            z.writestr(f"xl/worksheets/sheet{i}.xml", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                       + "".join(body) + "</sheetData></worksheet>")
        z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + "".join(sheet_tags) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(rels) + "</Relationships>")
    return buf.getvalue()


GEN_HEAD = ["Specification #", "Description", "Standby (kW)", "LCB (Amp)", "Net Price", "List Price", "MSRP", "MAP"]
BOOK = {
    "US Generators": [[], ["", "", "", "", "", "", "", "Residential Price List"], [], [], [], GEN_HEAD, ["RESIDENTIAL GENERATOR PRICE LIST"],
                      ["AIR-COOLED AUTOMATIC STANDBY GENERATOR, NG/LP"],
                      ["14RCA-QS6", "14RCA, 1 PH, 240V, cUL/US, CSA", 14, 70, 0, 6213, 5098, 4999],
                      ["20RCA-QS6", "20RCA, 1 PH, 240V, cUL/US, CSA", 20, 100, 0, 7331, 6016, 5899],
                      ["26RCA-QS6", "26RCA, 1 PH, 240V, cUL/US, CSA", 26, 110, 0, 9000, 7400, 7200]],
    "US ATS": [[], [], [], [], [], ["Specification #", "Amps", "Phase", "Voltage", "Poles/Wire", "Encl Type", "Encl Material", "Load Center", "Service Entrance",
                                    "UL", "cUL", "CSA", "Combined", "Compatible", "Net Price", "List Price", "MSRP", "MAP"],
               ["RESIDENTIAL ATS PRICE LIST"],
               ["RXT-JFNC-200ASEQS5", 200, "1Ph", "240V", "2Pole/3Wire", "NEMA 3R", "Aluminum", "", "X", "X", "", "", "X", "", 0, 1186, 969, 949]],
    "CAN Generators": [[], [], [], [], [], GEN_HEAD, ["14RCA-QS6", "14RCA (Canada)", 14, 70, 0, 9999, 9999, 9999]],
    "Generator_Accessories": [[], [], [], [], [], [], [], [], ["Part Number", "Description", "Net Price* Does Not Include Freight", "List Price", "MSRP", "MAP"],
                              ["GM86369-KP1-QS", "Circuit Breaker Kit - 20kW (100 Amp)", 0, 428.58, 395.58, 375.44],
                              ["GM125430", "Cellular Kit Data Renewal - 1 Year *mulitplier does not apply*", 70, "See Net Price"]],
    "Aftermarket_Parts ": [[], [], [], [], [], [], ["Material #", "Description", "Net Price* Does Not Include Freight", "List Price", "Weight"],
                           ["226691", "Kit, gas regulator", 0, 308.18, 1], ["151771", "Elbow, pipe", 0, 32.58, 1.4]],
}

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
data = make_xlsx(BOOK)

import pricelists  # noqa: E402

rows = pricelists.kohler_rows(pricelists.read_xlsx(data))
kinds = {r["part"]: r["kind"] for r in rows}
check(kinds == {"14RCA-QS6": "generator", "20RCA-QS6": "generator", "26RCA-QS6": "generator", "RXT-JFNC-200ASEQS5": "ats",
                "GM86369-KP1-QS": "accessory", "GM125430": "accessory", "226691": "part", "151771": "part"},
      "every US generator, switch, accessory and part is read; headings and Canada's tab are not")
gen = next(r for r in rows if r["part"] == "20RCA-QS6")
check(gen["name"] == "Kohler 20 kW generator 20RCA, 1 PH, 240V, cUL/US, CSA (20RCA-QS6)" and gen["list"] == 7331 and gen["msrp"] == 6016,
      "a generator is named with its size and part number, with its prices")
ats = next(r for r in rows if r["kind"] == "ats")
check(ats["name"] == "Kohler 200A automatic transfer switch service entrance, 1Ph 240V (RXT-JFNC-200ASEQS5)", "a switch is named by its amps")
check(pricelists.pick_price(gen, "list", 0.6) == 4398.6 and pricelists.pick_price(gen, "net", 1) is None, "List × multiplier; an empty Net gives nothing")
try:
    pricelists.read_xlsx(b"not a workbook")
    check(False, "a file that is not a workbook is refused")
except pricelists.PriceListError as error:
    check("could not be read" in str(error), "a file that is not a workbook is refused with a reason")

with app.app_context():
    old = m.PriceItem(name="Kohler 20kW generator", lookup_key="kohler 20kw generator", category="Generators", unit="ea", price=5000, labor_hours_per_unit=8)
    old.supplier_parts.append(m.SupplierPartNumber(supplier="Kohler", part_number="20RCA-QS6"))
    part = m.PriceItem(name="Kohler gas regulator kit (226691)", lookup_key="kohler gas regulator kit (226691)", category="Gen parts", unit="ea", price=300)
    same = m.PriceItem(name="Kohler 14RCA", lookup_key="kohler 14rca", category="Generators", unit="ea", price=3727.8, cooper_part_number="14RCA-QS6")
    db.session.add_all([old, part, same]); db.session.commit()
    old_id, part_id, same_id = old.id, part.id, same.id

page = owner.get("/quoting/pricing").get_data(as_text=True)
check('id="kohler"' in page and 'name="price_list"' in page and 'name="multiplier"' in page, "the Pricing Sheet has Upload Kohler's price list")

r = owner.post("/quoting/pricing/kohler", data=dict(CSRF, column="list", multiplier="0.6", parts="existing", price_list=(io.BytesIO(data), "Kohler price list.xlsx")),
               content_type="multipart/form-data")
check(r.status_code == 302 and "/quoting/pricing/kohler/" in r.headers["Location"], "uploading goes to the review")
review = r.headers["Location"]
token = review.rstrip("/").split("/")[-1]
with app.app_context():
    check(db.session.get(m.PriceItem, old_id).price == 5000 and m.PriceItem.query.count() == 3, "nothing is changed by the upload itself")
page = owner.get(review).get_data(as_text=True)
check("<b>4</b> to add" in page and "<b>2</b> price changes" in page and "<b>1</b> already at this price" in page and "<b>1</b> aftermarket parts not on your sheet" in page,
      "the review counts: 4 new, 2 changes, 1 the same, 1 aftermarket part left out")
check("$4,398.60" in page and "Kohler 20kW generator" in page and "$5,000.00" in page, "a change shows the item, its price now and the new one (List × 0.6)")
check("$70.00" in page, "a row priced only by Net keeps Kohler's Net (the multiplier does not apply)")
check("151771" not in page.split('id="kohler-new"')[1], "an aftermarket part not on the sheet is never offered to add")

with app.app_context():
    import json
    plan = json.load(open(os.path.join(m.app.instance_path, "pricelists", "kohler-%s.json" % token)))["plan"]
take = [str(i) for i, row in enumerate(plan) if row["action"] in ("new", "change") and row["part"] != "26RCA-QS6"]
r = owner.post(review + "/apply", data=dict(CSRF, take=take))
check(r.status_code == 302, "Apply goes back to the Pricing Sheet")
with app.app_context():
    old = db.session.get(m.PriceItem, old_id)
    check(old.price == 4398.6 and old.name == "Kohler 20kW generator" and old.labor_hours_per_unit == 8 and old.category == "Generators",
          "a ticked change sets the price only: name, labor and category kept")
    check(db.session.get(m.PriceItem, part_id).price == 184.91, "an aftermarket part already on the sheet (found by its part number in the name) is updated")
    check(any(p.supplier == "Kohler" and p.part_number == "226691" for p in db.session.get(m.PriceItem, part_id).supplier_parts), "and keeps Kohler's part number")
    new = m.PriceItem.query.filter(m.PriceItem.name.like("%RXT-JFNC-200ASEQS5%")).first()
    check(new is not None and new.price == 711.6 and new.category == "Transfer switches" and [p.part_number for p in new.supplier_parts] == ["RXT-JFNC-200ASEQS5"],
          "a new switch is added with its price, category and Kohler part number")
    check(m.PriceItem.query.filter(m.PriceItem.name.like("%26RCA-QS6%")).first() is None, "an unticked row is left out")
    check(m.PriceItem.query.filter(m.PriceItem.name.like("%151771%")).first() is None, "and the part not on the sheet was never added")
    check(db.session.get(m.PriceItem, same_id).price == 3727.8, "an item already at the price is untouched")
    count = m.PriceItem.query.count()
r = owner.post(review + "/apply", data=dict(CSRF, take=take))
with app.app_context():
    check(m.PriceItem.query.count() == count, "applying the same upload twice changes nothing")
page = owner.get(review).get_data(as_text=True)
check("Applied" in page, "the review says it was applied")

r = owner.post("/quoting/pricing/kohler", data=dict(CSRF, column="list", price_list=(io.BytesIO(b"x"), "notes.txt")), content_type="multipart/form-data")
check(r.status_code == 302 and r.headers["Location"].endswith("#kohler"), "a file that is not .xlsx is refused")
check(owner.get("/quoting/pricing/kohler/not-a-token").status_code == 404, "an unknown review is not found")
done()
