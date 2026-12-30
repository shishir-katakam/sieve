"""Safe, dependency-free data import, inference, cleaning and export helpers.

This module is called by the restricted worker. It never evaluates user code and
only accepts a small, explicitly typed rule language.
"""
import base64
import csv
import datetime as dt
import _strptime  # preload datetime.strptime's lazy parser before worker seccomp
import encodings.cp1252  # preload the PDF text codec before worker seccomp
import io
import json
import math
import posixpath
import re
import statistics
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter

MAX_ROWS = 10000
MAX_COLUMNS = 50
MAX_BYTES = 500000

ALIASES = {
    "hyd": "Hyderabad", "hydrabad": "Hyderabad", "secunderabad": "Secunderabad",
    "bombay": "Mumbai", "madras": "Chennai", "calcutta": "Kolkata",
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru",
}
HEADER_ALIASES = {
    "e mail id": "email", "email id": "email", "e mail": "email",
    "email address": "email", "mail id": "email", "phone number": "phone",
    "mobile number": "phone", "mobile": "phone", "contact number": "phone",
    "full name": "name", "customer name": "name", "student name": "name",
    "birth date": "date_of_birth", "dob": "date_of_birth",
    "date of birth": "date_of_birth", "salary inr": "salary",
}
DATE_FORMATS = (
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y",
    "%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y",
    "%b %d, %Y", "%B %d, %Y", "%d %b, %Y", "%d %B, %Y",
    "%m/%d/%Y",
)

def _text(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v).strip() if not isinstance(v, str) else v

def _csv_text(headers, rows, delimiter=","):
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_text(v) for v in row])
    return out.getvalue()

def _col_index(cell_ref):
    letters = re.match(r"[A-Z]+", cell_ref or "")
    if not letters:
        return 0
    n = 0
    for ch in letters.group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1

def _xlsx_read(raw):
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise ValueError("The Excel upload is not valid base64 data.") from exc
    if len(data) > MAX_BYTES:
        raise ValueError("Excel file exceeds the 500,000-byte upload limit.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except Exception as exc:
        raise ValueError("Upload a valid .xlsx workbook.") from exc
    infos = z.infolist()
    if len(infos) > 80 or sum(i.file_size for i in infos) > 8_000_000:
        raise ValueError("Excel workbook expands beyond the safe import limit.")
    if any(i.file_size > 3_000_000 or ".." in i.filename.split("/") for i in infos):
        raise ValueError("Excel workbook contains an unsafe archive entry.")
    names = set(z.namelist())
    if "xl/vbaProject.bin" in names:
        raise ValueError("Macro-enabled workbooks are not supported.")
    def xml(path):
        if path not in names:
            return None
        payload = z.read(path)
        if b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
            raise ValueError("Workbook XML entities and doctypes are not supported.")
        return ET.fromstring(payload)
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    ss_root = xml("xl/sharedStrings.xml")
    shared = []
    if ss_root is not None:
        for item in ss_root.findall("m:si", ns):
            shared.append("".join(t.text or "" for t in item.findall(".//m:t", ns)))
    # Resolve the workbook's first visible sheet through its relationship ID.
    workbook = xml("xl/workbook.xml")
    rels = xml("xl/_rels/workbook.xml.rels")
    sheet_path = "xl/worksheets/sheet1.xml"
    if workbook is not None and rels is not None:
        first_sheet = workbook.find(".//m:sheets/m:sheet", ns)
        if first_sheet is not None:
            rel_id = first_sheet.attrib.get(
                "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            )
            for rel in list(rels):
                if rel.attrib.get("Id") == rel_id:
                    target = rel.attrib.get("Target", "")
                    sheet_path = posixpath.normpath(
                        target if target.startswith("xl/") else posixpath.join("xl", target)
                    )
                    break
    sheet = xml(sheet_path)
    if sheet is None:
        raise ValueError("The workbook has no readable first worksheet.")
    # Detect Excel date-style cells and turn their serial values into ISO dates.
    date_style_indexes = set()
    styles = xml("xl/styles.xml")
    if styles is not None:
        custom = {}
        for fmt in styles.findall(".//m:numFmts/m:numFmt", ns):
            if re.search(r"(?i)(y{2,4}|d{1,2}|m{1,2})", fmt.attrib.get("formatCode", "")):
                custom[int(fmt.attrib.get("numFmtId", "0"))] = True
        built_in = set(range(14, 23)) | {27, 30, 36, 45, 46, 47} | set(range(50, 59))
        for index, xf in enumerate(styles.findall(".//m:cellXfs/m:xf", ns)):
            numfmt = int(xf.attrib.get("numFmtId", "0"))
            if numfmt in built_in or custom.get(numfmt):
                date_style_indexes.add(index)
    matrix = []
    for row_el in sheet.findall(".//m:sheetData/m:row", ns):
        row = []
        for cell in row_el.findall("m:c", ns):
            col = _col_index(cell.attrib.get("r", "A1"))
            if col >= MAX_COLUMNS:
                raise ValueError("Excel import supports up to 50 columns.")
            while len(row) <= col:
                row.append("")
            kind = cell.attrib.get("t", "")
            if kind == "inlineStr":
                row[col] = "".join(t.text or "" for t in cell.findall(".//m:t", ns))
            else:
                v = cell.find("m:v", ns)
                value = v.text if v is not None and v.text is not None else ""
                style = int(cell.attrib.get("s", "0"))
                if kind == "s" and value:
                    try:
                        value = shared[int(value)]
                    except (ValueError, IndexError):
                        raise ValueError("Workbook has an invalid shared-string reference.")
                elif kind == "b":
                    value = "true" if value == "1" else "false"
                elif style in date_style_indexes and value:
                    try:
                        serial = float(value)
                        value = (dt.datetime(1899, 12, 30) + dt.timedelta(days=serial)).date().isoformat()
                    except (ValueError, OverflowError):
                        raise ValueError("Workbook contains an invalid Excel date serial.")
                row[col] = value
        matrix.append(row)
        if len(matrix) > MAX_ROWS + 1:
            raise ValueError("Excel import supports up to 10,000 data rows.")
    if not matrix:
        raise ValueError("The first worksheet is empty.")
    width = max(map(len, matrix))
    matrix = [r + [""] * (width - len(r)) for r in matrix]
    headers = [str(v).strip() for v in matrix[0]]
    if not headers or not all(headers) or len(set(x.casefold() for x in headers)) != len(headers):
        raise ValueError("Excel headers must be non-empty and unique.")
    return headers, matrix[1:]

def normalize_input(raw, fmt="csv", delimiter=","):
    """Return bounded CSV text for the isolated worker."""
    if fmt == "csv":
        if len(raw.encode("utf-8")) > MAX_BYTES:
            raise ValueError("Choose a UTF-8 file up to 500,000 bytes.")
        return raw, delimiter
    if fmt == "json":
        if len(raw.encode("utf-8")) > MAX_BYTES:
            raise ValueError("Choose a JSON file up to 500,000 bytes.")
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("The JSON file is invalid.") from exc
        if isinstance(obj, dict):
            obj = obj.get("data", obj.get("rows", [obj]))
        if not isinstance(obj, list) or not obj:
            raise ValueError("JSON must contain a non-empty array of objects or arrays.")
        if isinstance(obj[0], dict):
            headers = []
            for item in obj:
                if not isinstance(item, dict):
                    raise ValueError("JSON rows must use one consistent shape.")
                for key in item:
                    if str(key) not in headers:
                        headers.append(str(key))
            rows = [[_text(item.get(k)) for k in headers] for item in obj]
        elif isinstance(obj[0], list):
            headers = ["column_" + str(i + 1) for i in range(len(obj[0]))]
            rows = obj
        else:
            raise ValueError("JSON rows must be objects or arrays.")
        if len(headers) > MAX_COLUMNS or len(rows) > MAX_ROWS:
            raise ValueError("JSON supports up to 50 columns and 10,000 rows.")
        if any(not isinstance(r, list) or len(r) != len(headers) for r in rows):
            raise ValueError("JSON array rows must have the same number of values.")
        return _csv_text(headers, rows), ","
    if fmt == "xlsx":
        headers, rows = _xlsx_read(raw)
        if len(headers) > MAX_COLUMNS or len(rows) > MAX_ROWS:
            raise ValueError("Excel supports up to 50 columns and 10,000 rows.")
        return _csv_text(headers, rows), ","
    raise ValueError("Choose CSV, JSON or Excel (.xlsx).")

def _date_value(value, day_first=True):
    value = value.strip()
    if not value:
        return ""
    fmts = DATE_FORMATS if day_first else (DATE_FORMATS[0], "%m/%d/%Y", *DATE_FORMATS[1:])
    for fmt in fmts:
        try:
            return dt.datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    try:
        return dt.date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return None

def _number(value):
    s = value.strip().replace(",", "")
    # Strip currency symbols without losing a leading minus, e.g. -₹5,000.
    s = re.sub(r"[₹$€£¥]", "", s).strip()
    percent = s.endswith("%")
    if percent:
        s = s[:-1].strip()
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", s):
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    if not math.isfinite(n):
        return None
    return (str(int(n)) if n.is_integer() else format(n, ".12g")), percent

def _phone(value):
    s = value.strip()
    if not s:
        return ""
    digits = re.sub(r"[\s()\-\.]", "", s)
    if digits.startswith("+"):
        digits = digits[1:]
    if digits.startswith("0091"):
        digits = digits[4:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if not digits.isdigit() or not 7 <= len(digits) <= 15:
        return None
    if len(digits) == 10 and digits[0] not in "6789":
        return None
    return "+" + (("91" + digits) if len(digits) == 10 else digits)

def _title(value):
    return " ".join(value.split()).title()

def infer_types(headers, rows):
    inferred = {}
    for idx, h in enumerate(headers):
        vals = [r[idx].strip() for r in rows if idx < len(r) and r[idx].strip()]
        key = re.sub(r"[^a-z0-9]+", "_", h.casefold()).strip("_")
        email_header = bool(re.fullmatch(
            r"(?:(?:primary|secondary|work|business|personal|contact|customer|user|home|billing|alternate)_)?e_?mail(?:_address|_id)?(?:_?\d+)?",
            key,
        ))
        if email_header or (vals and sum(bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v)) for v in vals) / len(vals) >= .8):
            kind = "email"
        elif re.search(r"phone|mobile|contact_no|telephone", key) or (
            vals
            and not re.search(r"age|marks|score|salary|amount|price|count|quantity|year|date|dob|birth", key)
            and sum(
                _phone(v) is not None
                and len(re.sub(r"\D", "", v)) >= 10
                for v in vals
            ) / len(vals) >= .8
        ):
            kind = "phone"
        elif re.search(r"date|dob|birth", key):
            kind = "date"
        elif re.search(r"age|salary|amount|price|score|marks|percent|rate|count|quantity|income", key):
            kind = "numeric"
        elif vals and sum(_date_value(v) is not None for v in vals) / len(vals) >= .8:
            kind = "date"
        elif vals and sum(_number(v) is not None for v in vals) / len(vals) >= .85:
            kind = "numeric"
        else:
            kind = "categorical"
        inferred[h] = kind
    return inferred

def map_headers(headers):
    mapped = []
    for h in headers:
        normalized = " ".join(re.sub(r"[^a-zA-Z0-9]+", " ", h).lower().split())
        canonical = HEADER_ALIASES.get(normalized, re.sub(r"\s+", "_", normalized).strip("_"))
        mapped.append(canonical or h)
    seen = set()
    for h in mapped:
        if h.casefold() in seen:
            raise ValueError("Schema mapping produced duplicate column names.")
        seen.add(h.casefold())
    return mapped

def parse_typed_rules(goal, headers, types):
    """Compile a deliberately small, safe natural-language subset into typed predicates."""
    rules = []
    patterns = [
        (r"(?:remove|drop|exclude|filter out|delete) rows? where ([\w -]+?) is (?:below|less than|under) (-?\d+(?:\.\d+)?)", "lt"),
        (r"(?:remove|drop|exclude|filter out|delete) rows? where ([\w -]+?) is (?:above|greater than|over|more than) (-?\d+(?:\.\d+)?)", "gt"),
        (r"(?:remove|drop|exclude|filter out|delete) rows? where ([\w -]+?) equals? ([\w -]+)", "eq"),
    ]
    text = " ".join(goal.casefold().split())
    for pattern, op in patterns:
        m = re.search(pattern, text)
        if not m:
            continue
        col = m.group(1).strip()
        idx = next((i for i, h in enumerate(headers) if h.casefold().replace("_", " ") == col), None)
        if idx is None:
            idx = next((i for i, h in enumerate(headers) if col in h.casefold()), None)
        if idx is None:
            raise ValueError("Instruction references an unknown column: " + col)
        kind = types.get(headers[idx], "categorical")
        raw = m.group(2).strip()
        if op in ("lt", "gt"):
            if kind != "numeric":
                raise ValueError("A numeric comparison needs a numeric column: " + headers[idx])
            value = float(raw)
        else:
            value = raw
        rules.append({"op": op, "column": headers[idx], "value": value, "on_match": "hold"})
    return rules

def _levenshtein_ratio(a, b):
    """Normalized Damerau-Levenshtein similarity (adjacent swaps count once)."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    n, m = len(a), len(b)
    matrix = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        matrix[i][0] = i
    for j in range(m + 1):
        matrix[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            matrix[i][j] = min(
                matrix[i - 1][j] + 1,
                matrix[i][j - 1] + 1,
                matrix[i - 1][j - 1] + cost,
            )
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                matrix[i][j] = min(matrix[i][j], matrix[i - 2][j - 2] + 1)
    return 1.0 - matrix[n][m] / max(n, m)

def apply_dataset(headers, source_rows, options=None):
    options = options or {}
    original_headers = list(headers)
    headers = list(headers)
    rows = {i: tuple(r) for i, r in source_rows.items()}
    if options.get("map_schema", True):
        headers = map_headers(headers)
    schema_mapping = dict(zip(original_headers, headers))
    types = infer_types(headers, list(rows.values()))
    typed_rules = options.get("typed_rules") or []
    # Validate every externally supplied rule against the same closed schema.
    for rule in typed_rules:
        if set(rule) != {"op", "column", "value", "on_match"} or rule["op"] not in ("lt", "gt", "eq") or rule["on_match"] != "hold" or rule["column"] not in headers:
            raise ValueError("Unsupported or malformed typed rule.")
    if options.get("parse_goal"):
        typed_rules = typed_rules + parse_typed_rules(options["parse_goal"], headers, types)
    indices = {h: i for i, h in enumerate(headers)}
    numeric_values = {}
    for h, kind in types.items():
        if kind == "numeric":
            vals = []
            for r in rows.values():
                if indices[h] < len(r) and r[indices[h]].strip():
                    parsed = _number(r[indices[h]])
                    if parsed is not None:
                        vals.append(float(parsed[0]))
            numeric_values[h] = vals
    missing = options.get("missing") or {}
    strategies = {}
    for h, strat in missing.items():
        if h not in indices:
            # Column strategies are schema-scoped. Keep them in the UI state
            # for a later matching file, but ignore them for this dataset.
            continue
        if strat not in ("mean", "median", "mode", "unknown", "review", "leave"):
            raise ValueError("Invalid missing-value strategy for " + str(h))
        strategies[h] = strat
    fill_values = {}
    for h, strat in strategies.items():
        vals = [r[indices[h]].strip() for r in rows.values() if indices[h] < len(r) and r[indices[h]].strip()]
        if strat in ("mean", "median") and types[h] != "numeric":
            raise ValueError(strat + " filling requires a numeric column: " + h)
        if strat == "mean" and numeric_values.get(h):
            fill_values[h] = format(statistics.mean(numeric_values[h]), ".12g")
        elif strat == "median" and numeric_values.get(h):
            fill_values[h] = format(statistics.median(numeric_values[h]), ".12g")
        elif strat == "mode" and vals:
            mode_value = Counter(vals).most_common(1)[0][0]
            if types[h] == "numeric":
                parsed = _number(mode_value)
                fill_values[h] = parsed[0] if parsed else None
            elif types[h] == "date":
                fill_values[h] = _date_value(mode_value)
            elif types[h] == "phone":
                fill_values[h] = _phone(mode_value)
            else:
                fill_values[h] = mode_value
        elif strat == "unknown":
            fill_values[h] = "Unknown"
        elif strat in ("mean", "median", "mode") and not vals:
            fill_values[h] = None
    # IQR bounds are computed only with at least four usable values.
    outlier_bounds = {}
    for h, vals in numeric_values.items():
        if len(vals) >= 4:
            ordered = sorted(vals)
            q1 = statistics.median(ordered[:len(ordered)//2])
            q3 = statistics.median(ordered[(len(ordered)+1)//2:])
            spread = q3 - q1
            outlier_bounds[h] = (q1 - 1.5 * spread, q3 + 1.5 * spread)
    date_first = options.get("date_order", "dmy") != "mdy"
    phone_idx = next((i for h, i in indices.items() if types[h] == "phone"), None)
    name_idx = next((i for h, i in indices.items() if re.search(r"name", h, re.I)), None)
    held, trace = {}, []
    changes = 0
    seen_phone = {}
    for row_id, original in list(rows.items()):
        if len(original) != len(headers):
            held[row_id] = "Column count"
            del rows[row_id]
            continue
        values = list(original)
        reason = None
        for i, h in enumerate(headers):
            val = values[i].strip()
            kind = types[h]
            if val and kind == "date":
                parsed = _date_value(val, date_first)
                if parsed is None:
                    reason = "Invalid date: " + h
                    break
                values[i] = parsed
            elif val and kind == "phone":
                parsed = _phone(val)
                if parsed is None:
                    reason = "Invalid phone: " + h
                    break
                values[i] = parsed
            elif val and kind == "email":
                values[i] = val.casefold()
            elif val and kind == "numeric":
                parsed = _number(val)
                if parsed is None:
                    reason = "Invalid numeric value: " + h
                    break
                number = float(parsed[0])
                if h.casefold() in ("age", "person_age") and (number < 0 or number > 120):
                    reason = "Outlier: " + h
                    break
                if re.search(r"salary|wage|income", h, re.I) and number < 0:
                    reason = "Outlier: " + h
                    break
                if re.search(r"marks|score|percentage|percent", h, re.I) and (number < 0 or number > 100):
                    reason = "Outlier: " + h
                    break
                values[i] = parsed[0]
            elif val and (h.casefold() in ("name", "first_name", "last_name", "city", "state", "country")):
                text = _title(val)
                if h.casefold() == "city":
                    text = ALIASES.get(text.casefold(), text)
                values[i] = text
        if reason:
            held[row_id] = reason
            del rows[row_id]
            continue
        for h, strat in strategies.items():
            i = indices[h]
            if not values[i].strip():
                if strat == "review" or (strat in ("mean", "median", "mode") and not fill_values.get(h)):
                    reason = "Missing value requires review: " + h
                    break
                if h in fill_values and fill_values[h] is not None:
                    values[i] = fill_values[h]
        if reason:
            held[row_id] = reason
            del rows[row_id]
            continue
        for h, bounds in outlier_bounds.items():
            i = indices[h]
            parsed = _number(values[i]) if values[i].strip() else None
            if parsed is not None:
                num = float(parsed[0])
                if num < bounds[0] or num > bounds[1]:
                    reason = "Outlier: " + h
                    break
        if reason:
            held[row_id] = reason
            del rows[row_id]
            continue
        for rule in typed_rules:
            value = values[indices[rule["column"]]]
            if rule["op"] == "eq":
                matched = value.casefold() == str(rule["value"]).casefold()
            elif value:
                parsed = _number(value)
                if parsed is None:
                    matched = False
                else:
                    num = float(parsed[0])
                    matched = num < float(rule["value"]) if rule["op"] == "lt" else num > float(rule["value"])
            else:
                matched = False
            if matched:
                reason = "Matched rule: " + rule["column"] + " " + rule["op"]
                break
        if reason:
            held[row_id] = reason
            del rows[row_id]
            continue
        if phone_idx is not None and name_idx is not None:
            phone = values[phone_idx]
            name = re.sub(r"[^a-z]", "", values[name_idx].casefold())
            if phone and name:
                prior = seen_phone.get(phone, [])
                if any(_levenshtein_ratio(name, prior_name) >= float(options.get("fuzzy_threshold", .86)) for prior_name, _ in prior):
                    held[row_id] = "Fuzzy duplicate (same phone)"
                    del rows[row_id]
                    continue
                seen_phone.setdefault(phone, []).append((name, row_id))
        current = tuple(values[:len(headers)])
        if current != original:
            changes += 1
        rows[row_id] = current
    trace = [
        {"tool": "type_inference", "affected": len(types)},
        {"tool": "normalization", "affected": changes},
        {"tool": "outlier_detection", "affected": sum(1 for v in held.values() if v.startswith("Outlier"))},
        {"tool": "fuzzy_duplicates", "affected": sum(1 for v in held.values() if v.startswith("Fuzzy duplicate"))},
        {"tool": "missing_values", "affected": sum(1 for v in held.values() if v.startswith("Missing value"))},
        {"tool": "typed_rules", "affected": sum(1 for v in held.values() if v.startswith("Matched rule"))},
    ]
    return headers, rows, held, trace, {"types": types, "schema_mapping": schema_mapping, "typed_rules": typed_rules}

def mask_value(value, column=""):
    s = str(value)
    if not s:
        return s
    if "email" in column.casefold() or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", s):
        left, sep, domain = s.partition("@")
        return (left[:1] + "***@" + domain) if sep else s
    if re.search(r"aadhaar|aadhar", column, re.I) or re.fullmatch(r"\d{4}[\s-]?\d{4}[\s-]?\d{4}", s):
        digits = re.sub(r"\D", "", s)
        return "XXXX XXXX " + (digits[-4:] if len(digits) >= 4 else "****")
    if re.search(r"\bpan\b", column, re.I) or re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", s.upper()):
        return s[:2] + "******" + s[-2:] if len(s) > 4 else "*" * max(8, len(s))
    if re.search(r"phone|mobile|contact", column, re.I) or re.fullmatch(r"\+?\d[\d\s().-]{6,}", s):
        digits = re.sub(r"\D", "", s)
        visible = digits[-4:] if len(digits) > 4 else ""
        masked = ("*" * (len(digits) - len(visible))) + visible
        return ("+" if s.startswith("+") else "") + masked
    return s

def build_xlsx(headers, rows):
    """Generate a minimal, macro-free .xlsx workbook in memory."""
    def col_name(n):
        out = ""
        while n:
            n, rem = divmod(n - 1, 26)
            out = chr(65 + rem) + out
        return out
    def esc(v):
        return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace('"', "&quot;").replace("'", "&apos;"))
    xml_rows = []
    for rno, row in enumerate([headers, *rows], 1):
        cells = []
        for ci, value in enumerate(row, 1):
            text = _text(value)
            if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
                cells.append('<c r="%s"><v>%s</v></c>' % (col_name(ci)+str(rno), text))
            else:
                cells.append('<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (col_name(ci)+str(rno), esc(text)))
        xml_rows.append('<row r="%s">%s</row>' % (rno, "".join(cells)))
    sheet = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>%s</sheetData></worksheet>' % "".join(xml_rows)
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Cleaned" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": sheet,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in files.items():
            z.writestr(name, value)
    return base64.b64encode(buf.getvalue()).decode("ascii")

def build_sql(headers, rows, table="cleaned_data"):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        raise ValueError("Invalid SQL table identifier.")
    columns = []
    used = set()
    for h in headers:
        col = re.sub(r"\W+", "_", h).strip("_") or "column"
        if not re.match(r"[A-Za-z_]", col):
            col = "_" + col
        base = col
        suffix = 2
        while col.casefold() in used:
            col = f"{base}_{suffix}"
            suffix += 1
        used.add(col.casefold())
        columns.append('"' + col.replace('"', '""') + '"')
    statements = []
    for row in rows:
        values = []
        for v in row:
            s = _text(v)
            if s == "":
                values.append("NULL")
            elif re.fullmatch(r"-?\d+(?:\.\d+)?", s):
                values.append(s)
            else:
                values.append("'" + s.replace("'", "''") + "'")
        statements.append('INSERT INTO "' + table + '" (' + ", ".join(columns) + ") VALUES (" + ", ".join(values) + ");")
    return "\n".join(statements) + ("\n" if statements else "")

def build_report_pdf(summary):
    """Generate a one-page PDF with vector completeness and row-accounting charts."""
    def clean(value):
        text = str(value).encode("cp1252", "replace").decode("cp1252")
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    total = int(summary.get("total", 0))
    kept = int(summary.get("kept", 0))
    held = int(summary.get("held", 0))
    invalid = int(summary.get("invalid", 0))
    duplicates = int(summary.get("duplicates", 0))
    outliers = int(summary.get("outliers", 0))
    before = max(0.0, min(100.0, float(summary.get("completeness", 0))))
    after = max(0.0, min(100.0, float(summary.get(
        "after_completeness", 100.0 if kept else 0.0
    ))))
    commands = []

    def label(x, y, text, size=11):
        commands.append(
            "BT /F1 %d Tf %d %d Td (%s) Tj ET" % (size, x, y, clean(text))
        )

    def bar(y, text, ratio, pct=False):
        ratio = max(0.0, min(1.0, float(ratio)))
        label(50, y + 3, text, 10)
        commands.append("q 0.91 g 192 %d 320 13 re f Q" % y)
        if ratio:
            commands.append(
                "q 0.24 g 192 %d %d 13 re f Q"
                % (y, max(1, int(320 * ratio)))
            )
        right = "%.1f%%" % (ratio * 100) if pct else "%d" % int(round(ratio * total))
        label(524, y + 3, right, 9)

    label(50, 790, "SIEVE DATA QUALITY REPORT", 19)
    label(50, 768, "Generated: " + dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), 9)
    label(50, 734, "Rows before cleaning: %d" % total, 11)
    label(50, 713, "Rows accepted: %d    Rows held for review: %d" % (kept, held), 11)
    label(50, 692, "Invalid values: %d    Duplicates: %d    Outliers: %d" % (invalid, duplicates, outliers), 11)

    label(50, 650, "COMPLETENESS", 13)
    bar(622, "Before cleaning", before / 100.0, pct=True)
    bar(596, "Accepted rows", after / 100.0, pct=True)

    label(50, 550, "ROW ACCOUNTING", 13)
    bar(522, "Accepted", kept / max(total, 1))
    bar(496, "Held for review", held / max(total, 1))

    label(50, 445, "Review notes", 12)
    label(50, 423, "Invalid values, duplicates and outliers are held for inspection.", 9)
    label(50, 405, "Only accepted rows are included in the cleaned-data exports.", 9)
    label(50, 375, "This report was generated from the approved, replay-verified cleaning run.", 9)

    stream = "\n".join(commands)
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Length %d >>\nstream\n%s\nendstream" % (len(stream.encode("cp1252")), stream),
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(("%d 0 obj\n%s\nendobj\n" % (index, obj)).encode("cp1252"))
    xref = len(pdf)
    pdf.extend(("xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)).encode())
    for offset in offsets[1:]:
        pdf.extend(("%010d 00000 n \n" % offset).encode())
    pdf.extend((
        "trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF"
        % (len(objects) + 1, xref)
    ).encode())
    return base64.b64encode(bytes(pdf)).decode("ascii")
