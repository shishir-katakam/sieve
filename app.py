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
create table if not exists plans(id text primary key,owner integer not null references accounts on delete cascade,expires integer,hash text,program text,fp text,policy text);
create table if not exists runs(id text primary key,owner integer not null references accounts on delete cascade,created integer,report text);
create index if not exists run_history on runs(owner,created);
""")
app.state.seed = lambda c, uid: None
workers = threading.BoundedSemaphore(3)


class Input(Data):
    action: Literal["list", "plan", "approve", "amend"]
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
    if x.action == "list":
        with db() as c:
            return dict(
                runs=history(c, uid),
                ollama=bool(os.getenv("OLLAMA_URL")) and not a["guest"],
            )
    check(
        x.raw and len(x.raw.encode()) <= 1000000 and "\0" not in x.raw,
        "Choose a nonempty file up to 1,000,000 encoded characters.",
    )
    start = time.monotonic()
    options_digest = json.dumps(x.quality_options, sort_keys=True, separators=(",", ":"))
    h = digest(x.format + "\0" + x.delimiter + "\0" + x.goal + "\0" + options_digest + "\0" + x.raw)
    if x.action == "plan":
        check(x.engine == "minilm" or not a["guest"], "Demo uses the local model.", 403)
        # Only a remote structured planner requires aggregate statistics up front.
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
                accepted.append(
                    [
                        index,
                        "Updated" if index in changes else "Clean",
                        *changes.get(index, row),
                    ]
                )
                if len(accepted) == 8:
                    break
        rejected = [
            [i, reason, *profile["sample"][i - 2]] for i, reason in review["held"][:8]
        ]

        rid = secrets.token_hex(16)
        with db(True) as c:
            c.execute("delete from plans where expires<?", (time.time(),))
            c.execute(
                "delete from plans where owner=? and rowid not in (select rowid from plans where owner=? order by rowid desc limit 9)",
                (uid, uid),
            )
            c.execute(
                "insert into plans values(?,?,?,?,?,?,?)",
                (
                    rid,
                    uid,
                    int(time.time()) + 600,
                    h,
                    json.dumps(program),
                    preview["fingerprint"],
                    policy.model_dump_json(),
                ),
            )
        return JSONResponse(
            dict(
                ref=rid,
                review=review,
                profile=profile,
                policy=policy.model_dump(),
                trace=preview["trace"],
                model_policy=trace.get("model_policy"),
                kept=preview["kept"],
                held=preview["held"],
                changed=preview["changed"],
                sample=accepted,
                issues=rejected,
                ms=round((time.monotonic() - start) * 1000),
            )
        )
    with db() as c:
        plan = c.execute(
            "select * from plans where id=? and owner=?", (x.ref, uid)
        ).fetchone()
    check(
        plan and plan["expires"] >= time.time() and plan["hash"] == h,
        "Plan expired, already used or input changed. Review again.",
        409,
    )
    if x.action == "amend":
        corrected = sandbox(x)
        # An edit and an approval racing for the same review cannot both win.
        with db(True) as c:
            consume_plan(c, uid, x.ref)
        return JSONResponse(corrected)
    report = sandbox(x, json.loads(plan["program"]))
    check(
        report["fingerprint"] == plan["fp"],
        "Replayed result differs from preview. Review again.",
        409,
    )
    audit = dict(
        id=x.ref,
        at=int(time.time()),
        fp=report["fingerprint"],
        policy=json.loads(plan["policy"]),
        ms=round((time.monotonic() - start) * 1000),
        **{k: report[k] for k in ["kept", "held", "changed", "trace"]}
    )
    with db(True) as c:
        consume_plan(c, uid, x.ref)
        c.execute(
            "insert into runs values(?,?,?,?)",
            (x.ref, uid, audit["at"], json.dumps(audit)),
        )
        c.execute(
            "delete from runs where owner=? and rowid not in (select rowid from runs where owner=? order by rowid desc limit 100)",
            (uid, uid),
        )
        runs = history(c, uid)
    return JSONResponse(dict(**report, audit=audit, runs=runs))
