import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from typing import Literal

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from planner import Policy, compile_policy, suggest
from platform_api import Data, app, check, db, digest, root, user
from pydantic import Field

with db() as c:
    c.executescript("""
create table if not exists plans(
 id text primary key, owner integer not null references accounts on delete cascade,
 expires integer, hash text, program text, fp text, policy text,
 goal text not null default '', format text not null default 'csv',
 delimiter text not null default ',', quality_options text not null default '{}',
 reviewed_by integer references accounts(id), reviewed_at integer
);
create table if not exists runs(id text primary key,owner integer not null references accounts on delete cascade,created integer,report text);
create table if not exists versions(
 id text primary key, owner integer not null references accounts on delete cascade,
 created integer not null, filename text not null, content text not null, summary text not null
);
create index if not exists run_history on runs(owner,created);
create index if not exists version_history on versions(owner,created);
create table if not exists schedules(
 id text primary key, owner integer not null references accounts on delete cascade,
 created integer not null, name text not null, goal text not null,
 policy text not null, quality_options text not null,
 next_run integer not null, enabled integer not null default 1, last_run integer
);
create table if not exists scheduled_files(
 id text primary key, schedule_id text not null references schedules on delete cascade,
 uploaded_by integer not null references accounts on delete cascade,
 filename text not null, format text not null, delimiter text not null,
 raw text not null, created integer not null,
 state text not null default 'queued', report text not null default '{}'
);
create index if not exists schedules_due on schedules(enabled,next_run);
create index if not exists scheduled_queue on scheduled_files(schedule_id,state,created);
""")
with db(True) as c:
    columns = {row["name"] for row in c.execute("pragma table_info(plans)")}
    for name, definition in (
        ("goal", "text not null default ''"),
        ("format", "text not null default 'csv'"),
        ("delimiter", "text not null default ','"),
        ("quality_options", "text not null default '{}'"),
        ("reviewed_by", "integer references accounts(id)"),
        ("reviewed_at", "integer"),
    ):
        if name not in columns:
            c.execute(f"alter table plans add column {name} {definition}")
app.state.seed = lambda c, uid: None
workers = threading.BoundedSemaphore(3)


class Input(Data):
    action: Literal["list", "plan", "review", "approve", "amend", "pending", "versions", "rollback", "schedules", "schedule", "delete_schedule", "scheduled_upload", "schedule_files"]
    raw: str = Field("", max_length=1000000)
    goal: str = Field("", max_length=300)
    delimiter: Literal[",", ";", "\t"] = ","
    format: Literal["csv", "json", "xlsx"] = "csv"
    quality_options: dict = Field(default_factory=dict)
    engine: Literal["minilm", "ollama"] = "minilm"
    policy: Policy | None = None
    ref: str = Field("", max_length=48)
    record: int = Field(0, ge=0, le=10001)
    column: int = Field(0, ge=0, le=49)
    value: str = Field("", max_length=8192)
    schedule_id: str = Field("", max_length=48)
    schedule_name: str = Field("", max_length=80)
    filename: str = Field("upload.csv", max_length=128)
    store_ack: bool = False


def sandbox(x, program=None, *, preview=False):
    check(workers.acquire(False), "All workers are busy.", 503)
    try:
        payload = dict(
            raw=x.raw, delimiter=x.delimiter, format=x.format, preview=preview
        )
        if program:
            options = dict(x.quality_options)
            options.setdefault("parse_goal", x.goal)
            payload["quality_options"] = options
        if x.action == "amend":
            payload["edit"] = [x.record, x.column, x.value]
        if program:
            payload["program"] = program
        with tempfile.TemporaryDirectory() as wd:
            p = subprocess.run(
                [sys.executable, "-B", "-E", "-s", str(root / "worker.py")],
                input=json.dumps(payload, ensure_ascii=False).encode(),
                capture_output=True,
                timeout=5,
                cwd=wd,
                env={},
            )
        if p.returncode != 0:
            import logging
            detail = p.stderr.decode("utf-8", errors="replace")[-2400:]
            logging.getLogger("uvicorn.error").error(
                "Sieve worker exited with status %s; stderr tail: %s",
                p.returncode,
                detail,
            )
        check(
            p.returncode == 0,
            "Worker unavailable or resource limit reached. Check seccomp support.",
            503,
        )
        data = json.loads(p.stdout)
        check("error" not in data, data.get("error", "Invalid input"))
        return data
    except subprocess.TimeoutExpired:
        raise HTTPException(408, "Worker timed out.")
    finally:
        workers.release()


def history(c, uid):
    return [
        json.loads(r[0])
        for r in c.execute(
            "select report from runs where owner=? order by rowid desc limit 30", (uid,)
        )
    ]


def consume_plan(c, uid, ref):
    check(
        c.execute(
            "delete from plans where id=? and owner=? and expires>=?",
            (ref, uid, time.time()),
        ).rowcount,
        "Already used or expired.",
        409,
    )


@app.post("/api")
def api(x: Input, a=Depends(user)):
    uid = a["id"]
    role = a.get("role", "member")

    if x.action == "list":
        with db() as c:
            return dict(
                runs=history(c, uid),
                ollama=bool(os.getenv("OLLAMA_URL")) and not a["guest"],
                role=role,
            )

    if x.action == "pending":
        check(role == "admin", "Only administrators can review pending plans.", 403)
        with db() as c:
            rows = c.execute(
                """select plans.id,plans.owner,accounts.name as owner_name,
                          plans.expires,plans.policy,plans.goal,plans.format,
                          plans.delimiter,plans.quality_options,
                          plans.reviewed_by,plans.reviewed_at,
                          reviewer.name as reviewer_name
                   from plans join accounts on accounts.id=plans.owner
                   left join accounts as reviewer on reviewer.id=plans.reviewed_by
                   where plans.expires>=? and accounts.expires is null
                     and plans.owner<>?
                   order by plans.rowid asc limit 100""",
                (time.time(), uid),
            ).fetchall()
        return dict(pending=[
            dict(
                ref=r["id"], owner=r["owner_name"], expires=r["expires"],
                policy=json.loads(r["policy"]), goal=r["goal"], format=r["format"],
                delimiter=r["delimiter"],
                quality_options=json.loads(r["quality_options"]),
                reviewed_by=r["reviewer_name"],
                reviewed_at=r["reviewed_at"],
            ) for r in rows
        ])

    if x.action == "versions":
        with db() as c:
            rows = c.execute(
                "select id,created,filename,summary from versions where owner=? order by created desc limit 50",
                (uid,),
            ).fetchall()
        return dict(versions=[
            dict(id=r["id"], created=r["created"], filename=r["filename"],
                 summary=json.loads(r["summary"])) for r in rows
        ])

    if x.action == "rollback":
        with db(True) as c:
            row = c.execute(
                "select * from versions where id=? and owner=?", (x.ref, uid)
            ).fetchone()
            check(row, "Version not found in this workspace.", 404)
            summary = json.loads(row["summary"])
            new_id = secrets.token_hex(12)
            summary["rollback_from"] = x.ref
            summary["rollback_at"] = int(time.time())
            c.execute(
                "insert into versions values(?,?,?,?,?,?)",
                (new_id, uid, int(time.time()), "rollback-" + row["filename"],
                 row["content"], json.dumps(summary)),
            )
        return dict(
            id=new_id, filename=row["filename"], clean=row["content"],
            summary=summary,
        )


    if x.action == "schedules":
        with db() as c:
            rows = c.execute(
                """select schedules.id,schedules.name,schedules.goal,schedules.policy,
                          schedules.next_run,schedules.enabled,schedules.last_run,
                          accounts.name as owner,
                          (select count(*) from scheduled_files
                           where schedule_id=schedules.id and state='queued') as queued
                   from schedules join accounts on accounts.id=schedules.owner
                   where schedules.enabled=1 order by schedules.created desc limit 100"""
            ).fetchall()
        return dict(schedules=[
            dict(id=r["id"], name=r["name"], goal=r["goal"],
                 policy=json.loads(r["policy"]), next_run=r["next_run"],
                 last_run=r["last_run"], owner=r["owner"], queued=r["queued"])
            for r in rows
        ])

    if x.action == "schedule_files":
        with db() as c:
            rows = c.execute(
                "select id,schedule_id,filename,created,state,report from scheduled_files where uploaded_by=? order by created desc limit 50",
                (uid,),
            ).fetchall()
        return dict(files=[
            dict(id=r["id"], schedule_id=r["schedule_id"], filename=r["filename"],
                 created=r["created"], state=r["state"], report=json.loads(r["report"]))
            for r in rows
        ])

    if x.action == "schedule":
        check(role == "admin", "Only administrators can create weekly cleaning policies.", 403)
        check(x.schedule_name.strip(), "Give the weekly policy a name.")
        check(x.goal.strip(), "Add a cleaning instruction before creating a schedule.")
        policy = x.policy or suggest(x.goal, None, "minilm")
        schedule_id = secrets.token_hex(12)
        now = int(time.time())
        with db(True) as c:
            c.execute(
                "insert into schedules values(?,?,?,?,?,?,?,?,?,?)",
                (schedule_id, uid, now, x.schedule_name.strip(), x.goal,
                 policy.model_dump_json(),
                 json.dumps(x.quality_options, sort_keys=True),
                 now + 7 * 24 * 60 * 60, 1, None),
            )
        return dict(id=schedule_id, next_run=now + 7 * 24 * 60 * 60)

    if x.action == "delete_schedule":
        check(role == "admin", "Only administrators can remove weekly policies.", 403)
        with db(True) as c:
            deleted = c.execute("delete from schedules where id=?", (x.schedule_id,)).rowcount
        check(deleted, "Weekly policy not found.", 404)
        return dict(deleted=True)

    if x.action == "scheduled_upload":
        check(x.store_ack, "Confirm temporary server storage before queueing this file.")
        max_input = 667000 if x.format == "xlsx" else 500000
        check(
            x.raw and len(x.raw.encode()) <= max_input and "\0" not in x.raw,
            "Choose a nonempty file within the 500 KB upload limit.",
        )
        with db() as c:
            schedule = c.execute(
                "select id from schedules where id=? and enabled=1", (x.schedule_id,)
            ).fetchone()
        check(schedule, "Weekly policy is missing or disabled.", 404)
        # Validate the entire file through the normal bounded parser before storing it.
        sandbox(x)
        file_id = secrets.token_hex(12)
        with db(True) as c:
            queued = c.execute(
                """select count(*) as n,coalesce(sum(length(cast(raw as blob))),0) as bytes
                   from scheduled_files where uploaded_by=? and state='queued'""",
                (uid,),
            ).fetchone()
            check(
                queued["n"] < 10 and queued["bytes"] + len(x.raw.encode()) <= 5000000,
                "Limit your workspace to 10 queued files and 5 MB of queued uploads.",
                413,
            )
            c.execute(
                "insert into scheduled_files values(?,?,?,?,?,?,?,?,'queued','{}')",
                (file_id, x.schedule_id, uid, x.filename[:128], x.format,
                 x.delimiter, x.raw, int(time.time())),
            )
        return dict(id=file_id, state="queued",
                    message="File queued for the next weekly run. The original upload is stored until processing.")

    check(
        x.raw
        and len(x.raw.encode()) <= (667000 if x.format == "xlsx" else 500000)
        and "\0" not in x.raw,
        "Choose a nonempty file within the 500 KB upload limit.",
    )
    start = time.monotonic()

    if x.action == "plan":
        check(x.engine == "minilm" or not a["guest"], "Demo uses the local model.", 403)
        options_digest = json.dumps(x.quality_options, sort_keys=True, separators=(",", ":"))
        h = digest(x.format + "\0" + x.delimiter + "\0" + options_digest + "\0" + x.raw)
        stats = sandbox(x) if x.engine == "ollama" and not x.policy else None
        trace = {}
        policy = x.policy or suggest(x.goal, stats, x.engine, trace=trace)
        program = compile_policy(policy)
        preview = sandbox(x, program, preview=True)
        profile = preview["profile"]
        review = preview["review"]
        changes = dict(review["changes"])
        held = dict(review["held"])
        accepted = []
        for index, row in enumerate(profile["sample"], 2):
            if index not in held:
                accepted.append([
                    index, "Updated" if index in changes else "Clean",
                    *changes.get(index, row),
                ])
                if len(accepted) == 8:
                    break
        rejected = [
            [i, reason, *profile["sample"][i - 2]]
            for i, reason in review["held"][:8]
        ]
        rid = secrets.token_hex(16)
        with db(True) as c:
            c.execute("delete from plans where expires<?", (time.time(),))
            c.execute(
                "delete from plans where owner=? and rowid not in (select rowid from plans where owner=? order by rowid desc limit 9)",
                (uid, uid),
            )
            c.execute(
                """insert into plans
                   (id,owner,expires,hash,program,fp,policy,goal,format,delimiter,quality_options,reviewed_by,reviewed_at)
                   values(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    rid, uid, int(time.time()) + 600, h, json.dumps(program),
                    preview["fingerprint"], policy.model_dump_json(), x.goal,
                    x.format, x.delimiter, options_digest,
                    uid if role == "admin" else None,
                    int(time.time()) if role == "admin" else None,
                ),
            )
        return JSONResponse(dict(
            ref=rid, review=review, profile=profile, policy=policy.model_dump(),
            trace=preview["trace"], model_policy=trace.get("model_policy"),
            kept=preview["kept"], held=preview["held"], changed=preview["changed"],
            sample=accepted, issues=rejected, quality=preview.get("quality", {}),
            ms=round((time.monotonic() - start) * 1000),
        ))

    # The administrator can review a member's plan, but only with the exact
    # original file. Its content is deliberately not stored in the database.
    with db() as c:
        plan = c.execute(
            """select * from plans
               where id=? and (
                 owner=? or (
                   ?='admin' and exists (
                     select 1 from accounts where accounts.id=plans.owner
                       and accounts.expires is null
                   )
                 )
               )""",
            (x.ref, uid, role),
        ).fetchone()
    check(
        plan and plan["expires"] >= time.time(),
        "Plan expired, already used or not available to this account.",
        409,
    )
    if x.action == "amend":
        check(plan["owner"] == uid, "Only the uploader can amend this review.", 403)
    if x.action == "approve":
        check(role == "admin", "A workspace administrator must approve exports.", 403)
        check(
            plan["reviewed_by"] == uid,
            "Inspect the pending dataset preview before approving this export.",
            403,
        )

    # Administrator review reruns the exact stored policy against the original
    # upload. Only the reviewer who produced this preview can approve it.
    if x.action == "review":
        check(role == "admin", "Only administrators can review member uploads.", 403)
        check(plan["owner"] != uid, "Use the workspace preview for your own upload.", 403)
        check(
            plan["reviewed_by"] in (None, uid),
            "Another administrator has already taken this review.",
            409,
        )
        x.goal = plan["goal"]
        x.format = plan["format"]
        x.delimiter = plan["delimiter"]
        x.quality_options = json.loads(plan["quality_options"])
        options_digest = json.dumps(x.quality_options, sort_keys=True, separators=(",", ":"))
        h = digest(x.format + "\0" + x.delimiter + "\0" + options_digest + "\0" + x.raw)
        check(
            plan["hash"] == h,
            "The source file differs from the member's reviewed upload.",
            409,
        )
        preview = sandbox(x, json.loads(plan["program"]), preview=True)
        check(
            preview["fingerprint"] == plan["fp"],
            "The review replay differs from the member's preview.",
            409,
        )
        with db(True) as c:
            claimed = c.execute(
                "update plans set reviewed_by=?,reviewed_at=? where id=? and (reviewed_by is null or reviewed_by=?)",
                (uid, int(time.time()), x.ref, uid),
            ).rowcount
            check(
                claimed == 1,
                "Another administrator has already taken this review.",
                409,
            )
        profile = preview["profile"]
        review = preview["review"]
        changes = dict(review["changes"])
        held = dict(review["held"])
        accepted = []
        for index, row in enumerate(profile["sample"], 2):
            if index not in held:
                accepted.append([
                    index, "Updated" if index in changes else "Clean",
                    *changes.get(index, row),
                ])
                if len(accepted) == 8:
                    break
        rejected = [
            [i, reason, *profile["sample"][i - 2]]
            for i, reason in review["held"][:8]
        ]
        return JSONResponse(dict(
            ref=x.ref, review=review, profile=profile,
            policy=json.loads(plan["policy"]),
            trace=preview["trace"], kept=preview["kept"],
            held=preview["held"], changed=preview["changed"],
            sample=accepted, issues=rejected, quality=preview.get("quality", {}),
            ms=round((time.monotonic() - start) * 1000),
        ))


    # Replay settings come from the saved plan, never from a mutable browser form.
    x.goal = plan["goal"]
    x.format = plan["format"]
    x.delimiter = plan["delimiter"]
    x.quality_options = json.loads(plan["quality_options"])
    options_digest = json.dumps(x.quality_options, sort_keys=True, separators=(",", ":"))
    h = digest(x.format + "\0" + x.delimiter + "\0" + options_digest + "\0" + x.raw)
    check(
        plan["hash"] == h,
        "The source file differs from the reviewed upload. Select the exact original file.",
        409,
    )

    if x.action == "amend":
        corrected = sandbox(x)
        with db(True) as c:
            consume_plan(c, plan["owner"], x.ref)
        corrected["format"] = "csv"
        return JSONResponse(corrected)

    report = sandbox(x, json.loads(plan["program"]))
    check(
        report["fingerprint"] == plan["fp"],
        "Replayed result differs from preview. Review again.",
        409,
    )
    now = int(time.time())
    audit = dict(
        id=x.ref, at=now, fp=report["fingerprint"],
        policy=json.loads(plan["policy"]), approved_by=a["name"],
        uploaded_by=plan["owner"], ms=round((time.monotonic() - start) * 1000),
        **{k: report[k] for k in ["kept", "held", "changed", "trace"]},
        quality=report.get("quality", {}),
    )
    version_id = secrets.token_hex(12)
    summary = dict(audit)
    with db(True) as c:
        consume_plan(c, plan["owner"], x.ref)
        c.execute(
            "insert into runs values(?,?,?,?)",
            (x.ref, plan["owner"], now, json.dumps(audit)),
        )
        c.execute(
            "insert into versions values(?,?,?,?,?,?)",
            (version_id, plan["owner"], now, "accepted.csv",
             report["clean"], json.dumps(summary)),
        )
        c.execute(
            "delete from runs where owner=? and rowid not in (select rowid from runs where owner=? order by rowid desc limit 100)",
            (plan["owner"], plan["owner"]),
        )
        c.execute(
            "delete from versions where owner=? and rowid not in (select rowid from versions where owner=? order by rowid desc limit 50)",
            (plan["owner"], plan["owner"]),
        )
        runs = history(c, plan["owner"])
    return JSONResponse(dict(**report, audit=audit, version_id=version_id, runs=runs))


def process_due_schedules():
    now = int(time.time())
    with db() as c:
        due = c.execute(
            "select * from schedules where enabled=1 and next_run<=? order by next_run limit 20",
            (now,),
        ).fetchall()
    for schedule in due:
        with db() as c:
            files = c.execute(
                "select * from scheduled_files where schedule_id=? and state='queued' order by created",
                (schedule["id"],),
            ).fetchall()
        for item in files:
            try:
                job = Input(
                    action="plan",
                    raw=item["raw"],
                    goal=schedule["goal"],
                    format=item["format"],
                    delimiter=item["delimiter"],
                    quality_options=json.loads(schedule["quality_options"]),
                    policy=Policy.model_validate_json(schedule["policy"]),
                )
                program = compile_policy(job.policy)
                preview = sandbox(job, program, preview=True)
                report = sandbox(job, program)
                check(
                    preview["fingerprint"] == report["fingerprint"],
                    "Scheduled replay differed from its preview.",
                    409,
                )
                finished = int(time.time())
                audit_id = secrets.token_hex(16)
                version_id = secrets.token_hex(12)
                audit = dict(
                    id=audit_id, at=finished, scheduled=True,
                    schedule=schedule["name"], filename=item["filename"],
                    policy=job.policy.model_dump(), **{
                        k: report[k] for k in ("kept", "held", "changed", "trace")
                    }, quality=report.get("quality", {}),
                )
                with db(True) as c:
                    c.execute(
                        "insert into runs values(?,?,?,?)",
                        (audit_id, item["uploaded_by"], finished, json.dumps(audit)),
                    )
                    c.execute(
                        "insert into versions values(?,?,?,?,?,?)",
                        (version_id, item["uploaded_by"], finished,
                         item["filename"] + " · scheduled", report["clean"],
                         json.dumps(audit)),
                    )
                    c.execute(
                        "update scheduled_files set raw='',state='completed',report=? where id=?",
                        (json.dumps({
                            "kept": report["kept"], "held": report["held"],
                            "changed": report["changed"], "version_id": version_id,
                            "audit_id": audit_id,
                        }), item["id"]),
                    )
                    c.execute(
                        "delete from runs where owner=? and rowid not in (select rowid from runs where owner=? order by rowid desc limit 100)",
                        (item["uploaded_by"], item["uploaded_by"]),
                    )
                    c.execute(
                        "delete from versions where owner=? and rowid not in (select rowid from versions where owner=? order by rowid desc limit 50)",
                        (item["uploaded_by"], item["uploaded_by"]),
                    )
            except Exception as exc:
                with db(True) as c:
                    c.execute(
                        "update scheduled_files set raw='',state='failed',report=? where id=?",
                        (json.dumps({"error": str(exc)[:240]}), item["id"]),
                    )
        with db(True) as c:
            c.execute(
                "update schedules set last_run=?,next_run=? where id=?",
                (int(time.time()), int(time.time()) + 7 * 24 * 60 * 60, schedule["id"]),
            )


def scheduler_loop():
    while True:
        try:
            process_due_schedules()
        except Exception:
            import logging
            logging.getLogger("uvicorn.error").exception("Sieve weekly scheduler failed")
        time.sleep(30)


if not getattr(app.state, "scheduler_started", False):
    app.state.scheduler_started = True
    threading.Thread(
        target=scheduler_loop, name="sieve-weekly-cleaner", daemon=True
    ).start()
