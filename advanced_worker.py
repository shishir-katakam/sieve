"""Restricted worker for expanded CSV/TSV/XLSX/JSON data processing."""
import base64
import codecs
import json
import _strptime  # datetime.strptime imports this lazily; load it before seccomp.
import resource
import sys

# Load all trusted code and parsers before the seccomp filter denies file access.
from advanced_engine import clean_rows, detect_pii, infer_types, parse_upload, plan_operations
from defusedxml import ElementTree as _defused_etree
from openpyxl import load_workbook as _load_workbook
from openpyxl.reader.excel import ExcelReader as _ExcelReader
from isolation import restrict

# The codec registry imports utf_8_sig lazily; preload before denying file opens.
codecs.lookup('utf-8-sig')

resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
resource.setrlimit(resource.RLIMIT_AS, (384 * 1024**2,) * 2)
resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_NOFILE, (8, 8))

restrict()


def run(data):
    filename = data["filename"]
    content = base64.b64decode(data["content_b64"], validate=True)
    headers, rows, source_format, schema_mapping = parse_upload(filename, content)

    if data["action"] == "profile":
        return {
            "headers": headers,
            "source_format": source_format,
            "schema_mapping": schema_mapping,
            "schema": infer_types(headers, rows),
            "pii": detect_pii(rows),
            "row_count": len(rows),
        }

    if data["action"] != "clean":
        raise ValueError("Unsupported worker action.")

    missing = data.get("missing") or {}
    unknown = set(missing) - set(headers)
    if unknown:
        raise ValueError(
            "Missing-value strategy refers to an unknown column: "
            + ", ".join(sorted(unknown))
        )

    operations, schema, rule = plan_operations(
        headers,
        rows,
        data.get("goal", ""),
        data.get("date_order", "DMY"),
        missing,
        bool(data.get("use_fuzzy", True)),
    )
    cleaned = clean_rows(headers, rows, operations, mask_pii=False)
    return {
        "headers": headers,
        "source_format": source_format,
        "schema_mapping": schema_mapping,
        "schema": schema,
        "operations": operations,
        "rule": rule,
        "cleaned": cleaned,
    }


try:
    request = json.loads(sys.stdin.buffer.read())
    result = run(request)
    sys.stdout.buffer.write(
        json.dumps(result, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    )
except Exception as exc:
    error = str(exc).replace("\x00", "")[:400]
    sys.stdout.buffer.write(
        json.dumps({"error": error or type(exc).__name__}, separators=(",", ":")).encode()
    )
