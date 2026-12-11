"""1.78.0 — A supplier's price list read from its .xlsx (the user, Dec 11, 2026: "on the pricing sheet id like to be able to uplaod this
document to add / update kohler generator pricing to the sheet").

Pure: reads the workbook with the standard library only (an .xlsx is a zip of XML), finds each tab's header row, and gives rows. Nothing
here touches the database; app.py compares and applies, only when a person presses Apply."""
import re
import zipfile
import xml.etree.ElementTree as ET

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MAX_ROWS = 120000

# Kohler's tabs: which ones are read, under which Pricing Sheet category. Canada's tabs repeat the US ones in CAD and are skipped.
KOHLER_TABS = [("us generators", "Generators", "generator"), ("us ats", "Transfer switches", "ats"),
               ("generator_accessories", "Generator accessories", "accessory"), ("aftermarket_parts", "Generator parts", "part")]
PRICE_COLUMNS = ("net", "list", "msrp", "map")


class PriceListError(ValueError):
    pass


def _col(ref):
    letters = re.match(r"[A-Z]+", ref or "")
    n = 0
    for ch in letters.group(0) if letters else "":
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(data):
    """{tab name: [row values (strings, '' for empty)]} from an .xlsx's bytes."""
    try:
        book = zipfile.ZipFile(__import__("io").BytesIO(data))
        names = set(book.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(book.read("xl/sharedStrings.xml")).findall(NS + "si"):
                shared.append("".join(t.text or "" for t in si.iter(NS + "t")))
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for r in ET.fromstring(book.read("xl/_rels/workbook.xml.rels")):
                rels[r.get("Id")] = r.get("Target", "")
        sheets = {}
        workbook = ET.fromstring(book.read("xl/workbook.xml"))
        for sheet in workbook.find(NS + "sheets"):
            target = rels.get(sheet.get(REL + "id"), "")
            path = target.lstrip("/") if target.startswith("/") else "xl/" + target
            if path not in names:
                continue
            rows, count = [], 0
            for _event, el in ET.iterparse(book.open(path)):
                if el.tag != NS + "row":
                    continue
                values = {}
                for c in el.findall(NS + "c"):
                    v, kind = c.find(NS + "v"), c.get("t")
                    if kind == "s" and v is not None:
                        text = shared[int(v.text)]
                    elif kind == "inlineStr":
                        text = "".join(t.text or "" for t in c.iter(NS + "t"))
                    else:
                        text = v.text if v is not None else ""
                    values[_col(c.get("r"))] = " ".join(str(text or "").split())
                width = max(values) + 1 if values else 0
                rows.append([values.get(i, "") for i in range(width)])
                el.clear()
                count += 1
                if count >= MAX_ROWS:
                    break
            sheets[sheet.get("name", "").strip()] = rows
        return sheets
    except (zipfile.BadZipFile, KeyError, ET.ParseError, ValueError) as error:
        raise PriceListError("That file could not be read as an Excel workbook (.xlsx).") from error


def number(text):
    try:
        value = float(str(text).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _header(rows):
    """(index of the header row, {field: column}) — the row naming a part number and a price."""
    for i, row in enumerate(rows[:40]):
        low = [c.lower() for c in row]
        part = next((j for j, c in enumerate(low) if c.startswith(("specification", "part number", "material #", "material number"))), None)
        if part is None:
            continue
        cols = {"part": part}
        for j, c in enumerate(low):
            if c.startswith("description"):
                cols["description"] = j
            elif c.startswith("net price"):
                cols.setdefault("net", j)
            elif c.startswith("list price"):
                cols.setdefault("list", j)
            elif c == "msrp":
                cols.setdefault("msrp", j)
            elif c == "map":
                cols.setdefault("map", j)
            elif c.startswith("standby"):
                cols["kw"] = j
            elif c == "amps":
                cols["amps"] = j
            elif c == "phase":
                cols["phase"] = j
            elif c == "voltage":
                cols["voltage"] = j
            elif c.startswith("service entrance"):
                cols["se"] = j
        if any(k in cols for k in PRICE_COLUMNS):
            return i, cols
    return None, {}


def _cell(row, cols, key):
    j = cols.get(key)
    return row[j] if j is not None and j < len(row) else ""


def kohler_name(kind, part, row, cols):
    """The Pricing Sheet name for a Kohler row, always ending in its part number so it is never confused with another."""
    desc = _cell(row, cols, "description")
    if kind == "generator":
        kw = _cell(row, cols, "kw")
        kw = ("%g kW " % number(kw)) if number(kw) else ""
        return f"Kohler {kw}generator {desc} ({part})"
    if kind == "ats":
        amps, phase, volts = _cell(row, cols, "amps"), _cell(row, cols, "phase"), _cell(row, cols, "voltage")
        se = " service entrance" if _cell(row, cols, "se").strip().lower() == "x" else ""
        return f"Kohler {amps}A automatic transfer switch{se}, {phase} {volts} ({part})".replace(" ,", ",")
    return f"Kohler {desc} ({part})"


def kohler_rows(sheets):
    """Every priced row of Kohler's residential price list: [{part, name, category, kind, tab, net, list, msrp, map}]."""
    wanted = {name.lower().strip(): (name, category, kind) for name in sheets for key, category, kind in KOHLER_TABS if name.lower().strip() == key}
    out, seen = [], set()
    for key, category, kind in KOHLER_TABS:
        hit = next((v for k, v in wanted.items() if k == key), None)
        if hit is None:
            continue
        tab = hit[0]
        rows = sheets[tab]
        start, cols = _header(rows)
        if start is None:
            continue
        for row in rows[start + 1:]:
            part = _cell(row, cols, "part").strip()
            if not part or " " in part or len(part) > 60 or not re.search(r"\d", part):
                continue                                   # a section heading or a note, not a part
            prices = {k: number(_cell(row, cols, k)) for k in PRICE_COLUMNS}
            if not any(prices.values()):
                continue
            if (kind, part.upper()) in seen:
                continue
            seen.add((kind, part.upper()))
            out.append(dict(part=part, name=" ".join(kohler_name(kind, part, row, cols).split())[:180], category=category, kind=kind, tab=tab, **prices))
    if not out:
        raise PriceListError("No Kohler price rows were found. Upload Kohler's Residential Generator and Aftermarket Parts Price List (.xlsx).")
    return out


def pick_price(row, column, multiplier):
    """The price a row gives for the chosen column × multiplier; None when that column is empty or 0 for it."""
    value = row.get(column)
    if not value:
        return None
    return round(value * (multiplier or 1), 2)
