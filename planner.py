"""A model proposes a policy. The compiler controls the instruction set and order."""

import os
import re
from typing import Literal

import httpx
from fastapi import HTTPException
from platform_api import check
from pydantic import BaseModel, ConfigDict
from semantic import embed


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strategy: Literal["strict", "preserve", "contacts", "minimal"]
    dedup: Literal["full", "email", "none"]


examples = [
    ("strict", "Clean the entire spreadsheet. Hold duplicates and incomplete records."),
    ("strict", "Prepare this dataset for a reliable import and fix formatting."),
    (
        "preserve",
        "Keep missing values and incomplete records. Allow blanks and empty fields.",
    ),
    ("preserve", "Do not drop empty cells. Some information is optional."),
    ("contacts", "Prepare a mailing list. Normalize and validate email addresses."),
    ("contacts", "Clean contacts for our newsletter. Exclude invalid emails."),
    (
        "minimal",
        "Only trim whitespace and fix column counts. Preserve duplicates and blank cells.",
    ),
    ("minimal", "Only tidy spacing. Keep every row."),
]
prototypes = embed([q for k, q in examples])


def suggest(goal, profile, engine, *, trace=None):
    proposed = None
    text = " ".join(goal.casefold().replace("’", "'").split())
    if engine == "ollama":
        url = os.getenv("OLLAMA_URL", "")
        check(url, "Configure OLLAMA_URL before using this planner.", 503)
        summary = {k: v for k, v in profile.items() if k not in ("header", "sample")}
        try:
            with httpx.Client(
                trust_env=False, timeout=httpx.Timeout(60, connect=4)
            ) as client:
                result = client.post(
                    url.rstrip("/") + "/api/chat",
                    json=dict(
                        model=os.getenv("OLLAMA_MODEL", "qwen2.5:3b"),
                        stream=False,
                        format=Policy.model_json_schema(),
                        options={"temperature": 0, "num_predict": 96},
                        messages=[
                            {
                                "role": "system",
                                "content": "Select a CSV policy. Strict requires complete rows. Preserve allows empty fields. Contacts requires complete rows, lowercase and validate emails. Minimal is only for a trim-only request. Decide dedup independently. Use none when asked to keep duplicates or every record. Use full to remove exact duplicates. Use email to match by email. Do not infer missing values.",
                            },
                            {
                                "role": "user",
                                "content": goal + "\nProfile: " + str(summary),
                            },
                        ],
                    ),
                )
                result.raise_for_status()
                proposed = Policy.model_validate_json(
                    result.json()["message"]["content"]
                )
                if trace is not None:
                    trace["model_policy"] = proposed.model_dump()
        except (ValueError, httpx.HTTPError, KeyError, TypeError):
            raise HTTPException(
                502, "Model unavailable or invalid reply. Retry with MiniLM."
            )
    if not text:
        return proposed or Policy(strategy="strict", dedup="full")
    if proposed:
        strategy = proposed.strategy
    else:
        i = int((prototypes @ embed([text])[0]).argmax())
        strategy = examples[i][0]
    # Explicit user constraints take precedence over either model's classification.
    if re.search(r"only (?:trim|tidy)|(?:trim|strip) .*spaces? only", text):
        strategy = "minimal"
    elif re.search(
        r"(?:remove|discard|drop|get rid of|exclude|reject|hold) [^.,;]{0,30}(?:unanswered|null|incomplete|missing|blank|empty)|(?:require|need) (?:all|every) (?:columns?|fields?)|require every (?:field|column)\\b",
        text,
    ) and not re.search(r"\b(?:not|don.t) (?:remove|drop|discard)", text):
        strategy = "strict"
    elif re.search(
        r"\b(?:allow|retain|preserve|keep) (?:the )?(?:(?:rows?|records?) (?:with|containing) )?(?:missing|blank|empty|incomplete|null)",
        text,
    ):
        strategy = "preserve"
    elif re.search(r"(?:validat\w*|check|lowercase|normaliz\w*|standardiz\w*) (?:e-?mail|contacts)", text):
        strategy = "contacts"

    if (
        re.search(r"(?:validat\\w*|lowercase|normaliz\\w*|standardiz\\w*) e-?mail", text)
        and strategy != "minimal"
    ):
        strategy = "contacts"
    preserve_duplicates = re.search(
        r"\b(?:do not|don't|never|dont) (?:dedup\w*|(?:merge|remove|drop|delete|discard) (?:any )?(?:duplicates?|rows?|records?))\b"
        r"|\b(?:keep|retain|preserve) (?:(?:all |the )?(?:exact )?duplicates?|all (?:rows|records))\b",
        text,
    )
    # Read requirements for missing cells separately from duplicate instructions.
    allow_blanks = re.search(
        r"\b(?:do not|don't|never|dont) (?:remove|drop|discard|delete|reject|exclude) [^.,;]{0,30}(?:blank|missing|incomplete|empty)"
        r"|\b(?:keep|preserve|retain) (?:all )?(?:rows|records) including (?:the )?(?:blank|missing|incomplete|empty)",
        text,
    )
    if allow_blanks and strategy != "minimal":
        strategy = "preserve"
    if preserve_duplicates or re.search(
        r"\bno dedup|\b(?:keep|retain|preserve) (?:each|every) (?:row|record)\b", text
    ):
        dedup = "none"
    elif re.search(r"\b(?:by|per|on) (?:the )?e-?mail\b", text):
        dedup = "email"
    elif re.search(
        r"\b(?:exact|identical) (?:row|record|duplicate)|\b(?:remove|drop|discard|delete|merge) (?:the |all )?duplicates?\b",
        text,
    ):
        dedup = "full"
    elif strategy == "minimal":
        dedup = "none"
    else:
        dedup = proposed.dedup if proposed else "full"
    return Policy(strategy=strategy, dedup=dedup)


def compile_policy(p):
    """The isolated worker resolves indices from its own CSV header."""
    ops = ["shape", "trim"]
    if p.strategy == "contacts":
        ops.append("case")
    if p.strategy in ("strict", "contacts"):
        ops.append("complete")
    if p.strategy == "contacts":
        ops.append("email")
    if p.dedup != "none":
        ops.append("unique")
    return [
        dict(tool=op, by_email=(op == "unique" and p.dedup == "email")) for op in ops
    ]
