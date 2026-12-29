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
    # Explicit typed intent rules take precedence over either model.
    minimal_intent = bool(
        re.search(r"\bminimal\b|\btrim[- ]only\b", text)
        or re.search(
            r"\b(?:only|just|solely)\b.{0,55}\b(?:trim|strip|tidy|clean|fix|normalize)\b.{0,35}\b(?:spaces?|whitespace|spacing)\b",
            text,
        )
        or re.search(
            r"\b(?:trim|strip|tidy)\b.{0,35}\b(?:extra|leading|trailing|surrounding)?\s*(?:spaces?|whitespace)\b",
            text,
        )
        or re.search(r"\b(?:whitespace|spacing)\s+(?:cleanup|cleaning|tidying|only)\b", text)
        or re.search(r"\b(?:fix|tidy|clean)\s+(?:the\s+)?spacing(?:\s+only)?\b", text)
        or re.search(r"\bexcept\s+(?:for\s+)?(?:surrounding|leading|trailing|extra)\s+spaces?\b", text)
        or re.search(r"\bno other cleanup\b.{0,45}\b(?:trim|strip|whitespace)\b", text)
    )

    preserve_blanks = bool(
        re.search(
            r"\b(?:allow|retain|preserve|keep|leave|accept)\b(?:\s+(?:all|the|any|their))?\s+(?:rows?|records?|cells?|fields?|values?)?\s*(?:with|containing|including)?\s*(?:the\s+)?(?:missing|blank|empty|incomplete|null)\b",
            text,
        )
        or re.search(
            r"\b(?:keep|retain|preserve)\s+(?:all\s+)?(?:rows?|records?)\s+(?:including|with|containing)\s+(?:the\s+)?(?:missing|blank|empty|incomplete|null)\b",
            text,
        )
        or re.search(
            r"\b(?:missing|blank|empty|null)\b[^.;]{0,30}\b(?:are|is|remain|may be|can be)?\s*(?:allowed|optional|fine|okay|ok)\b",
            text,
        )
        or re.search(
            r"\b(?:some|these|all)?\s*(?:fields?|cells?|values?)\s+(?:are|can be|may be)\s+optional\b",
            text,
        )
        or re.search(
            r"\b(?:do not|don't|never|dont)\b[^.;]{0,28}\b(?:reject|remove|drop|discard|delete|filter|fill)\b[^.;]{0,28}\b(?:missing|blank|empty|incomplete|null)\b",
            text,
        )
        or re.search(
            r"\b(?:do not|don't|never|dont)\s+fill\b[^.;]{0,30}\b(?:blank|missing|empty)\b",
            text,
        )
    )

    email_intent = bool(
        re.search(r"\b(?:e-?mail|mailing list|newsletter|subscribers?)\b", text)
        and re.search(
            r"\b(?:normalize|normalise|validate|check|lowercase|clean|prepare|build|create|use|identify|match|dedup|deduplicate|unique|outreach|one per)\b",
            text,
        )
    )

    strict_intent = bool(
        re.search(
            r"\b(?:incomplete|missing|blank|empty|unanswered|null|non[- ]empty|fully populated|required|populated|filled|complete (?:rows?|records?|data|fields?))\b"
            r"|\b(?:every|all)\s+(?:rows?|records?|cells?|fields?)\b.{0,35}\bcomplete\b"
            r"|\b(?:a|the)\s+value\s+in\s+(?:each|every|all)\s+(?:column|field|cell)\b"
            r"|\b(?:each|every|all)\s+(?:column|field|cell)\b.{0,30}\b(?:filled|populated|required)\b"
            r"|\b(?:require|required|need|must|ensure)\s+(?:all|every|each)\s+(?:the\s+)?(?:fields?|columns?|cells?)\b"
            r"|\bno\s+(?:missing|blank|empty|null)\s+(?:fields?|columns?|cells?|values?)\b"
            r"|\b(?:all|every|each)\s+(?:fields?|columns?|cells?)\s+(?:are\s+)?(?:present|complete|filled|required)\b",
            text,
        )
        and re.search(
            r"\b(?:remove|discard|drop|get rid of|exclude|reject|hold|delete|require|required|need|must|ensure|enforce|only keep|keep only|keep|validate|clean|prepare|filter|process)\b",
            text,
        )
    )

    if preserve_blanks:
        strategy = "preserve"
    elif strict_intent:
        strategy = "strict"
    elif email_intent:
        strategy = "contacts"
    elif minimal_intent:
        strategy = "minimal"
    elif re.search(r"\b(?:validate|check|lowercase|normalize|normalise)\s+(?:e-?mail|contacts)\b", text):
        strategy = "contacts"

    # Duplicate retention/removal is resolved per clause so a request to keep
    # blanks does not accidentally override a separate request to deduplicate.
    duplicate_clauses = [
        part.strip()
        for part in re.split(r"[.;]|\bbut\b|\bhowever\b|\bthen\b", text)
        if part.strip()
    ]
    keep_duplicates = any(
        re.search(
            r"\b(?:do not|don't|never|dont|without)\s+(?:deduplicat\w*|dedup\w*|merge|remove|drop|delete|discard|collapse|eliminate)\b[^.;]{0,35}\b(?:duplicates?|repeated(?:\s+(?:rows?|records?|entries?))?|identical(?:\s+(?:rows?|records?))?)\b",
            clause,
        )
        or re.search(
            r"\b(?:keep|retain|preserve|leave|allow)\s+(?:(?:all|every|each|any|exact)\s+)?(?:duplicates?|repeated(?:\s+(?:rows?|records?|entries?))?|identical(?:\s+(?:rows?|records?))?|duplicate\s+(?:rows?|records?|entries?))\b",
            clause,
        )
        or re.search(
            r"\b(?:keep|retain|preserve)\s+(?:all|every|each)\s+(?:original\s+)?(?:rows?|records?|entries?)\b",
            clause,
        )
        or re.search(
            r"\b(?:do not|don't|never|dont|without)\s+(?:deduplicat\w*|dedup\w*)\b",
            clause,
        )
        or re.search(
            r"\b(?:do not|don't|never|dont|without)\s+merge\s+(?:any\s+)?(?:rows?|records?|entries?)\b",
            clause,
        )
        for clause in duplicate_clauses
    ) or bool(re.search(r"\b(?:no dedup|without deduplication)\b", text))

    email_dedup = bool(
        re.search(r"\b(?:by|per|on|using)\s+(?:the\s+)?e-?mail(?:\s+address)?\b", text)
        or re.search(
            r"\b(?:one|single)\s+(?:record|row|contact|subscriber)\s+(?:for|per)\s+(?:each\s+)?(?:the\s+)?e-?mail\b",
            text,
        )
        or re.search(
            r"\b(?:e-?mail)(?:\s+address)?\b.{0,50}\b(?:unique|key|identifier|dedup|duplicate|one per)\b",
            text,
        )
        or re.search(
            r"\buse\b.{0,30}\be-?mail\b.{0,55}\b(?:identify|match|dedup|duplicate|unique|key)\b",
            text,
        )
        or re.search(
            r"\b(?:deduplicat\w*|dedup\w*|match|merge|remove|drop|check|validate|lowercase|normalize|normalise)\b.{0,55}\b(?:by|on|using|with|same)\b.{0,20}\be-?mail\b",
            text,
        )
        or re.search(
            r"\b(?:remove|drop|discard|delete|merge|deduplicat\w*|dedup\w*)\b.{0,35}\b(?:duplicate|repeated)\s+(?:e-?mail|emails|addresses?)\b",
            text,
        )
    )

    remove_duplicates = bool(
        re.search(r"\bdeduplicat\w*\b|\bdedup\w*\b", text)
        or re.search(
            r"\b(?:remove|drop|discard|delete|merge|collapse|eliminate|hold|clean|clean up)\b.{0,65}\b(?:duplicate|repeated|identical)\w*\b",
            text,
        )
        or re.search(
            r"\b(?:exact|identical|duplicate|repeated)\b.{0,35}\b(?:rows?|records?|entries?|pairs?)\b",
            text,
        )
        or re.search(
            r"\bkeep\s+only\s+one\s+copy\b.{0,35}\bduplicates?\b",
            text,
        )
    )

    if keep_duplicates:
        dedup = "none"
    elif email_dedup:
        dedup = "email"
    elif remove_duplicates:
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
