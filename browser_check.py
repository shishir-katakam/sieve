"""Launch the app with a fresh temporary database and exercise the UI."""

import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

root = Path(__file__).parent
product = (root / "name.txt").read_text().strip()


def exercise(p):
    c = p.click

    def fill(id, v):
        p.fill("#" + id, v)

    def text(id, s):
        expect(p.locator("#" + id)).to_contain_text(s)

    def idle():
        p.wait_for_function("document.body.dataset.busy !== 'true'")

    p.wait_for_selector("#approve")
    text("report", "Deduplicate by email")
    c('[aria-label="Inspect row 2"]')
    text("rowReview", "ARIA@example.org")
    text("rowReview", "aria@example.org")
    expect(p.locator("#rowReview .changed")).to_have_count(1)
    c("#close")
    c("#findRow")
    fill("rowSearch", "Ivy Shah")
    text("page", "of 1")
    text("table", "Ivy Shah")
    c("#clearSearch")
    c("#next")
    text("table", "Ivy Shah")
    c("#prev")
    c('[data-tab="Held"]')
    text("table", "Duplicate")
    c("#approve")
    p.wait_for_selector("#clean")
    with p.expect_download() as dl:
        c("#clean")
    assert dl.value.path().read_text().count("aria@example.org") == 1
    with p.expect_download() as dl:
        c("#held")
    assert "Invalid email" in dl.value.path().read_text()
    c("#runs")
    text("content", "9 accepted")
    c("#close")
    c("#edit")
    fill("raw", "bad,bad\n1,2")
    c("#update")
    text("notice", "unique")
    c("#edit")
    fill("raw", "product;units\n apple ;20\napple;20\nmilk;15")
    p.select_option("#delimiter", ";")
    c("#update")
    text("notice", "policy needs")
    fill(
        "goal",
        "Only trim whitespace and fix column counts. Preserve duplicates and blank cells.",
    )
    c("#plan")
    p.wait_for_selector("#approve")
    c("#config")
    p.select_option("#engine", "manual")
    p.select_option("#strategy", "strict")
    p.select_option("#dedup", "full")
    c("#apply")
    text("report", "Keep the first")
    c("#approve")
    p.wait_for_selector("#clean")
    idle()
    text("table", "apple")
    idle()
    c("#sample")
    text("filename", "contacts.csv")
    p.wait_for_selector("#approve")
    p.set_input_files(
        "#file",
        {
            "name": "check.csv",
            "mimeType": "text/csv",
            "buffer": b"name,email\nJo,jo@example.com\n",
        },
    )
    text("filename", "check.csv")
    p.wait_for_selector("#approve")
    # A late-held row must remain inspectable before authorization.
    c("#edit")
    fill("raw", "name,email\n" + "\n".join(f"Guest {i},bad" for i in range(13)))
    c("#update")
    p.wait_for_selector("#approve")
    c('[data-tab="Held"]')
    c("#next")
    text("table", "Guest 12")
    text("page", "of 13")
    c('tr[data-record="14"]')
    text("rowReview", "Invalid email")
    text("rowReview", "Guest 12")
    c("#correct")
    expect(p.locator("#correctColumn")).to_have_value("1")
    fill("correctValue", "guest12@example.org")
    c("#recheck")
    text("notice", "accepted in the new preview")
    text("table", "guest12@example.org")
    c('[data-tab="Accepted"]')
    text("table", "Guest 12")
    c("#approve")
    p.wait_for_selector("#clean")
    with p.expect_download() as dled:
        c("#clean")
    assert "guest12@example.org" in dled.value.path().read_text()
    p.set_input_files(
        "#file",
        {
            "name": "phones.csv",
            "mimeType": "text/csv",
            "buffer": b"Name,Voicemail\nTina,EXAMPLE\n",
        },
    )
    text("filename", "phones.csv")
    p.wait_for_selector("#approve")
    text("table", "EXAMPLE")
    text("report", "STRICT")
    c("#account")
    c("#exit")
    p.wait_for_selector("#login")
    fill_login = p.locator("input[name=username]")
    fill_login.fill("unknown")
    p.fill("input[name=password]", "invalid")
    c("#login button")
    text("issue", "Check your")
    c("#try")
    p.wait_for_selector(".avatar")


def run():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        port = int(os.getenv("TEST_PORT", "8749"))
        url = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [sys.executable, "manage.py", "demo", "--port", str(port)],
            cwd=root,
            env=dict(
                os.environ,
                DB_PATH=tmp + "/test.db",
                SECURE_COOKIE="0",
                PUBLIC_ORIGIN="",
            ),
            stdout=open(tmp + "/server.log", "w"),
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(250):
                try:
                    urllib.request.urlopen(url + "/health", timeout=1)
                    break
                except OSError:
                    time.sleep(0.1)
            for browser in os.getenv("BROWSERS", "chromium,firefox").split(","):
                path = os.getenv("CHROMIUM_PATH") if browser == "chromium" else None
                b = getattr(pw, browser).launch(executable_path=path)
                for w in [1440, 390]:
                    page = b.new_page(
                        viewport=dict(width=w, height=960),
                        reduced_motion="reduce" if w == 390 else "no-preference",
                    )
                    errors = []
                    page.on("pageerror", lambda ex: errors.append(str(ex)))
                    page.set_default_timeout(11000)
                    def report_api_failure(response):
                        if response.url.endswith("/api") and response.status >= 400:
                            try:
                                action = response.request.post_data_json.get("action")
                            except Exception:
                                action = "unknown"
                            print(
                                "SIEVE_API_FAILURE",
                                action,
                                response.status,
                                response.text(),
                                flush=True,
                            )
                    page.on("response", report_api_failure)
                    page.goto(url)
                    page.wait_for_selector("#approve")
                    page.wait_for_timeout(650)
                    if os.getenv("SHOTS"):
                        page.screenshot(
                            path=os.environ["SHOTS"] + "/" + product + str(w) + ".png",
                            full_page=True,
                        )
                    if os.getenv("AXE"):
                        page.evaluate(Path(os.environ["AXE"]).read_text())
                        results = page.evaluate(
                            "async()=> (await axe.run()).violations.map(v=>[v.id,v.impact,v.nodes.map(n=>n.target.join()).slice(0,8)])"
                        )
                        print(product, browser, w, "axe", results, flush=True)
                        assert not results, results
                    for width in (
                        [320, 360, 375, 390]
                        if w == 390
                        else [768, 820, 1024, 1280, 1440]
                    ):
                        page.set_viewport_size(dict(width=width, height=960))
                        assert page.evaluate(
                            "document.documentElement.scrollWidth<=innerWidth"
                        ), width
                    exercise(page)
                    assert not errors, errors
                    print(product, browser, w, "PASS", flush=True)
                    page.close()
                b.close()
        except Exception:
            print(Path(tmp + "/server.log").read_text()[-600:])
            if "page" in locals():
                print(errors)
                print(page.locator("body").inner_text(timeout=1500)[-650:])
            raise
        finally:
            proc.terminate()
            proc.wait()


if __name__ == "__main__":
    run()
