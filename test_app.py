import base64
import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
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


class ExpandedPlatform(unittest.TestCase):
    def test_member_requires_admin_approval_and_admin_can_review(self):
        member_name = "member_" + secrets.token_hex(4)
        member_password = secrets.token_hex(16)
        base.provision(member_name, member_password)
        member = TestClient(app)
        self.assertEqual(
            member.post("/auth", json={"name": member_name, "password": member_password}).status_code,
            200,
        )
        raw = "Name,City\n  ria , hyd \nSam,Pune"
        pending = good(member, "plan", raw=raw, goal="Keep all rows and only trim whitespace")
        self.assertEqual(post(member, "approve", raw=raw, ref=pending["ref"]).status_code, 403)

        admin = client(False)
        queue = good(admin, "pending")
        self.assertIn(pending["ref"], [item["ref"] for item in queue["pending"]])
        self.assertEqual(post(admin, "approve", raw=raw, ref=pending["ref"]).status_code, 403)
        reviewed = good(admin, "review", raw=raw, ref=pending["ref"])
        self.assertEqual(reviewed["ref"], pending["ref"])
        self.assertIn("review", reviewed)
        approved = good(admin, "approve", raw=raw, ref=pending["ref"])
        self.assertEqual(approved["audit"]["approved_by"], "tester")
        self.assertTrue(approved["version_id"])
        versions = good(member, "versions")
        self.assertIn(approved["version_id"], [item["id"] for item in versions["versions"]])
        restored = good(member, "rollback", ref=approved["version_id"])
        self.assertEqual(restored["clean"], approved["clean"])

    def test_pii_masks_accepted_and_held_export_artifacts(self):
        c = client(False)
        raw = (
            "name,email,phone,aadhaar,pan\n"
            "Asha,ASHA@example.com,+91 98765 43210,123456789012,ABCDE1234F\n"
            "Bad,bad@example.com,123,234567890123,XYZDE4321A"
        )
        options = dict(
            raw=raw,
            goal="Keep all rows and keep duplicates",
            policy={"strategy": "preserve", "dedup": "none"},
            quality_options={"map_schema": True, "mask_pii": True, "missing": {}},
        )
        preview = good(c, "plan", **options)
        self.assertEqual(preview["held"], 1)
        result = good(c, "approve", raw=raw, ref=preview["ref"])
        artifacts = [
            result["clean"],
            result["rejects"],
            result["exports"]["json"],
            result["exports"]["sql"],
            base64.b64decode(result["exports"]["xlsx"]).decode("utf-8", errors="ignore"),
        ]
        forbidden = [
            "ASHA@example.com", "+91 98765 43210", "123456789012",
            "ABCDE1234F", "bad@example.com", "234567890123", "XYZDE4321A",
        ]
        for artifact in artifacts:
            for value in forbidden:
                self.assertNotIn(value, artifact)
        self.assertIn("a***@example.com", result["clean"])
        self.assertIn("XXXX XXXX 9012", result["clean"])
        self.assertIn("AB******4F", result["clean"])
        self.assertIn("***", result["rejects"])

    def test_weekly_schedule_queues_and_runs_files(self):
        admin = client(False)
        member_name = "sched_" + secrets.token_hex(4)
        member_password = secrets.token_hex(16)
        base.provision(member_name, member_password)
        member = TestClient(app)
        self.assertEqual(
            member.post("/auth", json={"name": member_name, "password": member_password}).status_code,
            200,
        )
        schedule = good(
            admin,
            "schedule",
            schedule_name="Weekly demo clean",
            goal="Only trim whitespace and keep duplicates",
            policy={"strategy": "minimal", "dedup": "none"},
            quality_options={"map_schema": True, "date_order": "dmy", "missing": {}, "mask_pii": True},
        )
        raw = "Full Name,City\n ria , hyd \nSam,Pune"
        queued = good(
            member, "scheduled_upload", schedule_id=schedule["id"],
            filename="weekly.csv", raw=raw, format="csv", store_ack=True,
        )
        self.assertEqual(queued["state"], "queued")
        with base.db(True) as conn:
            conn.execute("update schedules set next_run=0 where id=?", (schedule["id"],))
        from app import process_due_schedules
        process_due_schedules()
        files = good(member, "schedule_files")["files"]
        item = next(f for f in files if f["id"] == queued["id"])
        self.assertEqual(item["state"], "completed")
        self.assertTrue(item["report"]["version_id"])
        with base.db() as conn:
            stored = conn.execute("select raw from scheduled_files where id=?", (queued["id"],)).fetchone()[0]
        self.assertEqual(stored, "")

    def test_non_owner_demo_admin_cannot_open_another_demo_plan(self):
        owner = client()
        raw = "name,city\nRia,Hyd"
        preview = good(owner, "plan", raw=raw, goal="Only trim whitespace")
        other_demo = client()
        self.assertEqual(post(other_demo, "approve", raw=raw, ref=preview["ref"]).status_code, 409)
