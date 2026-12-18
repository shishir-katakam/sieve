"""Boot a new private instance and local HTTPS proxy. Never contacts a provider."""

import argparse
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack

import httpx
from verify_live import verify


def wait_for(proc, func):
    for _ in range(200):
        if proc.poll() is not None:
            raise RuntimeError("Service exited. Check that ports are available.")
        try:
            if func():
                return
        except (httpx.TransportError, OSError):
            pass
        time.sleep(0.15)
    raise RuntimeError("Service startup timed out.")


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def scenario(c, report):
    raw = "name,city\nAva,Pune\nAva,Pune\nKai,Delhi\n"
    plan = (
        c.post(
            "/api",
            json={
                "action": "plan",
                "raw": raw,
                "goal": "require all fields and remove exact duplicates",
            },
        )
        .raise_for_status()
        .json()
    )
    data = {"action": "approve", "ref": plan["ref"], "raw": raw}
    approval = c.post("/api", json=data).raise_for_status().json()
    assert (
        approval["held"] == 1
        and approval["kept"] == 2
        and c.post("/api", json=data).status_code == 409
    )
    report["passed"] += ["sandbox plan", "approval", "duplicate approval rejected"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--caddy", default="caddy", help="Caddy executable")

    args = parser.parse_args()
    cwd = Path(__file__).resolve().parent
    name = (cwd / "name.txt").read_text().strip()
    index = {"Relay": 1, "Sieve": 2, "Ledger": 3}[name]
    port = 8100 + index
    domain = f"localhost:{8440+index}"
    url = "https://" + domain
    secret = secrets.token_hex(26)
    account = "AC" + secrets.token_hex(16)
    password = secrets.token_hex(18)
    with tempfile.TemporaryDirectory() as t, ExitStack() as stack:
        env = dict(
            os.environ,
            DB_PATH=t + "/check.db",
            PUBLIC_ORIGIN=url,
            ALLOW_DEMO="0",
            SECURE_COOKIE="1",
            PHONE_OWNER="checker",
            TWILIO_URL=url + "/phone",
            TWILIO_ACCOUNT_SID=account,
            TWILIO_AUTH_TOKEN=secret,
            TZ_NAME="Asia/Kolkata",
            OLLAMA_URL="",
            XDG_CONFIG_HOME=t,
            XDG_DATA_HOME=t,
            HOME=t,
        )
        env[name.upper() + "_DOMAIN"] = domain
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import platform_api as p,sys;p.provision('checker',sys.stdin.read())",
            ],
            input=password.encode(),
            cwd=cwd,
            env=env,
            check=True,
        )
        proc = subprocess.Popen(
            [sys.executable, "manage.py", "run", "--port", str(port)],
            cwd=cwd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        stack.callback(stop, proc)
        with httpx.Client(trust_env=False, timeout=2) as test:
            wait_for(
                proc, lambda: test.get(f"http://127.0.0.1:{port}/health").is_success
            )
        config = Path(t) / "Caddyfile"
        config.write_text(
            "{\n admin off\n local_certs\n skip_install_trust\n auto_https disable_redirects\n}\n"
            + (cwd / "Caddyfile")
            .read_text()
            .replace("    encode gzip", "    bind 127.0.0.1\n    encode gzip")
        )
        proxy = subprocess.Popen(
            [args.caddy, "run", "--config", str(config), "--adapter", "caddyfile"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        stack.callback(stop, proxy)
        ca = Path(t) / "caddy/pki/authorities/local/root.crt"
        wait_for(proxy, ca.exists)
        with httpx.Client(
            verify=ssl.create_default_context(cafile=str(ca)),
            trust_env=False,
            base_url=url,
            headers={"Origin": url},
            timeout=20,
        ) as c:
            wait_for(proxy, lambda: c.get("/health").is_success)
            report = verify(url, "checker", str(ca), password)
            report["scope"] = (
                "Local HTTPS, temporary database, private CA, no public traffic"
            )
            c.post(
                "/auth", json={"name": "checker", "password": password}
            ).raise_for_status()
            scenario(c, report)

            c.post("/logout", json={}).raise_for_status()
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
