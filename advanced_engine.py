"""Typed data-cleaning engine for Sieve's expanded import workflow.

This module accepts only tabular values and a finite operation vocabulary. It never
executes user-provided code, SQL, expressions, or file paths.
"""
from __future__ import annotations

import csv
import datetime as dt
import difflib
import io
import json
import math
import re
import statistics
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_ROWS = 10000
MAX_COLUMNS = 100
MAX_CELL = 8192
MAX_CELLS = 250_000

ALIASES = {
    "email": {"email", "e mail", "e mail id", "email id", "e-mail", "e-mail id", "mail"},
    "phone": {"phone", "phone number", "mobile", "mobile number", "contact number", "telephone", "tel"},
    "name": {"name", "full name", "customer name", "employee name", "person name"},
    "city": {"city", "town", "city name"},
    "date": {"date", "created date", "joining date", "birth date", "dob"},
}
CITY_VARIANTS = {
    "hyd": "Hyderabad", "hyd.": "Hyderabad", "secunderabad": "Secunderabad",
    "blr": "Bengaluru", "bangalore": "Bengaluru", "bombay": "Mumbai",
    "calcutta": "Kolkata", "madras": "Chennai", "pune city": "Pune",
}
CURRENCY = re.compile(r"[₹$€£¥,\s]")
EMAIL_RE = re.compile(r"^[^@\s]+@(?:[^@.\s]+\.)+[^@.\s]+$")
PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    return str(value).strip()


def _header_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def canonical_headers(headers: list[str]) -> tuple[list[str], dict[str, str]]:
    result, mapping, used = [], {}, set()
    reverse = {alias: key for key, values in ALIASES.items() for alias in values}
    for original in headers:
        key = _header_key(original)
        canonical = reverse.get(key, re.sub(r"[^a-z0-9]+", "_", original.casefold()).strip("_"))
        canonical = canonical or "column"
        base, suffix, candidate = canonical, 1, canonical
        while candidate in used:
            suffix += 1
            candidate = f"{base}_{suffix}"
        used.add(candidate)
        result.append(candidate)
        mapping[original] = candidate
    return result, mapping


def parse_upload(filename: str, content: bytes) -> tuple[list[str], list[dict[str, str]], str, dict[str, str]]:
    if not content or len(content) > 1_000_000:
        raise ValueError("Choose a non-empty file up to 1 MB.")
    name = filename.casefold()
    if name.endswith(".json"):
        try:
            value = json.loads(content.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("The JSON file is invalid or is not UTF-8.") from exc
        if isinstance(value, dict) and isinstance(value.get("data"), list):
            value = value["data"]
        if not isinstance(value, list) or not value or not all(isinstance(x, dict) for x in value):
            raise ValueError("JSON must contain a non-empty array of objects (or an object with a data array).")
        if len(value) > MAX_ROWS:
            raise ValueError("Limit files to 10,000 records.")
        if any(isinstance(cell, float) and not math.isfinite(cell) for row in value for cell in row.values()):
            raise ValueError("JSON numeric values must be finite.")
        if any(not isinstance(cell, (str, int, float, bool, type(None))) for row in value for cell in row.values()):
            raise ValueError("JSON values must be scalar strings, numbers, booleans or null.")
        source_headers = list(dict.fromkeys(str(k) for row in value for k in row.keys()))
        headers, mapping = _normalise_rows(source_headers)
        records = [{mapping[str(k)]: _text(v) for k, v in row.items()} for row in value]
        _validate_dataset(headers, records)
        return headers, records, "json", mapping
    if name.endswith(".xlsx"):
        try:
            from openpyxl import load_workbook
            from zipfile import ZipFile
            if not content.startswith(b"PK"):
                raise ValueError("The XLSX file is not a valid ZIP workbook.")
            with ZipFile(io.BytesIO(content)) as archive:
                if len(archive.infolist()) > 200 or sum(x.file_size for x in archive.infolist()) > 8_000_000:
                    raise ValueError("The workbook expands beyond the safe import limit.")
                if any(x.file_size > 4_000_000 for x in archive.infolist()):
                    raise ValueError("A workbook component is too large.")
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
            sheet = workbook.active
            iterator = sheet.iter_rows(values_only=True)
            source_headers = [_text(x) for x in next(iterator, ())]
            records = []
            for row in iterator:
                if not any(x is not None for x in row):
                    continue
                records.append({source_headers[i]: _text(row[i]) for i in range(min(len(source_headers), len(row)))})
                if len(records) > MAX_ROWS:
                    raise ValueError("Limit files to 10,000 records.")
            workbook.close()
            if not source_headers or not records:
                raise ValueError("The workbook needs a header row and at least one record.")
            headers, mapping = _normalise_rows(source_headers)
            records = [{mapping[k]: v for k, v in row.items()} for row in records]
            _validate_dataset(headers, records)
            return headers, records, "xlsx", mapping
        except ImportError as exc:
            raise ValueError("XLSX support is not installed. Install the pinned openpyxl dependency.") from exc
        except Exception as exc:
            if isinstance(exc, ValueError):
                raise
            raise ValueError("Unable to read this XLSX workbook.") from exc
    if not (name.endswith(".csv") or name.endswith(".tsv")):
        raise ValueError("Supported inputs are CSV, TSV, JSON and XLSX.")
    delimiter = "\t" if name.endswith(".tsv") else ","
    try:
        reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), delimiter=delimiter, strict=True)
        source_headers = [_text(x) for x in next(reader, [])]
        if not source_headers:
            raise ValueError("CSV needs a header row.")
        records = []
        for row in reader:
            if not row:
                continue
            if len(row) > len(source_headers):
                raise ValueError("A CSV record contains more cells than its header.")
            if len(records) >= MAX_ROWS:
                raise ValueError("Limit files to 10,000 records.")
            if any(len(x) > MAX_CELL for x in row):
                raise ValueError("A cell exceeds 8,192 characters.")
            records.append({source_headers[i]: _text(row[i]) for i in range(min(len(source_headers), len(row)))})
        if not records:
            raise ValueError("Include at least one data record.")
        headers, mapping = _normalise_rows(source_headers)
        records = [{mapping[k]: v for k, v in row.items()} for row in records]
        _validate_dataset(headers, records)
        return headers, records, "tsv" if name.endswith(".tsv") else "csv", mapping
    except (UnicodeDecodeError, csv.Error, StopIteration) as exc:
        raise ValueError("Malformed CSV/TSV. Check UTF-8 encoding, delimiter and quotes.") from exc


def _validate_dataset(headers: list[str], rows: list[dict[str, str]]) -> None:
    if any("\x00" in h for h in headers) or any("\x00" in value for row in rows for value in row.values()):
        raise ValueError("Null bytes are not allowed in headers or cells.")
    if len(headers) * len(rows) > MAX_CELLS:
        raise ValueError("Limit datasets to 250,000 cells.")
    if any(len(value) > MAX_CELL for row in rows for value in row.values()):
        raise ValueError("A cell exceeds 8,192 characters.")


def _normalise_rows(headers: list[str]) -> tuple[list[str], dict[str, str]]:
    if not 1 <= len(headers) <= MAX_COLUMNS:
        raise ValueError("Use 1–100 columns.")
    if any(not h or len(h) > 100 for h in headers):
        raise ValueError("Headers must be non-empty and no longer than 100 characters.")
    if len(set(headers)) != len(headers):
        raise ValueError("Column headers must be unique before schema mapping.")
    return canonical_headers(headers)


def infer_types(headers: list[str], rows: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    result = {}
    for h in headers:
        values = [r.get(h, "") for r in rows if r.get(h, "").strip()]
        sample = values[:200]
        key = h.casefold()
        if h == "email" or "email" in key or (sample and sum(bool(EMAIL_RE.fullmatch(v)) for v in sample) / len(sample) >= .8):
            kind = "email"
        elif h == "phone" or any(x in key for x in ("phone", "mobile", "telephone")):
            kind = "phone"
        elif any(x in key for x in ("date", "dob", "birth")):
            kind = "date"
        elif any(token in key for token in ("age", "salary", "income", "mark", "score", "amount", "price", "count", "quantity", "percentage", "percent")):
            kind = "numeric"
        elif sample and sum(_numeric(v) is not None for v in sample) / len(sample) >= .8:
            kind = "numeric"
        else:
            parsed_dates = sum(_parse_date(v, "DMY") is not None for v in sample)
            kind = "date" if sample and parsed_dates / len(sample) >= .8 else "categorical"
        result[h] = {"type": kind, "non_empty": len(values), "missing": len(rows) - len(values), "sample": values[:3]}
    return result


def _numeric(value: str):
    value = value.strip()
    if not value:
        return None
    percent = value.endswith("%")
    negative = value.startswith("(") and value.endswith(")")
    value = value[1:-1] if negative else value
    value = CURRENCY.sub("", value.replace("%", ""))
    try:
        number = Decimal(value)
        if negative:
            number = -number
        if not number.is_finite():
            return None
        result = float(number) / (100 if percent else 1)
        return result if math.isfinite(result) else None
    except (InvalidOperation, ValueError):
        return None


def _parse_date(value: str, order: str):
    value = value.strip()
    if not value:
        return None
    formats = ["%Y-%m-%d", "%Y/%m/%d", "%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"]
    if order == "DMY":
        formats += ["%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%m/%d/%Y"]
    else:
        formats += ["%m/%d/%Y", "%m-%d-%Y", "%m.%d.%Y", "%d/%m/%Y"]
    for fmt in formats:
        try:
            return dt.datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    try:
        return dt.date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return None


def _title(value: str) -> str:
    return " ".join(value.split()).title()


def _phone(value: str):
    digits = re.sub(r"\D", "", value)
    if digits.startswith("0091"):
        digits = digits[4:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return digits, True
    return digits, False


def _mask(value: str) -> str:
    if not value:
        return value
    if value.count("@") == 1 and re.fullmatch(r"[^@\s]+@[^@\s]+", value):
        local, domain = value.split("@", 1)
        domain_label = domain.split(".", 1)[0]
        return local[:2] + "***@" + domain_label[:1] + "***"
    compact = re.sub(r"[^A-Za-z0-9]", "", value).upper()
    if PAN_RE.fullmatch(compact):
        return compact[:2] + "*****" + compact[-3:]
    digits = re.sub(r"\D", "", value)
    if len(digits) == 11 and digits.startswith("0"):
        return "XXXXXXX" + digits[-4:]
    if len(digits) == 14 and digits.startswith("0091"):
        return "XXXXXXXXXX" + digits[-4:]
    if len(digits) == 12 and digits.isdigit():
        return ("XXXXXXXX" if digits.startswith("91") else "XXXX XXXX ") + digits[-4:]
    if len(digits) == 10:
        return "XXXXXX" + digits[-4:]
    return value


def detect_pii(rows: list[dict[str, str]]) -> dict[str, int]:
    counts = Counter()
    for row in rows:
        for column, value in row.items():
            v = value.strip()
            key = column.casefold()
            phone_field = any(token in key for token in ("phone", "mobile", "telephone"))
            aadhaar_field = any(token in key for token in ("aadhaar", "aadhar", "uid"))
            if v.count("@") == 1 and re.fullmatch(r"[^@\s]+@[^@\s]+", v):
                counts["email"] += 1
            compact = re.sub(r"[^A-Za-z0-9]", "", v).upper()
            if PAN_RE.fullmatch(compact):
                counts["pan"] += 1
            digits = re.sub(r"\D", "", v)
            if len(digits) == 12 and (aadhaar_field or not phone_field and not digits.startswith("91")):
                counts["aadhaar"] += 1
            if len(digits) == 10 or (phone_field and len(digits) in (11, 12, 13, 14)) or (len(digits) in (12, 13, 14) and (digits.startswith("91") or digits.startswith("0091"))):
                counts["phone"] += 1
    return dict(counts)


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _natural_rule(goal: str, headers: list[str]):
    text = " ".join(goal.casefold().split())
    patterns = [
        (r"(?:remove|drop|exclude|delete) rows? where (.+?)\s+(?:is\s+)?(below|less than|under) (-?\d+(?:\.\d+)?)", "lt"),
        (r"(?:remove|drop|exclude|delete) rows? where (.+?)\s+(?:is\s+)?(above|greater than|over) (-?\d+(?:\.\d+)?)", "gt"),
        (r"(?:remove|drop|exclude|delete) rows? where (.+?)\s+(?:is\s+)?(?:equal to|equals|=) (-?\d+(?:\.\d+)?)", "eq"),
    ]
    for pattern, op in patterns:
        m = re.search(pattern, text)
        if m:
            candidate = re.sub(r"[^a-z0-9]+", "_", m.group(1).strip()).strip("_")
            aliases = {h.casefold(): h for h in headers}
            column = aliases.get(candidate) or aliases.get(candidate.replace("_", " "))
            if column:
                return {"type": "filter_rows", "column": column, "operator": op, "value": float(m.group(3))}
    return None


def plan_operations(headers: list[str], rows: list[dict[str, str]], goal: str, date_order: str, missing: dict[str, str], use_fuzzy: bool = True):
    schema = infer_types(headers, rows)
    operations = [
        {"type": "trim_whitespace"},
        {"type": "standardize_names_and_cities"},
        {"type": "normalize_dates", "order": date_order},
        {"type": "normalize_phones"},
        {"type": "normalize_numeric"},
        {"type": "detect_outliers", "method": "iqr"},
    ]
    operations.append({"type": "fuzzy_duplicates", "fuzzy": use_fuzzy, "name_column": _first(headers, ("name", "full_name")), "phone_column": _first(headers, ("phone", "mobile"))})
    for column, strategy in missing.items():
        if strategy in ("mean", "median", "mode", "Unknown"):
            operations.append({"type": "fill_missing", "column": column, "strategy": strategy})
    rule = _natural_rule(goal, headers)
    if rule:
        operations.append(rule)
    return operations, schema, rule


def _first(headers, choices):
    for choice in choices:
        if choice in headers:
            return choice
    return None


def clean_rows(headers: list[str], input_rows: list[dict[str, str]], operations: list[dict], mask_pii: bool = True):
    rows = [dict(r, _record=i + 2) for i, r in enumerate(input_rows)]
    before = [dict(r) for r in rows]
    source_schema = infer_types(headers, rows)
    issues = {r["_record"]: [] for r in rows}
    invalid = Counter()
    duplicates = set()
    outliers = []
    filled_changes = []
    fuzzy_comparisons = 0
    fuzzy_comparison_limit = 25000
    original_nonempty = sum(bool(str(v).strip()) for r in rows for k, v in r.items() if k != "_record")
    cells = len(rows) * len(headers)
    for op in operations:
        kind = op["type"]
        if kind == "trim_whitespace":
            for r in rows:
                for h in headers:
                    r[h] = " ".join(str(r.get(h, "")).split()) if isinstance(r.get(h), str) else r.get(h, "")
        elif kind == "standardize_names_and_cities":
            for r in rows:
                for h in headers:
                    key = h.casefold()
                    value = _text(r.get(h, ""))
                    if key in ("name", "full_name", "first_name", "last_name", "customer_name", "employee_name"):
                        r[h] = _title(value) if value else value
                    elif key in ("city", "town"):
                        r[h] = CITY_VARIANTS.get(value.casefold(), _title(value)) if value else value
        elif kind == "normalize_dates":
            for r in rows:
                for h in headers:
                    if source_schema.get(h, {}).get("type") == "date" or h == "date":
                        raw = _text(r.get(h, ""))
                        if raw:
                            normalized = _parse_date(raw, op.get("order", "DMY"))
                            if normalized:
                                r[h] = normalized
                            else:
                                issues[r["_record"]].append(f"Invalid date: {h}")
                                invalid["date"] += 1
                                r[h] = raw
        elif kind == "normalize_phones":
            for r in rows:
                for h in headers:
                    if h == "phone" or any(x in h.casefold() for x in ("phone", "mobile", "telephone")):
                        raw = _text(r.get(h, ""))
                        if raw:
                            value, valid = _phone(raw)
                            if valid:
                                r[h] = value
                            else:
                                issues[r["_record"]].append(f"Invalid phone: {h}")
                                invalid["phone"] += 1
        elif kind == "normalize_numeric":
            for r in rows:
                for h in headers:
                    if source_schema.get(h, {}).get("type") == "numeric":
                        raw = _text(r.get(h, ""))
                        if raw:
                            value = _numeric(raw)
                            if value is None:
                                issues[r["_record"]].append(f"Invalid number: {h}")
                                invalid["numeric"] += 1
                            else:
                                r[h] = str(int(value)) if value.is_integer() else str(value)
        elif kind == "detect_outliers":
            for h in headers:
                if source_schema.get(h, {}).get("type") != "numeric":
                    continue
                values = [(r["_record"], _numeric(_text(r.get(h, "")))) for r in rows]
                numeric = [v for _, v in values if v is not None]
                if len(numeric) < 4:
                    candidates = []
                else:
                    q1, q3 = _quantile(numeric, .25), _quantile(numeric, .75)
                    spread = q3 - q1
                    lo, hi = q1 - 1.5 * spread, q3 + 1.5 * spread
                    candidates = [(i, v) for i, v in values if v is not None and (v < lo or v > hi)]
                for i, v in values:
                    name = h.casefold()
                    hard = (name in ("age",) and (v is not None and (v < 0 or v > 120))) or (("mark" in name or name in ("score", "percentage")) and v is not None and (v < 0 or v > 100)) or (("salary" in name or "income" in name) and v is not None and v < 0)
                    if hard or any(i == row_id for row_id, _ in candidates):
                        outliers.append({"record": i, "column": h, "value": v, "method": "domain" if hard else "iqr"})
                        issues[i].append(f"Outlier: {h}")
                        invalid["outlier"] += 1
        elif kind == "fill_missing":
            col, strategy = op["column"], op["strategy"]
            missing_rows = [r for r in rows if not _text(r.get(col, ""))]
            values = [_text(r.get(col, "")) for r in rows if _text(r.get(col, ""))]
            if strategy in ("mean", "median"):
                nums = [_numeric(v) for v in values]
                nums = [v for v in nums if v is not None]
                if not nums:
                    raise ValueError(f"Cannot calculate {strategy} for empty/non-numeric column {col}.")
                fill = statistics.mean(nums) if strategy == "mean" else statistics.median(nums)
            elif strategy == "mode":
                fill = Counter(values).most_common(1)[0][0] if values else "Unknown"
            else:
                fill = "Unknown"
            for r in missing_rows:
                r[col] = str(fill)
                filled_changes.append({
                    "record": r["_record"], "column": col,
                    "strategy": strategy, "value": str(fill),
                })
        elif kind == "filter_rows":
            col, operator, target = op["column"], op["operator"], float(op["value"])
            kept = []
            for r in rows:
                value = _numeric(_text(r.get(col, "")))
                matched = value is not None and ((operator == "lt" and value < target) or (operator == "gt" and value > target) or (operator == "eq" and value == target))
                if matched:
                    issues[r["_record"]].append(f"Filtered by instruction: {col} {operator} {target:g}")
                    invalid["filtered"] += 1
                else:
                    kept.append(r)
            rows = kept
        elif kind == "fuzzy_duplicates":
            name_col, phone_col = op.get("name_column"), op.get("phone_column")
            exact_seen = {}
            buckets = {}
            for r in rows:
                exact_key = tuple(_text(r.get(h, "")) for h in headers)
                if exact_key in exact_seen:
                    duplicates.add(r["_record"])
                    issues[r["_record"]].append(f"Exact duplicate of row {exact_seen[exact_key]}")
                    continue
                exact_seen[exact_key] = r["_record"]
                if op.get("fuzzy", True) and name_col and phone_col:
                    phone, name = _phone(_text(r.get(phone_col, "")))[0], _text(r.get(name_col, "")).casefold()
                    if not phone or not name:
                        continue
                    if len(name) > 128:
                        issues[r["_record"]].append("Fuzzy name too long for automatic matching; manual review")
                        invalid["fuzzy_review"] += 1
                        continue
                    if fuzzy_comparisons >= fuzzy_comparison_limit:
                        issues[r["_record"]].append("Fuzzy comparison limit reached; manual review")
                        invalid["fuzzy_review"] += 1
                        continue
                    prior_names = buckets.get(phone, [])
                    candidates = prior_names[-25:]
                    match_found = False
                    for prior in candidates:
                        fuzzy_comparisons += 1
                        matcher = difflib.SequenceMatcher(None, name, prior[1], autojunk=False)
                        if matcher.quick_ratio() >= .88 and matcher.ratio() >= .88:
                            duplicates.add(r["_record"])
                            issues[r["_record"]].append(f"Fuzzy duplicate of row {prior[0]}")
                            match_found = True
                            break
                        if fuzzy_comparisons >= fuzzy_comparison_limit:
                            break
                    if not match_found and (
                        len(prior_names) > len(candidates)
                        or fuzzy_comparisons >= fuzzy_comparison_limit
                    ):
                        issues[r["_record"]].append("Fuzzy scan incomplete; manual review")
                        invalid["fuzzy_review"] += 1
                    buckets.setdefault(phone, []).append((r["_record"], name))
    held_reasons = {}
    for row_id, reasons in issues.items():
        if any(x.startswith("Invalid date:") or x.startswith("Filtered by instruction:") or x.startswith("Fuzzy duplicate") or x.startswith("Exact duplicate") for x in reasons):
            held_reasons[row_id] = "; ".join(reasons)
    kept = [r for r in rows if r["_record"] not in held_reasons]
    # Invalid phone and outlier values remain visible as flagged warnings; dates/filter/fuzzy dupes are held.
    kept_by_id = {r["_record"]: r for r in kept}
    visible_fills = [item for item in filled_changes if item["record"] in kept_by_id]
    filled_count = len(visible_fills)
    after_nonempty = sum(bool(_text(r.get(h, ""))) for r in kept for h in headers)
    completeness_before = round(100 * original_nonempty / max(1, cells), 2)
    completeness_after = round(100 * after_nonempty / max(1, len(kept) * len(headers)), 2)
    # PII masking is applied only when preparing exports, never to the reviewer's working values.
    pii_counts = detect_pii([{h: _text(r.get(h, "")) for h in headers} for r in before])
    export_rows = [{h: (_mask(_text(r.get(h, ""))) if mask_pii else _text(r.get(h, ""))) for h in headers} for r in kept]
    raw_exports = [{h: _text(r.get(h, "")) for h in headers} for r in kept]
    return {
        "headers": headers,
        "rows": kept,
        "held": [{"record": i, "reason": reason, "values": [before[i-2].get(h, "") for h in headers]} for i, reason in sorted(held_reasons.items())],
        "flagged": [{"record": i, "issues": reasons} for i, reasons in sorted(issues.items()) if reasons and i not in held_reasons],
        "schema": infer_types(headers, [{h: _text(r.get(h, "")) for h in headers} for r in kept]),
        "duplicates_removed": len(duplicates),
        "invalid_counts": dict(invalid),
        "outliers": outliers,
        "missing_filled": filled_count,
        "filled": visible_fills,
        "pii": pii_counts,
        "quality": {"completeness_before": completeness_before, "completeness_after": completeness_after, "records_before": len(input_rows), "records_after": len(kept), "duplicates_removed": len(duplicates), "invalid_counts": dict(invalid), "missing_filled": filled_count},
        "export_rows": export_rows,
        "raw_export_rows": raw_exports,
    }
