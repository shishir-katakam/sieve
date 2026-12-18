"""Exercise Sieve and an actual Ollama server over HTTP with synthetic data."""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import httpx


def main():
    model = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
    url = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    report = {"engine": "ollama", "model": model, "tests": []}
    with httpx.Client(trust_env=False, timeout=15) as client:
        report["version"] = (
            client.get(url + "/api/version").raise_for_status().json()["version"]
        )
        models = client.get(url + "/api/tags").raise_for_status().json()["models"]
        found = next((m for m in models if m["name"] == model), None)
        if not found:
            raise SystemExit(
                "Choose a local model already installed on the Ollama server."
            )
        report["digest"] = found["digest"]
    cases = [
        (
            "Normalize and validate emails in this mailing list. Deduplicate by email.",
            "contacts",
            "email",
            1,
        ),
        (
            "Only trim whitespace. Keep all duplicate rows and empty fields.",
            "minimal",
            "none",
            5,
        ),
        (
            "Require all fields, remove incomplete records and drop exact duplicates.",
            "strict",
            "full",
            3,
        ),
        (
            "Keep blank cells but remove duplicate rows by exact row match.",
            "preserve",
            "full",
            4,
        ),
        ("Retain blank values, don't merge records.", "preserve", "none", 5),
        ("Require every field and keep all duplicates.", "strict", "none", 4),
        ("Validate email addresses and keep all duplicates.", "contacts", "none", 3),
        (
            "Keep rows with missing values and discard identical records.",
            "preserve",
            "full",
            4,
        ),
    ]
    csv = "name,email,city\nAna,ANA@example.org, Pune \nAna,ANA@example.org, Pune \nBea,ana@example.org,Delhi\nYo,bad,Mumbai\nAli,,Chennai"
    with tempfile.TemporaryDirectory() as t:
        password = secrets.token_hex(22)
        env = dict(
            os.environ,
            ALLOW_DEMO="0",
            DB_PATH=t + "/sieve.db",
            PUBLIC_ORIGIN="",
            SECURE_COOKIE="0",
            OLLAMA_MODEL=model,
            OLLAMA_URL=url,
        )
        cwd = Path(__file__).resolve().parent
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import platform_api as p,sys; p.provision('checker',sys.stdin.read())",
            ],
            cwd=cwd,
            input=password.encode(),
            env=env,
            check=True,
        )
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen(
            [sys.executable, "manage.py", "run", "--port", str(port)],
            env=env,
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=105
            ) as c:
                for _ in range(160):
                    try:
                        c.get("/health").raise_for_status()
                        break
                    except httpx.TransportError:
                        time.sleep(0.2)
                c.post(
                    "/auth", json={"name": "checker", "password": password}
                ).raise_for_status()
                for goal, strategy, dedup, expected in cases:
                    start = time.monotonic()
                    r = c.post(
                        "/api",
                        json=dict(action="plan", engine="ollama", goal=goal, raw=csv),
                    )
                    item = dict(
                        goal=goal,
                        expected=[strategy, dedup, expected],
                        status=r.status_code,
                        passed=False,
                    )
                    if r.is_success:
                        plan = r.json()
                        item["model_policy"] = plan["model_policy"]
                        assert plan["model_policy"]
                        check = (
                            c.post(
                                "/api",
                                json=dict(action="approve", ref=plan["ref"], raw=csv),
                            )
                            .raise_for_status()
                            .json()
                        )
                        actual = [
                            plan["policy"]["strategy"],
                            plan["policy"]["dedup"],
                            check["kept"],
                        ]
                        only_once = (
                            c.post(
                                "/api",
                                json=dict(action="approve", ref=plan["ref"], raw=csv),
                            ).status_code
                            == 409
                        )
                        item.update(
                            actual=actual,
                            replay_blocked=only_once,
                            passed=only_once
                            and actual == item["expected"]
                            and check["kept"] + check["held"] == 5
                            and check["fingerprint"] == check["audit"]["fp"],
                        )
                    item["elapsed_ms"] = round((time.monotonic() - start) * 1000)
                    report["tests"].append(item)
                    print(item, file=sys.stderr, flush=True)
        finally:
            proc.terminate()
            proc.wait()
    print(json.dumps(report, indent=2))
    return int(not all(r["passed"] for r in report["tests"]))


if __name__ == "__main__":
    sys.exit(main())
