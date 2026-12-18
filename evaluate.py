"""Compare local policy routing against explicit expected policies."""

import json

from planner import suggest

checks = [
    ("Normalize emails in this CSV before outreach", "contacts", "full"),
    ("Build a newsletter mailing list for the team", "contacts", "full"),
    ("Check email syntax and dedup by email", "contacts", "email"),
    ("Keep incomplete records but remove duplicate rows", "preserve", "full"),
    ("Allow missing values and keep duplicates", "preserve", "none"),
    ("Clean the entire dataset", "strict", "full"),
    ("Only tidy the spaces, do not merge records", "minimal", "none"),
    ("Can you strip extra whitespace only?", "minimal", "none"),
    ("Get rid of rows with unanswered fields", "strict", "full"),
    ("We need every record, including the ones with missing data", "preserve", "full"),
    ("Require all columns to be filled, keep duplicates", "strict", "none"),
    ("Clean up duplicate rows for importing", "strict", "full"),
]
checks += [
    ("Throw away incomplete rows and merge identical pairs", "strict", "full"),
    ("Strip leading spaces only", "minimal", "none"),
    ("Some fields are optional. Please leave blanks alone", "preserve", "full"),
    ("Check emails, one contact per email", "contacts", "email"),
    ("Clean a list of leads for our newsletter", "contacts", "full"),
    ("Clean the spreadsheet and keep duplicates", "strict", "none"),
    ("Allow empty cells, keep duplicates", "preserve", "none"),
    ("Get this file ready for analysis", "strict", "full"),
]
cases = []
for goal, strategy, dedup in checks:
    prediction = suggest(goal, {"emails": [1]}, "minilm")
    actual = [prediction.strategy, prediction.dedup]
    cases.append(
        dict(
            split="development" if len(cases) < 12 else "additional",
            goal=goal,
            expected=[strategy, dedup],
            actual=actual,
            match=actual == [strategy, dedup],
        )
    )
print(
    json.dumps(
        dict(n=len(checks), matched=sum(r["match"] for r in cases), results=cases),
        indent=2,
    )
)
