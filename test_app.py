import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi.testclient import TestClient

tmp = tempfile.TemporaryDirectory()
os.environ.update(
    DB_PATH=tmp.name + "/unit.db",
    ALLOW_DEMO="1",
    SECURE_COOKIE="0",
    PUBLIC_ORIGIN="",
    METRICS_KEY=secrets.token_hex(24),
)
import platform_api as base
from app import app


def post(c, action, **kwargs):
    return c.post("/api", json=dict(action=action, **kwargs))


def good(c, action, **kwargs):
    r = post(c, action, **kwargs)
    assert r.status_code == 200, (r.status_code, r.text[:140])
    return r.json()


def client(guest=True):
    c = TestClient(app)
    r = c.post(
        "/auth",
        json={"guest": True} if guest else {"name": "tester", "password": password},
    )
    assert r.status_code == 200, r.text
    return c


password = secrets.token_hex(16)
base.provision("tester", password)


class Common(unittest.TestCase):
    def setUp(self):
        base.buckets.clear()

    def test_private_cache_and_asset_revalidation(self):
        c = client()
        self.assertEqual(c.get("/session").headers["cache-control"], "no-store")
        self.assertEqual(post(c, "list").headers["cache-control"], "no-store")
        res = c.get("/static/client.js")
        self.assertEqual(res.headers["cache-control"], "public, no-cache")
        self.assertEqual(
            c.get(
                "/static/client.js", headers={"If-None-Match": res.headers["etag"]}
            ).status_code,
            304,
        )

    def test_disabling_demo_revokes_guest_access(self):
        c = client()
        with patch.object(base, "demo", False):
            self.assertEqual(post(c, "list").status_code, 401)
            self.assertEqual(c.post("/auth", json={"guest": True}).status_code, 403)
            self.assertEqual(post(client(False), "list").status_code, 200)

    def test_successful_auth_clears_account_strikes(self):
        for _ in range(7):
            base.limited(("login", "tester"), 8)
        c = client(False)
        self.assertNotIn(("login", "tester"), base.buckets)
        self.assertIn(("auth", "testclient"), base.buckets)
        self.assertEqual(c.post("/auth", json={"guest": "false"}).status_code, 422)

    def test_password_change_revokes_all_sessions(self):
        name = "private_" + secrets.token_hex(6)
        base.provision(name, password)
        users = [TestClient(app), TestClient(app)]
        for c in users:
            self.assertEqual(
                c.post("/auth", json=dict(name=name, password=password)).status_code,
                200,
            )
        base.provision(name, secrets.token_hex(21), reset=True)
        for c in users:
            self.assertEqual(post(c, "list").status_code, 401)

    def test_readiness(self):
        c = TestClient(app)
        self.assertTrue(c.get("/health").json()["ready"])
        self.assertIn("frame-ancestors", c.get("/").headers["content-security-policy"])

    def test_login_and_logout(self):
        c = client(False)
        self.assertTrue(c.get("/session").json()["account"])
        self.assertEqual(post(c, "list").status_code, 200)
        c.post("/logout", json={})
        self.assertEqual(post(c, "list").status_code, 401)

    def test_password_not_logged_in_validation(self):
        c = TestClient(app)
        self.assertNotIn(
            password, c.post("/auth", json={"password": password * 12}).text
        )
        self.assertEqual(
            c.post("/auth", json={"name": "tester", "password": "bad"}).status_code, 401
        )

    def test_abuse_throttle(self):
        c = TestClient(app)
        for i in range(8):
            base.limited(("login", "tester"), 8)
        self.assertEqual(
            c.post("/auth", json={"name": "tester", "password": "bad"}).status_code, 429
        )

    def test_origin(self):
        self.assertEqual(
            client()
            .post(
                "/api",
                json={"action": "list"},
                headers={"Origin": "https://other.test"},
            )
            .status_code,
            403,
        )

    def test_invalid_payload(self):
        c = client()
        self.assertEqual(post(c, "list", extra=1).status_code, 422)
        self.assertEqual(c.post("/api", json={"x": "q" * 1800000}).status_code, 413)

    def test_session_expiry(self):
        c = client()
        with base.db(True) as db:
            db.execute(
                "update sessions set expires=0 where hash=?",
                (base.digest(c.cookies[base.cookie]),),
            )
        self.assertEqual(post(c, "list").status_code, 401)

    def test_metrics(self):
        c = TestClient(app)
        self.assertEqual(c.get("/metrics").status_code, 403)
        self.assertEqual(
            c.get(
                "/metrics",
                headers={"authorization": "Bearer " + os.environ["METRICS_KEY"]},
            ).status_code,
            200,
        )

    def test_guest_delete(self):
        c = client()
        owner = c.get("/session").json()["account"]["id"]
        c.post("/logout", json={})
        with base.db() as db:
            self.assertIsNone(
                db.execute("select id from accounts where id=?", (owner,)).fetchone()
            )

    def test_backup_restore(self):
        dest = tmp.name + "/backup.db"
        subprocess.run([sys.executable, "manage.py", "backup", dest], check=True)
        from contextlib import closing

        with closing(sqlite3.connect(dest)) as c:
            self.assertEqual(c.execute("pragma integrity_check").fetchone()[0], "ok")
            self.assertEqual(
                c.execute("select count(*) from sessions").fetchone()[0], 0
            )
            self.assertEqual(
                c.execute(
                    'select count(*) from accounts where name="tester"'
                ).fetchone()[0],
                1,
            )
        subprocess.run(
            [
                sys.executable,
                "-c",
                'from platform_api import resolve,db; from app import app; from fastapi.testclient import TestClient; import os; c=TestClient(app); assert c.post("/auth",json={"name":"tester","password":os.environ["RESTORE_PASSWORD"]}).status_code==200; assert c.post("/api",json={"action":"list"}).status_code==200',
            ],
            env=dict(os.environ, DB_PATH=dest, RESTORE_PASSWORD=password),
            check=True,
        )


class Domain(unittest.TestCase):
    def setUp(self):
        base.buckets.clear()
        self.c = client()

    sample = "Name,Email\n Alice ,A@b.com\nAna,a@b.com\nBob,broken\nNo,\nExtra,x,y\nÉmile,e@x.com"
    goal = "Validate emails and deduplicate by email"

    def plan(self):
        return good(self.c, "plan", raw=self.sample, goal=self.goal)

    def test_plan_review(self):
        d = self.plan()
        self.assertEqual(d["kept"], 2)
        self.assertEqual(good(self.c, "list")["runs"], [])
        j = good(self.c, "approve", raw=self.sample, ref=d["ref"])
        self.assertEqual(len(j["runs"]), 1)
        self.assertEqual(j["held"], 4)
        self.assertEqual(j["changed"], 1)
        self.assertIn("Émile", j["clean"])
        self.assertEqual(
            hashlib.sha256((j["clean"] + "\0" + j["rejects"]).encode()).hexdigest(),
            j["fingerprint"],
        )
        self.assertEqual(
            post(self.c, "approve", raw=self.sample, ref=d["ref"]).status_code, 409
        )

    def test_ownership_and_edit(self):
        d = self.plan()
        self.assertEqual(
            post(client(), "approve", raw=self.sample, ref=d["ref"]).status_code, 409
        )
        self.assertEqual(
            post(self.c, "approve", raw=self.sample + "\n", ref=d["ref"]).status_code,
            409,
        )

    def test_racing_approvals(self):
        d = self.plan()
        with ThreadPoolExecutor(2) as p:
            codes = sorted(
                p.map(
                    lambda _: post(
                        self.c, "approve", raw=self.sample, ref=d["ref"]
                    ).status_code,
                    range(2),
                )
            )
        self.assertEqual(codes, [200, 409])

    def test_csv_limits(self):
        for raw in ("a,A\n1,2", 'a,b\n"bad,1', "a,b", "a\n" + "x\n" * 10001, "a\n\x00"):
            self.assertEqual(post(self.c, "plan", raw=raw).status_code, 422)

    def test_formula_and_multiline(self):
        raw = '\ufeffA;B\n"test\nline";=123\nnext;@sum'
        d = good(self.c, "plan", raw=raw, delimiter=";")
        j = good(self.c, "approve", raw=raw, delimiter=";", ref=d["ref"])
        self.assertIn("'=123", j["clean"])
        self.assertEqual(j["kept"], 2)

    def test_policy(self):
        j = good(
            self.c,
            "plan",
            raw="a,b\n1,\n1,",
            policy=dict(strategy="preserve", dedup="none"),
        )
        self.assertEqual(j["kept"], 2)
        self.assertEqual(
            post(
                self.c,
                "plan",
                raw=self.sample,
                policy=dict(strategy="other", dedup="none"),
            ).status_code,
            422,
        )

    def test_ollama_contract(self):
        with patch.dict(os.environ, OLLAMA_URL="http://localhost:11434"), patch(
            "planner.httpx.Client.post"
        ) as mock:
            mock.return_value.json.return_value = dict(
                message={"content": '{"strategy":"strict","dedup":"full"}'}
            )
            d = good(client(False), "plan", raw=self.sample, engine="ollama")
            self.assertEqual(d["policy"]["strategy"], "strict")
            self.assertNotIn("Alice", json.dumps(mock.call_args.kwargs))
            mock.return_value.json.return_value = dict(
                message={"content": '{"strategy":"invalid","dedup":"full"}'}
            )
            self.assertEqual(
                post(
                    client(False), "plan", raw=self.sample, engine="ollama"
                ).status_code,
                502,
            )

    def test_denied_operations(self):
        subprocess.run(
            [
                sys.executable,
                "-c",
                """from isolation import restrict
import socket
restrict()
for test in (lambda:open('/dev/null'),socket.socket):
    try:test()
    except PermissionError:continue
    raise RuntimeError('Access should be denied')
""",
            ],
            check=True,
        )

    def test_timeout_releases_workers(self):
        with patch(
            "app.subprocess.run", side_effect=subprocess.TimeoutExpired("worker", 5)
        ):
            for _ in range(4):
                self.assertEqual(post(self.c, "plan", raw=self.sample).status_code, 408)
        self.plan()

    def test_preview_expires(self):
        d = self.plan()
        with base.db(True) as conn:
            conn.execute("update plans set expires=0 where id=?", (d["ref"],))
        self.assertEqual(
            post(self.c, "approve", raw=self.sample, ref=d["ref"]).status_code, 409
        )

    def test_changed_digest_blocks_export(self):
        d = self.plan()
        with base.db(True) as conn:
            conn.execute("update plans set fp=? where id=?", ("invalid", d["ref"]))
        self.assertEqual(
            post(self.c, "approve", raw=self.sample, ref=d["ref"]).status_code, 409
        )
        self.assertEqual(good(self.c, "list")["runs"], [])

    def test_unrelated_columns_are_unchanged(self):
        raw = "name,voicemail,Email opt in,work_email\nAli,ABC,YES,Ali@EXAMPLE.COM"
        plan = good(self.c, "plan", raw=raw, goal=self.goal)
        self.assertEqual(plan["profile"]["emails"], [3])
        self.assertEqual(
            plan["sample"][0][2:], ["Ali", "ABC", "YES", "ali@example.com"]
        )

    def test_blank_email_is_not_an_identity(self):
        raw = "name,email\nAna,\nAli,\nAda,A@example.org\nAmy,a@example.org"
        d = good(
            self.c, "plan", raw=raw, policy=dict(strategy="preserve", dedup="email")
        )
        self.assertEqual((d["kept"], d["held"]), (3, 1))
        out = good(self.c, "approve", raw=raw, ref=d["ref"])
        self.assertEqual(out["rejected"][0][0], 5)
        self.assertIn("Ana", out["clean"])
        self.assertIn("Ali", out["clean"])

    def test_no_false_email_column(self):
        raw = "name,Voicemail,Email Status\nAli,101,unconfirmed"
        self.assertEqual(post(self.c, "plan", raw=raw, goal=self.goal).status_code, 422)

    def test_negation(self):
        raw = "name,email\nAna,\nAna,\nLee,user@example.org"
        for goal in [
            "Do not remove duplicates or incomplete rows",
            "Keep all rows including blanks and duplicates",
        ]:
            with self.subTest(goal=goal):
                self.assertEqual(good(self.c, "plan", raw=raw, goal=goal)["kept"], 3)

    def test_full_preview_accounts_for_late_rows(self):
        raw = "name,email\n" + "\n".join(f"User{i},bad" for i in range(28))
        plan = good(self.c, "plan", raw=raw, goal=self.goal)
        self.assertEqual(len(plan["review"]["held"]), 28)
        self.assertEqual(plan["review"]["held"][-1], [29, "Invalid email"])

    def test_oversize_rejected_before_worker(self):
        with patch(
            "app.subprocess.run", side_effect=AssertionError("unexpected worker")
        ):
            self.assertEqual(
                post(self.c, "plan", raw="a\n" + "స" * 170000).status_code, 422
            )

    def test_duplicate_and_completeness_requirements_are_independent(self):
        raw = "team,region\nNorth,Pune\nNorth,Pune\nSouth,"
        for goal in [
            "Keep duplicates but remove incomplete rows",
            "Don’t deduplicate. Reject blank cells.",
        ]:
            with self.subTest(goal=goal):
                r = good(self.c, "plan", raw=raw, goal=goal)
                self.assertEqual(r["policy"], {"strategy": "strict", "dedup": "none"})
                self.assertEqual(r["review"]["held"], [[4, "Missing field"]])

    def test_single_cell_edit_preserves_multiline_data_and_consumes_plan(self):
        raw = '\ufeff"name";email;memo\r\n"New\nYork";broken;"a;b"\r\nParis;p@test.co;untouched'
        options = dict(raw=raw, delimiter=";", goal=self.goal)
        before = good(self.c, "plan", **options)
        keys = dict(raw=raw, delimiter=";", ref=before["ref"])
        edited = good(
            self.c, "amend", **keys, record=2, column=1, value="fixed@example.org"
        )
        self.assertEqual(
            edited["raw"],
            '\ufeff"name";email;memo\r\n"New\nYork";"fixed@example.org";"a;b"\r\nParis;p@test.co;untouched',
        )
        self.assertEqual(post(self.c, "approve", **keys).status_code, 409)
        options["raw"] = edited["raw"]
        updated = good(self.c, "plan", **options)
        self.assertEqual((updated["kept"], updated["held"]), (2, 0))
        self.assertIn(
            "fixed@example.org",
            good(self.c, "approve", ref=updated["ref"], **options)["clean"],
        )

    def test_edit_is_owner_bound_and_failed_validation_preserves_review(self):
        d = self.plan()
        args = dict(raw=self.sample, ref=d["ref"], record=2, column=0, value="Pat")
        self.assertEqual(post(client(), "amend", **args).status_code, 409)
        self.assertEqual(
            post(self.c, "amend", **dict(args, column=49)).status_code, 422
        )
        self.assertEqual(
            post(self.c, "amend", **dict(args, value="\0")).status_code, 422
        )
        self.assertEqual(
            post(self.c, "approve", raw=self.sample, ref=d["ref"]).status_code, 200
        )

    def test_edit_and_approval_have_one_winner(self):
        d = self.plan()
        args = dict(raw=self.sample, ref=d["ref"])
        with ThreadPoolExecutor(2) as pool:
            edit = pool.submit(
                post, self.c, "amend", **args, record=2, column=0, value="Pat"
            )
            approve = pool.submit(post, self.c, "approve", **args)
            self.assertEqual(
                sorted([edit.result().status_code, approve.result().status_code]),
                [200, 409],
            )

    def test_explicit_duplicates_override_model(self):
        from planner import suggest

        with patch.dict(os.environ, OLLAMA_URL="http://127.0.0.1:11434"), patch(
            "planner.httpx.Client.post"
        ) as mock:
            mock.return_value.json.return_value = {
                "message": {"content": '{"strategy":"strict","dedup":"full"}'}
            }
            for goal, strategy, dedup in [
                ("Only trim spaces. Keep duplicate rows.", "minimal", "none"),
                ("Retain blank values, don't merge records.", "preserve", "none"),
                (
                    "Never discard duplicate records. Keep missing fields.",
                    "preserve",
                    "none",
                ),
                ("Require every field. Deduplicate by email.", "strict", "email"),
            ]:
                with self.subTest(goal=goal):
                    trace = {}
                    actual = suggest(
                        goal,
                        {"sample": [["someone"]], "header": ["name"]},
                        "ollama",
                        trace=trace,
                    )
                    self.assertEqual((actual.strategy, actual.dedup), (strategy, dedup))
                    self.assertEqual(
                        trace["model_policy"], {"strategy": "strict", "dedup": "full"}
                    )
                    self.assertNotIn("someone", json.dumps(mock.call_args.kwargs))

    def test_ollama_preserves_decision_without_explicit_rules(self):
        from planner import suggest

        with patch.dict(os.environ, OLLAMA_URL="http://127.0.0.1:11434"), patch(
            "planner.httpx.Client.post"
        ) as mock:
            mock.return_value.json.return_value = {
                "message": {"content": '{"strategy":"preserve","dedup":"none"}'}
            }
            actual = suggest("Prepare the survey export for import", {}, "ollama")
            self.assertEqual((actual.strategy, actual.dedup), ("preserve", "none"))


class AdvancedWorkspace(unittest.TestCase):
    def setUp(self):
        base.buckets.clear()
        self.admin = client()
        self.username = "member_" + secrets.token_hex(4)
        self.password = secrets.token_urlsafe(18)
        created = self.admin.post(
            "/advanced/members",
            json={"username": self.username, "password": self.password},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.member = TestClient(app)
        login = self.member.post(
            "/auth", json={"name": self.username, "password": self.password}
        )
        self.assertEqual(login.status_code, 200, login.text)
        self.csv = (
            'E-Mail ID,Mobile Number,DOB,Age,Salary,Marks,Name,City,Note\n'
            'rahul@example.com,+91 98765-43210,12/01/2026,21,"₹50,000",80,Rahul Sharma,Hyd,=1+1\n'
            'rahul2@example.com,9876543210,Jan 12 2026,22,60000,85,Rahul Shrama,Hyderabad,plain\n'
            'amy@example.com,8765432109,2026-01-12,18,40000,95,Amy Shah,Bombay,plain\n'
            'old@example.com,12345,31/02/2026,250,-5000,140,Old Person,blr,plain\n'
            'teen@example.com,7654321098,2026-02-10,17,30000,75,Teen,Delhi,plain\n'
            'badphone@example.com,12345,2026-02-12,24,35000,77,No Phone,Chennai,plain\n'
        ).encode("utf-8")
        import base64
        self.upload = {
            "filename": "customers.csv",
            "content_b64": base64.b64encode(self.csv).decode("ascii"),
            "goal": "remove rows where age is below 18",
            "date_order": "DMY",
            "missing": {},
            "use_fuzzy": True,
        }

    def test_member_preview_admin_approval_and_all_exports(self):
        import base64
        profile = self.member.post(
            "/advanced/profile",
            json={"filename": self.upload["filename"], "content_b64": self.upload["content_b64"]},
        )
        self.assertEqual(profile.status_code, 200, profile.text)
        profile_data = profile.json()
        self.assertEqual(profile_data["schema_mapping"]["E-Mail ID"], "email")
        self.assertEqual(profile_data["schema_mapping"]["Mobile Number"], "phone")
        self.assertEqual(profile_data["schema"]["age"]["type"], "numeric")

        planned = self.member.post("/advanced/plan", json=self.upload)
        self.assertEqual(planned.status_code, 200, planned.text)
        plan = planned.json()
        self.assertEqual(plan["role"], "member")
        self.assertEqual(plan["status"], "pending_admin_review")
        self.assertEqual(plan["typed_rule"]["column"], "age")
        self.assertEqual(plan["typed_rule"]["operator"], "lt")
        self.assertEqual(plan["quality"]["records_before"], 6)
        self.assertEqual(plan["quality"]["records_after"], 3)
        self.assertTrue(
            any(item["record"] == 7 and "Invalid phone" in " ".join(item["issues"])
                for item in plan["preview"]["flagged"])
        )
        self.assertEqual(plan["duplicates_removed"], 1)
        self.assertTrue(any(x["column"] == "age" and x["value"] == "250.0" for x in plan["outliers"]))

        denied = self.member.post("/advanced/approve", json={"ref": plan["ref"]})
        self.assertEqual(denied.status_code, 403)
        denied_queue = self.member.get("/advanced/pending")
        self.assertEqual(denied_queue.status_code, 403)

        legacy_raw = "name,email\nAlice,alice@example.org\nAlice,alice@example.org"
        legacy_plan = self.member.post(
            "/api", json={"action": "plan", "raw": legacy_raw, "goal": "Remove exact duplicates"}
        )
        self.assertEqual(legacy_plan.status_code, 200, legacy_plan.text)
        legacy_approval = self.member.post(
            "/api", json={"action": "approve", "raw": legacy_raw, "ref": legacy_plan.json()["ref"]}
        )
        self.assertEqual(legacy_approval.status_code, 403)

        queue = self.admin.get("/advanced/pending")
        self.assertEqual(queue.status_code, 200, queue.text)
        item = next(x for x in queue.json()["pending"] if x["ref"] == plan["ref"])
        self.assertEqual(item["schema_mapping"]["E-Mail ID"], "email")
        approved = self.admin.post("/advanced/approve", json={"ref": plan["ref"]})
        self.assertEqual(approved.status_code, 200, approved.text)
        version_id = approved.json()["version"]["id"]

        versions = self.member.get("/advanced/versions")
        self.assertEqual(versions.status_code, 200, versions.text)
        self.assertIn(version_id, [v["id"] for v in versions.json()["versions"]])

        csv_export = self.member.get(f"/advanced/export/{version_id}/csv").json()
        csv_bytes = base64.b64decode(csv_export["data_b64"])
        self.assertIn(b"'=1+1", csv_bytes)
        self.assertNotIn(b"rahul@example.com", csv_bytes)
        self.assertIn(b"ra***@e***", csv_bytes)

        xlsx_export = self.member.get(f"/advanced/export/{version_id}/xlsx").json()
        xlsx_bytes = base64.b64decode(xlsx_export["data_b64"])
        self.assertTrue(xlsx_bytes.startswith(b"PK"))
        import io
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        sheet = workbook["Accepted"]
        note_column = [cell.value for cell in sheet[1]].index("note") + 1
        self.assertEqual(sheet.cell(2, note_column).data_type, "s")
        self.assertEqual(sheet.cell(2, note_column).value, "=1+1")
        workbook.close()

        json_export = self.member.get(f"/advanced/export/{version_id}/json").json()
        self.assertIn("data_b64", json_export)
        json_bytes = base64.b64decode(json_export["data_b64"])
        self.assertNotIn(b"rahul@example.com", json_bytes)
        json_document = json.loads(json_bytes)
        self.assertIsInstance(json_document["accepted"][0]["age"], int)

        sql_export = self.member.get(f"/advanced/export/{version_id}/sql").json()
        sql_bytes = base64.b64decode(sql_export["data_b64"])
        self.assertIn(b"INSERT INTO", sql_bytes)
        self.assertIn(b"', 21, 50000, 80,", sql_bytes)
        self.assertNotIn(b"rahul@example.com", sql_bytes)

        pdf_export = self.member.get(f"/advanced/export/{version_id}/pdf").json()
        pdf_bytes = base64.b64decode(pdf_export["data_b64"])
        self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
        self.assertIn(b"Completeness before", pdf_bytes)
        self.assertIn(b"Accepted records", pdf_bytes)

    def test_weekly_policy_processes_member_upload(self):
        schedule = self.admin.post(
            "/advanced/schedules",
            json={"name": "Weekly test import", "goal": "", "date_order": "DMY", "missing": {}, "use_fuzzy": False},
        )
        self.assertEqual(schedule.status_code, 200, schedule.text)
        schedule_id = schedule.json()["id"]

        visible = self.member.get("/advanced/schedules")
        self.assertEqual(visible.status_code, 200, visible.text)
        self.assertIn(schedule_id, [x["id"] for x in visible.json()["schedules"]])

        import base64
        queued = self.member.post(
            "/advanced/inbox",
            json={
                "schedule_id": schedule_id,
                "filename": "weekly.json",
                "content_b64": base64.b64encode(b'[{"Name":"Mia","City":"Hyd"}]').decode("ascii"),
            },
        )
        self.assertEqual(queued.status_code, 200, queued.text)
        self.assertEqual(self.member.get("/advanced/inbox").json()["files"][0]["processed"], False)

        with base.db(True) as conn:
            conn.execute("update advanced_schedules set next_run=0 where id=?", (schedule_id,))
        from advanced_api import run_due_schedules
        run_due_schedules()

        statuses = self.member.get("/advanced/inbox")
        self.assertEqual(statuses.status_code, 200, statuses.text)
        self.assertTrue(statuses.json()["files"][0]["processed"])
        self.assertIsNone(statuses.json()["files"][0]["error"])
        member_versions = self.member.get("/advanced/versions").json()["versions"]
        self.assertTrue(any(v["filename"] == "weekly.json" for v in member_versions))



    def test_weekly_policy_reports_changed_schema_instead_of_silent_skip(self):
        import base64
        schedule = self.admin.post(
            "/advanced/schedules",
            json={
                "name": "Weekly age fill",
                "goal": "",
                "date_order": "DMY",
                "missing": {"age": "mean"},
                "use_fuzzy": False,
            },
        )
        self.assertEqual(schedule.status_code, 200, schedule.text)
        schedule_id = schedule.json()["id"]
        queued = self.member.post(
            "/advanced/inbox",
            json={
                "schedule_id": schedule_id,
                "filename": "changed-schema.json",
                "content_b64": base64.b64encode(b'[{"Name":"Mia","City":"Hyd"}]').decode("ascii"),
            },
        )
        self.assertEqual(queued.status_code, 200, queued.text)
        with base.db(True) as conn:
            conn.execute("update advanced_schedules set next_run=0 where id=?", (schedule_id,))
        from advanced_api import run_due_schedules
        run_due_schedules()
        status = self.member.get("/advanced/inbox").json()["files"][0]
        self.assertTrue(status["processed"])
        self.assertIn("Missing-value strategy refers to an unknown column: age", status["error"])


    def test_weekly_inbox_enforces_per_member_queue_limit(self):
        import base64
        schedule = self.admin.post(
            "/advanced/schedules",
            json={"name": "Queue cap", "goal": "", "date_order": "DMY", "missing": {}, "use_fuzzy": False},
        )
        self.assertEqual(schedule.status_code, 200, schedule.text)
        sid = schedule.json()["id"]
        member_id = self.member.get("/session").json()["account"]["id"]
        with base.db(True) as conn:
            for index in range(20):
                conn.execute(
                    "insert into advanced_inbox(id,schedule_id,uploaded_by,filename,content,created,processed) values(?,?,?,?,?,?,0)",
                    (secrets.token_hex(16), sid, member_id, f"pending-{index}.csv", b"x", int(time.time())),
                )
        response = self.member.post(
            "/advanced/inbox",
            json={"schedule_id": sid, "filename": "extra.csv",
                  "content_b64": base64.b64encode(b"name\nA").decode("ascii")},
        )
        self.assertEqual(response.status_code, 429)
        with base.db(True) as conn:
            conn.execute("update advanced_inbox set processed=1,content=x'' where schedule_id=?", (sid,))

    def test_weekly_inbox_enforces_workspace_queue_limit(self):
        import base64
        schedule = self.admin.post(
            "/advanced/schedules",
            json={"name": "Workspace queue cap", "goal": "", "date_order": "DMY", "missing": {}, "use_fuzzy": False},
        )
        self.assertEqual(schedule.status_code, 200, schedule.text)
        sid = schedule.json()["id"]
        admin_id = self.admin.get("/session").json()["account"]["id"]
        with base.db(True) as conn:
            for index in range(100):
                conn.execute(
                    "insert into advanced_inbox(id,schedule_id,uploaded_by,filename,content,created,processed) values(?,?,?,?,?,?,0)",
                    (secrets.token_hex(16), sid, admin_id, f"workspace-{index}.csv", b"x", int(time.time())),
                )
        response = self.member.post(
            "/advanced/inbox",
            json={"schedule_id": sid, "filename": "extra.csv",
                  "content_b64": base64.b64encode(b"name\nA").decode("ascii")},
        )
        self.assertEqual(response.status_code, 429)
        with base.db(True) as conn:
            conn.execute("update advanced_inbox set processed=1,content=x'' where schedule_id=?", (sid,))


    def test_xlsx_profile_and_clean_run_in_restricted_worker(self):
        import base64
        import io
        from datetime import date
        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        sheet.title = "Customers"
        sheet.append(["E-Mail ID", "Mobile Number", "DOB", "Age"])
        sheet.append(["xlsx-person@example.com", "+91 98765-43210", date(2026, 1, 12), 20])
        other = book.create_sheet("Ignored")
        other.append(["Secret", "Value"])
        other.append(["must not be imported", 1])
        stream = io.BytesIO()
        book.save(stream)
        encoded = base64.b64encode(stream.getvalue()).decode("ascii")

        profile = self.member.post(
            "/advanced/profile",
            json={"filename": "contacts.xlsx", "content_b64": encoded},
        )
        self.assertEqual(profile.status_code, 200, profile.text)
        details = profile.json()
        self.assertEqual(details["format"], "xlsx")
        self.assertEqual(details["rows"], 1)
        self.assertEqual(details["schema_mapping"]["E-Mail ID"], "email")
        self.assertEqual(details["schema_mapping"]["DOB"], "date")
        self.assertEqual(details["schema"]["date"]["type"], "date")

        planned = self.member.post(
            "/advanced/plan",
            json={
                "filename": "contacts.xlsx",
                "content_b64": encoded,
                "goal": "",
                "date_order": "DMY",
                "missing": {},
                "use_fuzzy": False,
            },
        )
        self.assertEqual(planned.status_code, 200, planned.text)
        self.assertEqual(planned.json()["quality"]["records_before"], 1)
        self.assertEqual(planned.json()["role"], "member")
        self.assertNotIn("must not be imported", json.dumps(planned.json()))

        approved = self.admin.post(
            "/advanced/approve", json={"ref": planned.json()["ref"]}
        )
        self.assertEqual(approved.status_code, 200, approved.text)
        version_id = approved.json()["version"]["id"]
        exported = self.member.get(f"/advanced/export/{version_id}/json")
        self.assertEqual(exported.status_code, 200, exported.text)
        document = json.loads(base64.b64decode(exported.json()["data_b64"]))
        self.assertEqual(document["accepted"][0]["date"], "2026-01-12")
        self.assertIn("***@", document["accepted"][0]["email"])
