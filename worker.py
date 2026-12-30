"""Bounded data language. The only inputs are JSON values, never Python."""

import csv
import hashlib
import io
import json
import re
import resource
import sys

from data_quality import normalize_input
from isolation import restrict

resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
resource.setrlimit(resource.RLIMIT_AS, (192 * 1024**2,) * 2)
resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_NOFILE, (8, 8))


def require(condition, why):
    if not condition:
        raise ValueError(why)


def parse(raw, delimiter):
    require(
        "\x00" not in raw and len(raw.encode()) <= 500000,
        "Use a UTF-8 file up to 500,000 bytes without NULs.",
    )
    reader = csv.reader(
        io.StringIO(raw.lstrip("\ufeff"), newline=""), delimiter=delimiter, strict=True
    )
    header = [s.strip() for s in next(reader, [])]
    require(
        1 <= len(header) <= 50
        and all(header)
        and len(set(v.casefold() for v in header)) == len(header)
        and max(map(len, header)) <= 100,
        "Use 1–50 unique, non-empty column names of up to 100 characters.",
    )
    rows = {}
    for i, row in enumerate(reader, 2):
        require(
            i <= 10001 and len(row) <= 100 and all(len(cell) <= 8192 for cell in row),
            "Limit to 10,000 records, 100 fields per record and 8192 characters per cell.",
        )
        rows[i] = tuple(row)
    require(rows, "Include at least one record below the header.")
    return header, rows


def correct_cell(raw, delimiter, header, rows, edit):
    """Replace one cell. Keep all other records byte-identical, including multiline data."""
    record, column, value = edit
    require(
        record in rows and len(rows[record]) == len(header),
        "Use Edit source to fix a row with missing or extra columns.",
    )
    require(
        0 <= column < len(header) and len(value) <= 8192 and "\0" not in value,
        "Invalid column or value.",
    )
    require(rows[record][column] != value, "Change the field before submitting.")
    stream = io.StringIO(raw, newline="")
    stream.seek(len(raw) - len(raw.lstrip("\ufeff")))
    reader = csv.reader(stream, delimiter=delimiter, strict=True)
    for _ in range(record - 1):
        next(reader)
    start = stream.tell()
    row = next(reader)
    end = stream.tell()
    original = raw[start:end]
    ending = next((e for e in ("\r\n", "\n", "\r") if original.endswith(e)), "")
    row[column] = value
    buf = io.StringIO(newline="")
    csv.writer(buf, delimiter=delimiter, quoting=csv.QUOTE_ALL).writerow(row)
    corrected = raw[:start] + buf.getvalue()[:-2] + ending + raw[end:]
    columns, parsed = parse(corrected, delimiter)
    require(
        columns == header
        and len(parsed) == len(rows)
        and parsed[record] == tuple(row)
        and all(parsed[k] == v for k, v in rows.items() if k != record),
        "Unable to preserve other fields.",
    )
    return dict(raw=corrected, record=record, column=column)


def email_indices(header):
    # Require an address field, not e.g. "Voicemail" or "Email opt-in".
    return [
        i
        for i, name in enumerate(header)
        if re.fullmatch(
            r"(?:(?:primary|secondary|work|business|personal|contact|customer|user|home|billing|alternate)[ _-]*)?e[ _-]?mail(?:[ _-]*address)?(?:[ _-]*[0-9]+)?",
            name,
            re.I,
        )
    ]


def profile(header, rows):
    n = len(header)
    valid = [r for r in rows.values() if len(r) == n]
    return dict(
        header=header,
        count=len(rows),
        malformed=len(rows) - len(valid),
        spaces=sum(any(v.strip() != v for v in row) for row in valid),
        missing=sum(not all(v.strip() for v in row) for row in valid),
        duplicates=len(valid) - len(set(valid)),
        emails=email_indices(header),
        sample=list(rows.values()),
    )


def safe(v):
    if not isinstance(v, str):
        return v
    if v.lstrip().startswith(
        ("=", "+", "-", "@", "＝", "＋", "－", "＠")
    ) or v.startswith(("\t", "\r", "\n")):
        return "'" + v
    return v


def csvout(columns, rows):
    s = io.StringIO(newline="")
    w = csv.writer(s, quoting=csv.QUOTE_ALL)
    for row in [columns, *rows]:
        w.writerow(map(safe, row))
    return s.getvalue()


def execute(header, raw, program, preview=False):
    names = {op["tool"] for op in program}
    require(1 <= len(program) <= 7 and len(program) == len(names), "Invalid program.")
    rows = raw.copy()
    held = {}
    trace = []
    n = len(header)
    email = tuple(email_indices(header))
    by_email = any(
        op.get("by_email") or op.get("indices")
        for op in program
        if op["tool"] == "unique"
    )
    require(
        email or not (by_email or "email" in names or "case" in names),
        "This policy needs a column named Email. Choose Strict for other data.",
    )

    def identity(index, r):
        if not by_email:
            return r
        # Missing keys cannot prove equality. Never merge two distinct
        # incomplete records solely because both are missing an address.
        parts = tuple(r[i].casefold() for i in email)
        return parts if all(parts) else index

    def valid(r):
        return all(
            not r[i] or re.fullmatch(r"[^@\s]+@(?:[^@.\s]+\.)+[^@.\s]+", r[i])
            for i in email
        )

    def run(tool):
        changes = 0
        seen = set()
        for i, row in list(rows.items()):
            reason = None
            result = row
            if tool == "shape":
                if len(row) != n:
                    reason = "Column count"
            elif tool == "trim":
                result = tuple(v.strip() for v in row)
            elif tool == "case":
                result = tuple(
                    v.lower() if k in email else v for k, v in enumerate(row)
                )
            elif tool == "complete":
                if not all(v.strip() for v in row):
                    reason = "Missing field"
            elif tool == "email":
                if not valid(row):
                    reason = "Invalid email"
            elif tool == "unique":
                key = identity(i, row)
                if key in seen:
                    reason = "Duplicate"
                seen.add(key)
            else:
                raise ValueError("Unsupported instruction.")
            if reason:
                held[i] = reason
                del rows[i]
            elif row != result:
                rows[i] = result
            changes += int(bool(reason or row != result))
        trace.append(dict(tool=tool, affected=changes, remaining=len(rows)))

    for op in program:
        run(op["tool"])
    # Check postconditions from the untouched source IDs, independent of the trace.
    require(
        set(raw) == set(rows) | set(held) and not set(rows) & set(held),
        "Row accounting failed.",
    )
    require(all(len(r) == n for r in rows.values()), "Width check failed.")
    if "complete" in names:
        require(
            all(all(x.strip() for x in r) for r in rows.values()),
            "Completeness check failed.",
        )
    if "email" in names:
        require(all(valid(r) for r in rows.values()), "Email check failed.")
    if "trim" in names:
        require(
            all(v == v.strip() for r in rows.values() for v in r), "Trim check failed."
        )
    if "case" in names:
        require(
            all(r[i].lower() == r[i] for r in rows.values() for i in email),
            "Case check failed.",
        )
    if "unique" in names:
        require(
            len({identity(i, r) for i, r in rows.items()}) == len(rows),
            "Uniqueness check failed.",
        )
    clean = csvout(header, rows.values())
    # Encode rejected originals as JSON so even long, short or empty rows stay rectangular.
    rejects = csvout(
        ["record", "reason", "original_json"],
        (
            [i, why, json.dumps(raw[i], ensure_ascii=False)]
            for i, why in sorted(held.items())
        ),
    )
    held_items = sorted(held.items())
    changes = [[i, list(r)] for i, r in rows.items() if r != raw[i]]
    summary = dict(
        kept=len(rows),
        held=len(held),
        trace=trace,
        changed=len(changes),
        fingerprint=hashlib.sha256((clean + "\0" + rejects).encode()).hexdigest(),
    )
    if preview:
        # Return one original and only the deltas. Do not serialize full
        # duplicate CSVs just to discard them outside the sandbox.
        return dict(
            **summary,
            profile=profile(header, raw),
            review=dict(held=held_items, changes=changes),
        )
    return dict(
        **summary,
        clean=clean,
        rejects=rejects,
        accepted=[
            [i, "Updated" if r != raw[i] else "Clean", *r] for i, r in rows.items()
        ],
        rejected=[[i, why, *raw[i]] for i, why in sorted(held.items())],
    )



def execute_quality(header, rows, program, options, preview=False):
    from data_quality import (
        apply_dataset, build_xlsx, build_sql, build_report_pdf,
        mask_value
    )
    original_header = list(header)
    original_rows = {i: tuple(r) for i, r in rows.items()}
    base_profile = profile(original_header, original_rows)
    new_header, prepared, advanced_held, quality_trace, metadata = apply_dataset(
        original_header, original_rows, options
    )
    core = execute(new_header, prepared, program, preview=preview)
    if preview:
        core_held = dict(core["review"]["held"])
        all_held = dict(advanced_held)
        all_held.update(core_held)
        changed_after_core = {i: list(r) for i, r in core["review"]["changes"]}
        combined_changes = []
        for rid, row in prepared.items():
            if rid in core_held:
                continue
            final = changed_after_core.get(rid, list(row))
            original = list(original_rows[rid])
            if final != original:
                combined_changes.append([rid, final])
        core["kept"] = len(prepared) - len(core_held)
        core["held"] = len(all_held)
        core["changed"] = len(combined_changes)
        core["trace"] = quality_trace + core["trace"]
        base_profile["header"] = new_header
        base_profile["emails"] = email_indices(new_header)
        base_profile["quality"] = metadata
        valid_original_rows = [
            row for row in original_rows.values()
            if len(row) == len(original_header)
        ]
        base_profile["completeness"] = round(
            100 * sum(
                bool(str(value).strip())
                for row in valid_original_rows
                for value in row
            ) / max(1, len(valid_original_rows) * len(original_header)),
            2,
        )
        core["profile"] = base_profile
        core["review"] = dict(
            held=[[i, reason] for i, reason in sorted(all_held.items())],
            changes=combined_changes,
        )
        pii = bool(options.get("mask_pii", False))
        preview_rows = [
            changed_after_core.get(rid, list(row))
            for rid, row in prepared.items() if rid not in core_held
        ]
        if pii:
            preview_rows = [
                [mask_value(v, new_header[i]) for i, v in enumerate(row)]
                for row in preview_rows
            ]
        preview_clean = csvout(new_header, preview_rows)
        preview_rejects = csvout(
            ["record", "reason", "original_json"],
            (
                [
                    rid,
                    reason,
                    json.dumps(
                        [
                            mask_value(v, new_header[i] if i < len(new_header) else "")
                            for i, v in enumerate(original_rows[rid])
                        ] if pii else original_rows[rid],
                        ensure_ascii=False,
                    ),
                ]
                for rid, reason in sorted(all_held.items())
            ),
        )
        core["fingerprint"] = hashlib.sha256(
            (preview_clean + "\0" + preview_rejects).encode()
        ).hexdigest()
        core["quality"] = metadata
        return core

    all_held = dict(advanced_held)
    all_held.update({item[0]: item[1] for item in core["rejected"]})
    final_rows = [item[2:] for item in core["accepted"]]
    ids = [item[0] for item in core["accepted"]]
    core["changed"] = sum(
        tuple(row) != original_rows[rid]
        for rid, row in zip(ids, final_rows)
    )
    invalid = sum(1 for reason in all_held.values() if str(reason).startswith("Invalid"))
    duplicates = sum(1 for reason in all_held.values() if "duplicate" in str(reason).casefold())
    outliers = sum(1 for reason in all_held.values() if str(reason).startswith("Outlier"))
    core["held"] = len(all_held)
    core["kept"] = len(final_rows)
    core["trace"] = quality_trace + core["trace"]
    pii = bool(options.get("mask_pii", False))
    core["rejects"] = csvout(
        ["record", "reason", "original_json"],
        (
            [
                rid,
                reason,
                json.dumps(
                    [
                        mask_value(v, new_header[i] if i < len(new_header) else "")
                        for i, v in enumerate(original_rows[rid])
                    ] if pii else original_rows[rid],
                    ensure_ascii=False,
                ),
            ]
            for rid, reason in sorted(all_held.items())
        ),
    )
    core["rejected"] = [
        [rid, reason, *original_rows[rid]]
        for rid, reason in sorted(all_held.items())
    ]
    export_rows = (
        [[mask_value(v, new_header[i]) for i, v in enumerate(row)] for row in final_rows]
        if pii else final_rows
    )
    core["clean"] = csvout(new_header, export_rows)
    after_completeness = round(
        100 * sum(bool(str(v).strip()) for row in export_rows for v in row)
        / max(1, len(export_rows) * len(new_header)),
        2,
    )
    core["fingerprint"] = hashlib.sha256(
        (core["clean"] + "\0" + core["rejects"]).encode()
    ).hexdigest()
    core["exports"] = dict(
        xlsx=build_xlsx(new_header, export_rows),
        json=json.dumps(
            [dict(zip(new_header, row)) for row in export_rows],
            ensure_ascii=False, indent=2,
        ),
        sql=build_sql(new_header, export_rows),
        report_pdf=build_report_pdf(dict(
            total=len(original_rows), kept=len(final_rows), held=len(all_held),
            invalid=invalid, duplicates=duplicates, outliers=outliers,
            completeness=base_profile.get("completeness", 0),
            after_completeness=after_completeness,
        )),
    )
    core["quality"] = dict(
        **metadata,
        summary=dict(
            total=len(original_rows), kept=len(final_rows), held=len(all_held),
            invalid=invalid, duplicates=duplicates, outliers=outliers,
            completeness=base_profile.get("completeness", 0),
            after_completeness=after_completeness, pii_masked=pii,
        ),
    )
    return core


restrict()
try:
    data = json.loads(sys.stdin.buffer.read())
    normalized, delimiter = normalize_input(
        data["raw"], data.get("format", "csv"), data.get("delimiter", ",")
    )
    header, rows = parse(normalized, delimiter)
    if "edit" in data:
        result = correct_cell(
            normalized, delimiter, header, rows, data["edit"]
        )
    elif "program" in data:
        if data.get("quality_options"):
            result = execute_quality(
                header, rows, data["program"], data["quality_options"],
                data.get("preview", False)
            )
        else:
            result = execute(header, rows, data["program"], data.get("preview", False))
    else:
        result = profile(header, rows)
    sys.stdout.buffer.write(
        json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode()
    )
except (csv.Error, StopIteration):
    print(json.dumps(dict(error="Malformed CSV. Check delimiters and quotes.")))
except ValueError as e:
    print(json.dumps(dict(error=str(e))))
