"""Expanded file import, review, approvals, exports, audit versions and schedules."""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import re
import secrets
import sqlite3
import tempfile
import sys
import subprocess
import threading
import time
from pathlib import Path
from typing import Literal

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field

from advanced_engine import _mask, _numeric
from platform_api import Data, app, check, db, provision, user, root

with db() as conn:
    conn.executescript("""
    create table if not exists advanced_plans(
        id text primary key, owner integer not null references accounts on delete cascade,
        created integer not null, expires integer not null, filename text not null,
        source_hash text not null, payload text not null, status text not null default 'pending',
        reviewed_by integer, reviewed_at integer
    );
    create index if not exists advanced_plan_queue on advanced_plans(status,created);
    create table if not exists advanced_versions(
        id text primary key, owner integer not null references accounts on delete cascade,
        created integer not null, filename text not null, source_format text not null,
        content text not null, quality text not null, policy text not null,
        parent_id text, approved_by integer
    );
    create index if not exists advanced_version_history on advanced_versions(owner,created);
    create table if not exists advanced_schedules(
        id text primary key, owner integer not null references accounts on delete cascade,
        name text not null, goal text not null, date_order text not null,
        missing text not null, use_fuzzy integer not null default 1,
        enabled integer not null default 1, created integer not null,
        next_run integer not null, last_run integer, last_error text
    );
    create table if not exists advanced_inbox(
        id text primary key, schedule_id text not null references advanced_schedules(id) on delete cascade,
        uploaded_by integer not null references accounts on delete cascade,
        filename text not null, content blob not null, created integer not null,
        processed integer not null default 0, error text
    );
    """)

MAX_B64 = 1_400_000
scheduler_stop = threading.Event()
scheduler_thread = None

advanced_workers = threading.BoundedSemaphore(2)


def advanced_sandbox(action, filename, content, *, goal="", date_order="DMY", missing=None, use_fuzzy=True):
    check(advanced_workers.acquire(False), "All advanced workers are busy.", 503)
    try:
        payload = {
            "action": action,
            "filename": filename,
            "content_b64": base64.b64encode(content).decode("ascii"),
            "goal": goal,
            "date_order": date_order,
            "missing": missing or {},
            "use_fuzzy": use_fuzzy,
        }
        with tempfile.TemporaryDirectory() as working_dir:
            result = subprocess.run(
                [sys.executable, "-B", "-E", "-s", str(root / "advanced_worker.py")],
                input=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                capture_output=True,
                timeout=15,
                cwd=working_dir,
                env={},
            )
        check(
            result.returncode == 0,
            "Advanced worker unavailable or resource limit reached. Check libseccomp support.",
            503,
        )
        try:
            response = json.loads(result.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(503, "Advanced worker returned an invalid response.") from exc
        check("error" not in response, response.get("error", "Invalid advanced upload."))
        return response
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(408, "Advanced worker timed out.") from exc
    finally:
        advanced_workers.release()




class AdvancedPlan(Data):
    filename: str = Field(min_length=1, max_length=256)
    content_b64: str = Field(min_length=1, max_length=MAX_B64)
    goal: str = Field("", max_length=500)
    date_order: Literal["DMY", "MDY"] = "DMY"
    missing: dict[str, Literal["mean", "median", "mode", "Unknown"]] = Field(default_factory=dict)
    use_fuzzy: bool = True


class Approve(Data):
    ref: str = Field(min_length=16, max_length=48)


class ScheduleInput(Data):
    name: str = Field(min_length=1, max_length=80)
    goal: str = Field("", max_length=500)
    date_order: Literal["DMY", "MDY"] = "DMY"
    missing: dict[str, Literal["mean", "median", "mode", "Unknown"]] = Field(default_factory=dict)
    use_fuzzy: bool = True


class InboxInput(Data):
    schedule_id: str = Field(min_length=16, max_length=48)
    filename: str = Field(min_length=1, max_length=256)
    content_b64: str = Field(min_length=1, max_length=MAX_B64)


class MemberInput(Data):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=12, max_length=256)


def role_of(uid: int) -> str:
    with db() as conn:
        row = conn.execute("select role from accounts where id=?", (uid,)).fetchone()
    check(row, "Workspace account not found.", 401)
    return row["role"]


def admin(uid: int):
    check(role_of(uid) == "admin", "Admin approval is required for this action.", 403)


def decode_upload(value: str) -> bytes:
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "Upload content must be valid base64.") from exc
    check(0 < len(data) <= 1_000_000, "Choose a non-empty file up to 1 MB.")
    return data


def mask_schema(schema):
    return {
        name: {**field, "sample": [mask_value(v) for v in field.get("sample", [])]}
        for name, field in schema.items()
    }


def public_result(headers, cleaned, operations):
    return {
        "headers": headers,
        "rows": [
            {h: mask_value(row.get(h, "")) for h in headers}
            for row in cleaned["raw_export_rows"]
        ],
        "held": [
            {"record": row["record"], "reason": row["reason"],
             "values": [mask_value(v) for v in row["values"]]}
            for row in cleaned["held"]
        ],
        "flagged": cleaned["flagged"],
        "schema": mask_schema(cleaned["schema"]),
        "quality": cleaned["quality"],
        "invalid_counts": cleaned["invalid_counts"],
        "outliers": [{**item, "value": mask_value(item["value"])} for item in cleaned["outliers"]],
        "duplicates_removed": cleaned["duplicates_removed"],
        "missing_filled": cleaned["missing_filled"],
        "filled": [{**item, "value": mask_value(item["value"])} for item in cleaned["filled"]],
        "pii": cleaned["pii"],
        "operations": operations,
    }


def mask_value(value):
    from advanced_engine import _mask
    return _mask(str(value)) if value is not None else ""


def create_version(owner, filename, source_format, payload, policy, approved_by, parent_id=None):
    vid = secrets.token_hex(16)
    now = int(time.time())
    with db(True) as conn:
        conn.execute(
            "insert into advanced_versions(id,owner,created,filename,source_format,content,quality,policy,parent_id,approved_by) values(?,?,?,?,?,?,?,?,?,?)",
            (vid, owner, now, filename, source_format,
             json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
             json.dumps(payload["quality"], separators=(",", ":")),
             json.dumps(policy, ensure_ascii=False, separators=(",", ":")),
             parent_id, approved_by),
        )
    return {"id": vid, "created": now, "filename": filename, "quality": payload["quality"], "parent_id": parent_id}


class ProfileRequest(Data):
    filename: str = Field(min_length=1, max_length=256)
    content_b64: str = Field(min_length=1, max_length=MAX_B64)


@app.post("/advanced/profile")
def advanced_profile(x: ProfileRequest, account=Depends(user)):
    content = decode_upload(x.content_b64)
    profile = advanced_sandbox("profile", x.filename, content)
    return {
        "filename": x.filename,
        "format": profile["source_format"],
        "headers": profile["headers"],
        "schema_mapping": profile["schema_mapping"],
        "schema": mask_schema(profile["schema"]),
        "pii": profile["pii"],
        "rows": profile["row_count"],
        "size_bytes": len(content),
    }


@app.post("/advanced/plan")
def advanced_plan(x: AdvancedPlan, account=Depends(user)):
    content = decode_upload(x.content_b64)
    worker_result = advanced_sandbox(
        "clean",
        x.filename,
        content,
        goal=x.goal,
        date_order=x.date_order,
        missing=x.missing or {},
        use_fuzzy=x.use_fuzzy,
    )
    headers = worker_result["headers"]
    source_format = worker_result["source_format"]
    schema_mapping = worker_result["schema_mapping"]
    schema = worker_result["schema"]
    operations = worker_result["operations"]
    rule = worker_result["rule"]
    cleaned = worker_result["cleaned"]
    payload = public_result(headers, cleaned, operations)

    source_hash = hashlib.sha256(content).hexdigest()
    plan_id = secrets.token_hex(16)
    created = int(time.time())
    with db(True) as conn:
        conn.execute("delete from advanced_plans where expires<?", (created,))
        conn.execute(
            "insert into advanced_plans(id,owner,created,expires,filename,source_hash,payload,status) values(?,?,?,?,?,?,?,'pending')",
            (
                plan_id,
                account["id"],
                created,
                created + 3600,
                x.filename,
                source_hash,
                json.dumps(
                    {
                        "format": source_format,
                        "data": payload,
                        "rule": rule,
                        "goal": x.goal,
                        "schema_mapping": schema_mapping,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            ),
        )
    return JSONResponse(
        {
            "ref": plan_id,
            "status": "pending_admin_review" if account.get("role") != "admin" else "ready_for_approval",
            "role": account.get("role", "member"),
            "filename": x.filename,
            "source_format": source_format,
            "source_hash": source_hash,
            "schema": mask_schema(schema),
            "schema_mapping": schema_mapping,
            "typed_rule": rule,
            "instruction": {
                "text": x.goal,
                "status": "compiled" if rule else ("unsupported" if x.goal.strip() else "none"),
                "operation": rule,
            },
            "quality": payload["quality"],
            "invalid_counts": payload["invalid_counts"],
            "duplicates_removed": payload["duplicates_removed"],
            "outliers": payload["outliers"][:50],
            "pii": payload["pii"],
            "preview": {
                "accepted": payload["rows"][:12],
                "held": payload["held"][:12],
                "flagged": payload["flagged"][:30],
                "filled": payload["filled"][:50],
            },
            "operations": operations,
            "expires_at": created + 3600,
        }
    )


@app.get("/advanced/pending")
def advanced_pending(account=Depends(user)):
    admin(account["id"])
    with db() as conn:
        records = conn.execute(
            "select p.id,p.owner,p.created,p.expires,p.filename,p.payload,a.name as uploader "
            "from advanced_plans p join accounts a on a.id=p.owner "
            "where p.status='pending' and p.expires>=? order by p.created",
            (time.time(),),
        ).fetchall()
    result = []
    for row in records:
        data = json.loads(row["payload"])
        result.append({
            "ref": row["id"], "owner": row["owner"], "uploader": row["uploader"],
            "created": row["created"], "expires": row["expires"], "filename": row["filename"],
            "format": data["format"], "quality": data["data"]["quality"],
            "instruction": {"text": data.get("goal", ""), "status": "compiled" if data.get("rule") else ("unsupported" if data.get("goal", "").strip() else "none"), "operation": data.get("rule")},
            "schema_mapping": data.get("schema_mapping", {}), "schema": data["data"]["schema"], "preview": {
                "accepted": data["data"]["rows"][:10], "held": data["data"]["held"][:10],
                "flagged": data["data"]["flagged"][:30], "filled": data["data"]["filled"][:50],
            }, "operations": data["data"]["operations"],
        })
    return {"pending": result}


@app.post("/advanced/approve")
def advanced_approve(x: Approve, account=Depends(user)):
    admin(account["id"])
    now = int(time.time())
    with db(True) as conn:
        row = conn.execute(
            "select * from advanced_plans where id=? and status='pending' and expires>=?",
            (x.ref, now),
        ).fetchone()
        check(row, "Review expired, already approved or not found.", 409)
        payload = json.loads(row["payload"])
        changed = conn.execute(
            "update advanced_plans set status='approved',reviewed_by=?,reviewed_at=? where id=? and status='pending' and expires>=?",
            (account["id"], now, x.ref, now),
        ).rowcount
        check(changed == 1, "Another administrator already processed this review.", 409)
        version_id = secrets.token_hex(16)
        policy = {"operations": payload["data"]["operations"], "typed_rule": payload.get("rule")}
        conn.execute(
            "insert into advanced_versions(id,owner,created,filename,source_format,content,quality,policy,parent_id,approved_by) values(?,?,?,?,?,?,?,?,?,?)",
            (version_id, row["owner"], now, row["filename"], payload["format"],
             json.dumps(payload["data"], ensure_ascii=False, separators=(",", ":")),
             json.dumps(payload["data"]["quality"], separators=(",", ":")),
             json.dumps(policy, ensure_ascii=False, separators=(",", ":")),
             None, account["id"]),
        )
    version = {
        "id": version_id, "created": now, "filename": row["filename"],
        "quality": payload["data"]["quality"], "parent_id": None,
    }
    return {"approved": True, "version": version}


@app.post("/advanced/reject")
def advanced_reject(x: Approve, account=Depends(user)):
    admin(account["id"])
    with db(True) as conn:
        changed = conn.execute(
            "update advanced_plans set status='rejected',reviewed_by=?,reviewed_at=? "
            "where id=? and status='pending' and expires>=?",
            (account["id"], int(time.time()), x.ref, time.time()),
        ).rowcount
    check(changed, "Review expired, already processed or not found.", 409)
    return {"rejected": True}


@app.get("/advanced/versions")
def advanced_versions(account=Depends(user)):
    with db() as conn:
        if account.get("role") == "admin":
            rows = conn.execute(
                "select v.id,v.owner,v.created,v.filename,v.source_format,v.quality,v.parent_id,a.name as uploader "
                "from advanced_versions v join accounts a on a.id=v.owner order by v.created desc limit 100"
            ).fetchall()
        else:
            rows = conn.execute(
                "select v.id,v.owner,v.created,v.filename,v.source_format,v.quality,v.parent_id,a.name as uploader "
                "from advanced_versions v join accounts a on a.id=v.owner where v.owner=? order by v.created desc limit 100",
                (account["id"],),
            ).fetchall()
    return {"versions": [{
        "id": r["id"], "owner": r["owner"], "created": r["created"],
        "filename": r["filename"], "format": r["source_format"],
        "quality": json.loads(r["quality"]), "parent_id": r["parent_id"], "uploader": r["uploader"]
    } for r in rows]}


@app.post("/advanced/rollback")
def advanced_rollback(x: Approve, account=Depends(user)):
    admin(account["id"])
    with db() as conn:
        row = conn.execute("select * from advanced_versions where id=?", (x.ref,)).fetchone()
    check(row, "Dataset version not found.", 404)
    payload = json.loads(row["content"])
    version = create_version(
        row["owner"], row["filename"], row["source_format"], payload,
        {"rollback_from": x.ref, "operations": payload.get("operations", [])},
        account["id"], parent_id=x.ref,
    )
    return {"rolled_back": True, "version": version}


def _sql_literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def csv_safe(value):
    value = "" if value is None else str(value)
    if (value and ord(value[0]) in (9, 10, 13)) or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def build_csv(headers, rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([csv_safe(row.get(h, "")) for h in headers])
    return out.getvalue().encode("utf-8")


def build_json(payload):
    headers = payload["headers"]
    schema = payload.get("schema", {})
    typed_rows = []
    for row in payload["rows"]:
        converted = {}
        for header in headers:
            value = row.get(header, "")
            if schema.get(header, {}).get("type") == "numeric" and value not in ("", None):
                numeric = _numeric(str(value))
                if numeric is not None and math.isfinite(numeric):
                    value = int(numeric) if numeric.is_integer() else numeric
            converted[header] = value
        typed_rows.append(converted)
    document = {
        "accepted": typed_rows,
        "held": payload["held"],
        "quality": payload["quality"],
        "schema": schema,
    }
    return json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def build_sql(headers, rows, filename, schema=None):
    table = re.sub(r"[^a-zA-Z0-9_]", "_", Path(filename).stem).strip("_").lower() or "cleaned_data"
    if table[0].isdigit():
        table = "dataset_" + table
    cols = ", ".join('"' + h.replace('"', '""') + '"' for h in headers)
    schema = schema or {}
    values = []
    for row in rows:
        sql_values = []
        for h in headers:
            value = row.get(h, "")
            if schema.get(h, {}).get("type") == "numeric" and value not in ("", None):
                numeric = _numeric(str(value))
                if numeric is not None and math.isfinite(numeric):
                    sql_values.append(str(int(numeric)) if numeric.is_integer() else repr(numeric))
                    continue
            sql_values.append(_sql_literal(value))
        vals = ", ".join(sql_values)
        values.append(f'INSERT INTO "{table}" ({cols}) VALUES ({vals});')
    return ("\n".join(values) + "\n").encode("utf-8")


def build_xlsx(payload):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Accepted"
    headers = payload["headers"]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="27342F")
    for row in payload["rows"]:
        cells = []
        for h in headers:
            value = row.get(h, "")
            kind = payload["schema"].get(h, {}).get("type")
            if kind == "numeric" and value not in ("", None):
                number = _numeric(str(value))
                if number is not None and math.isfinite(number):
                    value = int(number) if number.is_integer() else number
            cells.append(value)
        sheet.append(cells)
    for row in sheet.iter_rows():
        for cell in row:
            cell.data_type = "s" if isinstance(cell.value, str) else cell.data_type
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for col in sheet.columns:
        width = min(36, max(12, max(len(str(cell.value or "")) for cell in list(col)[:200]) + 2))
        sheet.column_dimensions[col[0].column_letter].width = width
    if payload.get("held"):
        held = workbook.create_sheet("Held")
        held.append(["Source record", "Reason", *headers])
        for cell in held[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="8E3B2B")
        for item in payload["held"]:
            held.append([item["record"], item["reason"], *item["values"]])
        for row in held.iter_rows():
            for cell in row:
                cell.data_type = "s" if isinstance(cell.value, str) else cell.data_type
    stream = io.BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def _pdf_text(value):
    value = str(value).encode("ascii", "replace").decode("ascii")
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(payload):
    q = payload["quality"]
    lines = [
        "Sieve - Data Quality Report",
        f"Dataset: {payload.get('filename', 'cleaned dataset')}",
        f"Records before: {q['records_before']}    Accepted: {q['records_after']}    Held: {len(payload['held'])}",
        f"Completeness before: {q['completeness_before']}%    After: {q['completeness_after']}%",
        f"Duplicates removed: {payload['duplicates_removed']}    Missing values filled: {payload['missing_filled']}",
        "Invalid and review counts:",
    ]
    lines += [f"  {k}: {v}" for k, v in sorted(payload["invalid_counts"].items())] or ["  None"]
    lines += [f"PII detected (masked in exports): {k} {v}" for k, v in sorted(payload["pii"].items())]
    lines += [f"Outlier flags: {len(payload['outliers'])}", " ", "Before / after completeness"]
    commands = ["BT /F1 18 Tf 42 752 Td (" + _pdf_text(lines[0]) + ") Tj ET"]
    y = 722
    for line in lines[1:]:
        commands.append("BT /F1 10 Tf 42 " + str(y) + " Td (" + _pdf_text(line) + ") Tj ET")
        y -= 18
    before = max(0, min(100, float(q["completeness_before"])))
    after = max(0, min(100, float(q["completeness_after"])))
    before_records = max(0, int(q["records_before"]))
    after_records = max(0, int(q["records_after"]))
    record_width = 500 * after_records / max(1, before_records)
    commands += [
        "0.15 0.20 0.18 rg 42 238 500 13 re f",
        f"0.96 0.35 0.11 rg 42 238 {record_width:.2f} 13 re f",
        "BT /F1 9 Tf 42 258 Td (Accepted records / original records) Tj ET",
        "0.15 0.20 0.18 rg 42 330 500 13 re f",
        f"0.96 0.35 0.11 rg 42 330 {5 * before:.2f} 13 re f",
        "0.15 0.20 0.18 rg 42 294 500 13 re f",
        f"0.96 0.35 0.11 rg 42 294 {5 * after:.2f} 13 re f",
        "BT /F1 9 Tf 42 350 Td (Completeness before) Tj ET",
        "BT /F1 9 Tf 42 314 Td (Completeness after) Tj ET",
        "BT /F1 9 Tf 42 270 Td (Bars represent percent of non-empty cells.) Tj ET",
        f"BT /F1 9 Tf 42 220 Td (Records: {after_records} accepted of {before_records} original.) Tj ET",
        "BT /F1 8 Tf 42 38 Td (Generated by Sieve. PII values are not printed in this report.) Tj ET",
    ]
    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n%Sieve\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(objects)+1}\n".encode())
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return bytes(pdf)


@app.get("/advanced/export/{version_id}/{fmt}")
def advanced_export(version_id: str, fmt: Literal["csv", "json", "sql", "xlsx", "pdf", "held-csv"], account=Depends(user)):
    with db() as conn:
        row = conn.execute("select * from advanced_versions where id=?", (version_id,)).fetchone()
    check(row and (account.get("role") == "admin" or row["owner"] == account["id"]), "Dataset not found.", 404)
    payload = json.loads(row["content"])
    filename = Path(row["filename"]).stem
    try:
        if fmt == "csv":
            data, mime, ext = build_csv(payload["headers"], payload["rows"]), "text/csv", "csv"
        elif fmt == "held-csv":
            held_rows = [{"record": r["record"], "reason": r["reason"], **dict(zip(payload["headers"], r["values"]))} for r in payload["held"]]
            held_headers = ["record", "reason", *payload["headers"]]
            data, mime, ext = build_csv(held_headers, held_rows), "text/csv", "held.csv"
        elif fmt == "json":
            data = build_json(payload)
            mime, ext = "application/json", "json"
        elif fmt == "sql":
            data, mime, ext = build_sql(payload["headers"], payload["rows"], filename, payload.get("schema")), "application/sql", "sql"
        elif fmt == "xlsx":
            data, mime, ext = build_xlsx(payload), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
        else:
            data, mime, ext = build_pdf(dict(payload, filename=row["filename"])), "application/pdf", "pdf"
    except ImportError as exc:
        raise HTTPException(503, "The requested export dependency is not installed.") from exc
    return {"filename": f"{filename}.{ext}", "content_type": mime, "data_b64": base64.b64encode(data).decode("ascii")}


@app.get("/advanced/members")
def advanced_members(account=Depends(user)):
    admin(account["id"])
    with db() as conn:
        rows = conn.execute("select id,name,role from accounts where expires is null order by name").fetchall()
    return {"members": [dict(id=r["id"], username=r["name"], role=r["role"]) for r in rows]}


@app.post("/advanced/members")
def advanced_create_member(x: MemberInput, account=Depends(user)):
    admin(account["id"])
    try:
        provision(x.username.casefold(), x.password, role="member")
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "That username already exists.") from exc
    return {"created": True, "username": x.username.casefold(), "role": "member"}


@app.get("/advanced/schedules")
def advanced_schedules(account=Depends(user)):
    with db() as conn:
        rows = conn.execute("select * from advanced_schedules where enabled=1 order by created desc").fetchall()
    schedules = [{
        "id": r["id"], "name": r["name"], "enabled": bool(r["enabled"]),
        "created": r["created"], "next_run": r["next_run"],
    } for r in rows]
    if account.get("role") == "admin":
        for item, row in zip(schedules, rows):
            item.update(last_run=row["last_run"], last_error=row["last_error"])
    return {"schedules": schedules}


@app.post("/advanced/schedules")
def advanced_create_schedule(x: ScheduleInput, account=Depends(user)):
    admin(account["id"])
    sid = secrets.token_hex(16)
    now = int(time.time())
    with db(True) as conn:
        conn.execute(
            "insert into advanced_schedules(id,owner,name,goal,date_order,missing,use_fuzzy,enabled,created,next_run) values(?,?,?,?,?,?,?,1,?,?)",
            (sid, account["id"], x.name, x.goal, x.date_order,
             json.dumps(x.missing), int(x.use_fuzzy), now, now + 7 * 86400),
        )
    return {"id": sid, "weekly": True, "next_run": now + 7 * 86400}


@app.post("/advanced/inbox")
def advanced_inbox(x: InboxInput, account=Depends(user)):
    content = decode_upload(x.content_b64)
    with db() as conn:
        schedule = conn.execute("select id,enabled from advanced_schedules where id=?", (x.schedule_id,)).fetchone()
    check(schedule and schedule["enabled"], "Weekly schedule not found or disabled.", 404)
    check(x.filename.casefold().endswith((".csv", ".tsv", ".json", ".xlsx")), "Unsupported file type.")
    file_id = secrets.token_hex(16)
    with db(True) as conn:
        member_pending = conn.execute(
            "select count(*) from advanced_inbox where uploaded_by=? and processed=0",
            (account["id"],),
        ).fetchone()[0]
        pending_count, pending_bytes = conn.execute(
            "select count(*),coalesce(sum(length(content)),0) from advanced_inbox where processed=0"
        ).fetchone()
        check(member_pending < 20, "You already have 20 pending scheduled uploads. Wait for processing.", 429)
        check(pending_count < 100 and pending_bytes + len(content) <= 50_000_000,
              "The workspace scheduled-upload queue is full. Try again after files are processed.", 429)
        conn.execute(
            "insert into advanced_inbox(id,schedule_id,uploaded_by,filename,content,created) values(?,?,?,?,?,?)",
            (file_id, x.schedule_id, account["id"], x.filename, sqlite3.Binary(content), int(time.time())),
        )
    return {"queued": True, "file_id": file_id, "message": "The file will be cleaned by the approved weekly policy on its next scheduled run."}

@app.get("/advanced/inbox")
def advanced_inbox_status(account=Depends(user)):
    with db() as conn:
        if account.get("role") == "admin":
            rows = conn.execute(
                "select i.id,i.schedule_id,i.uploaded_by,i.filename,i.created,i.processed,i.error,s.name as schedule,a.name as uploader "
                "from advanced_inbox i join advanced_schedules s on s.id=i.schedule_id "
                "join accounts a on a.id=i.uploaded_by order by i.created desc limit 100"
            ).fetchall()
        else:
            rows = conn.execute(
                "select i.id,i.schedule_id,i.uploaded_by,i.filename,i.created,i.processed,i.error,s.name as schedule "
                "from advanced_inbox i join advanced_schedules s on s.id=i.schedule_id "
                "where i.uploaded_by=? order by i.created desc limit 100",
                (account["id"],),
            ).fetchall()
    return {"files": [{
        "id": row["id"], "filename": row["filename"], "schedule": row["schedule"],
        "created": row["created"], "processed": bool(row["processed"]),
        "error": row["error"], "uploader": row["uploader"] if "uploader" in row.keys() else None,
    } for row in rows]}


def run_due_schedules():
    now = int(time.time())
    with db() as conn:
        schedules = conn.execute("select * from advanced_schedules where enabled=1 and next_run<=?", (now,)).fetchall()
    for schedule in schedules:
        try:
            with db() as conn:
                files = conn.execute("select * from advanced_inbox where schedule_id=? and processed=0 order by created", (schedule["id"],)).fetchall()
            for item in files:
                try:
                    missing = json.loads(schedule["missing"])
                    worker_result = advanced_sandbox(
                        "clean", item["filename"], bytes(item["content"]),
                        goal=schedule["goal"], date_order=schedule["date_order"],
                        missing=missing, use_fuzzy=bool(schedule["use_fuzzy"]),
                    )
                    headers = worker_result["headers"]
                    source_format = worker_result["source_format"]
                    schema_mapping = worker_result["schema_mapping"]
                    operations = worker_result["operations"]
                    rule = worker_result["rule"]
                    cleaned = worker_result["cleaned"]
                    if schedule["goal"].strip() and rule is None:
                        raise ValueError("Scheduled natural-language instruction could not be compiled into a typed operation.")
                    payload = public_result(headers, cleaned, operations)
                    version_id = secrets.token_hex(16)
                    version_created = int(time.time())
                    version_policy = {
                        "operations": operations, "typed_rule": rule,
                        "schema_mapping": schema_mapping, "schedule_id": schedule["id"],
                    }
                    with db(True) as conn:
                        conn.execute(
                            "insert into advanced_versions(id,owner,created,filename,source_format,content,quality,policy,parent_id,approved_by) values(?,?,?,?,?,?,?,?,?,?)",
                            (version_id, item["uploaded_by"], version_created, item["filename"], source_format,
                             json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                             json.dumps(payload["quality"], separators=(",", ":")),
                             json.dumps(version_policy, ensure_ascii=False, separators=(",", ":")),
                             None, schedule["owner"]),
                        )
                        updated = conn.execute(
                            "update advanced_inbox set processed=1,content=x'',error=null where id=? and processed=0",
                            (item["id"],),
                        ).rowcount
                        check(updated == 1, "Scheduled upload was already processed.", 409)
                except Exception as exc:
                    with db(True) as conn:
                        conn.execute("update advanced_inbox set processed=1,content=x'',error=? where id=?", (str(exc)[:300], item["id"]))
            with db(True) as conn:
                conn.execute("update advanced_schedules set last_run=?,next_run=?,last_error=null where id=?",
                             (now, now + 7 * 86400, schedule["id"]))
        except Exception as exc:
            with db(True) as conn:
                conn.execute("update advanced_schedules set last_error=? where id=?", (str(exc)[:300], schedule["id"]))


def _scheduler():
    while not scheduler_stop.wait(30):
        try:
            run_due_schedules()
        except Exception:
            pass


@app.on_event("startup")
def start_advanced_scheduler():
    global scheduler_thread
    if scheduler_thread is None or not scheduler_thread.is_alive():
        scheduler_stop.clear()
        scheduler_thread = threading.Thread(target=_scheduler, name="sieve-weekly-scheduler", daemon=True)
        scheduler_thread.start()


@app.on_event("shutdown")
def stop_advanced_scheduler():
    scheduler_stop.set()
