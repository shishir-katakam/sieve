# Sieve · Sandboxed data cleaning workspace

Use Sieve's original sandboxed CSV workflow or the expanded data-quality workspace for CSV, TSV, Excel and JSON datasets. Both workflows use explicit cleaning operations and review before export; no user-provided Python, shell commands or SQL are executed.

**Interface update 2.4** · Independent, single-host application

Review the accepted and held counts in a proportional bar before approval. The two groups use separate files. The updated count overlaps the accepted rows and is excluded from the bar. Motion follows your device’s reduced-motion setting.

## Quick start

Use Linux x86-64 or Ubuntu under WSL2, Python 3.12 with venv, and a current browser. The first install needs access to PyPI. All model weights, vocabulary files, fonts and icons used by the default workflow are bundled. No API key or JavaScript build step is required.

The worker requires libseccomp.so.2. On Debian or Ubuntu install the libseccomp2 system package. If the filter cannot load the worker stops.

From the extracted project folder run `bash start.sh` and open [the local app](http://127.0.0.1:8102). The script installs pinned dependencies into .venv and starts a demo server on loopback. Later starts verify the installed versions and reuse a matching environment without fetching packages. Demo workspaces use synthetic data, expire after one hour, and are erased at sign-out. Do not use them for anything you need to keep.

For a persistent workspace, stop the demo with Ctrl+C and run the following commands in that same folder. The username is an example. Each account gets a separate private workspace.

```bash
source .venv/bin/activate
python manage.py add shishir
python manage.py run
```

Use a unique password of at least 12 characters. Regular mode disables guest access, including previously issued guest sessions. Use a persistent account for work you need to keep.

## Try it in under a minute

1. Inspect the synthetic contacts. Open **Held** to see duplicates, missing fields and malformed email addresses. Switch to **Accepted** to see what will change.
2. Open the sliders to review the policy, or switch to Manual and choose the rules. Use **Replan** after changing an instruction. Source, accepted and held tabs each show eight records per page. Every result can be inspected before approval.
3. Choose **Approve & run**. Download the accepted CSV, the held CSV and an audit JSON file. The sample should yield 9 accepted rows and 3 held rows.
4. Try a new UTF-8 file using the upload button, drag and drop, or the pencil editor. You can select comma, semicolon or tab in the editor. Limits are 500,000 bytes, 10,000 records, 50 distinct header fields and up to 100 fields in a record. Records whose field count does not match the header are held for review. A field may contain up to 8,192 characters.

## How the agent works

A restricted subprocess profiles the file. MiniLM compares the instruction to local policy examples, with explicit rules for field and duplicate constraints. The policy compiler emits a bounded sequence of typed operations. A dry run checks row accounting and postconditions. Review the actual proposed rules before approval. A local embedding classifier can misread negations or multiple goals.

**Strict** trims fields and holds incomplete rows. **Contacts** additionally lowercases email columns and checks basic syntax. It cannot establish address ownership or deliverability. **Preserve** allows blank cells. **Minimal** checks width and trims. Deduplication can use a full row, all email columns, or no key. The first match wins. No strategy guesses missing values. The order matters because normalizing case can reveal new duplicates.

A plan lasts ten minutes and is bound to the operator, source hash, delimiter, program and expected output digest. Approval reruns it in a fresh worker and verifies both exports. A single transaction consumes the plan and records the audit. New approval is necessary after editing the source. The worker has a three-second CPU limit, a five-second wall limit, a 192 MiB address-space limit and a Linux seccomp syscall allowlist. Restrictions start after loading trusted libraries and reject file opens and network sockets. No more than three workers run at once. This design only handles the supplied data language.

Held records include their source record number, reason and original JSON array. CSV prefixes that may be interpreted as spreadsheet formulas, including negative signs, are escaped as text. Keep the original file. The service does not persist raw rows. It stores up to ten recent plans per account and up to 100 aggregate run reports, of which 30 appear in history. Exports exist in the current tab. Download them before reloading.

## Optional model planner

To use an existing trusted local Ollama server, set OLLAMA_URL to its base address and OLLAMA_MODEL to an installed model supporting structured output. The default model name is qwen2.5:3b. Restart, sign into a persistent account and select Ollama under agent settings. The server receives the instruction and aggregate profiling statistics, not raw rows or column names. Never put sensitive customer data into an instruction. The model can propose only a validated policy. Explicit constraints for duplicate handling and missing fields take precedence where recognized. The UI discloses adjustments to the model suggestion. If inference fails, replan with MiniLM. The demo keeps this remote option disabled.

## Inspect and correct a row

**Find** searches the current tab, including values, record numbers and any displayed reason. Select a row or its number to see full fields. Updated records show the original and proposed values side by side.

Open the held record for Leo Chen. Choose **Correct a field**, enter a valid address and select **Apply and review**. A restricted worker replaces one cell, verifies all other records and expires the previous approval. The correction affects your working copy. Approve the new preview before exporting. Use the source editor for records with too many or too few columns. Record numbers count logical CSV rows including the header, so a quoted newline keeps its record number.

Email keys compare case-insensitively. If the policy allows blanks, a record missing any part of an email key stays distinct. Recognized address headers include Email, Work Email and Email Address. Voicemail and Email Status are ignored. The local planner combines profiling and preview in one isolated worker. Approval starts a separate replay.

## Expanded data-quality workspace

The expanded workspace is available below the original CSV Import Lab. It adds a second import and review pipeline without changing the original isolated CSV worker.

**Input formats and limits**

The advanced workspace accepts UTF-8 CSV/TSV, XLSX and JSON. File parsing, XML/XLSX reading, type inference, fuzzy matching and cleaning execute in a separate restricted subprocess with an 8-second CPU limit, 15-second wall timeout, 384 MiB address-space limit and the same seccomp filesystem/network restrictions used by the original CSV worker. XLSX reads the active worksheet. JSON must be an array of objects or an object containing a `data` array; values must be scalar strings, numbers, booleans or null. The advanced import limit is 1 MB, 10,000 records, 100 columns, 250,000 cells and 8,192 characters per cell. This is separate from the original core CSV workflow's 500 KB / 50-header limit.

**Schema and cleaning**

- Column types are inferred as email, phone, date, numeric or categorical. Header aliases are mapped to canonical names and shown in the review, for example `E-Mail ID → email`, `Mobile Number → phone`, and `DOB → date`.
- Dates are output as `YYYY-MM-DD`. Day/month/year is the default for India; choose month/day/year for US-style ambiguous dates. Invalid dates are held for review.
- Indian phone numbers have spaces, dashes and recognized +91 / 91 / 0091 / leading-zero prefixes removed. Valid 10-digit mobile numbers are retained; invalid phone values are flagged.
- Name and city fields are trimmed and title-cased. Known city variants include Hyd → Hyderabad, BLR/Bangalore → Bengaluru and Bombay → Mumbai.
- Currency symbols and thousands separators are removed from inferred numeric columns. Parenthesized negatives remain negative. Percentages are converted to decimal fractions (for example, 12.5% becomes 0.125).
- Exact duplicate records are removed. The fuzzy option additionally compares names at a similarity threshold of 0.88 when normalized phone numbers match. To bound worst-case work, it compares at most the 25 most recent same-phone candidates per row and 25,000 name pairs per dataset. Names over 128 characters or rows affected by an incomplete scan are flagged for manual review; the UI does not claim a complete fuzzy scan for those rows.
- Numeric outliers are flagged with IQR checks when there are at least four numeric values, plus domain checks such as age outside 0–120, marks outside 0–100 and negative salary/income. Outliers remain in the accepted dataset but are visibly flagged for review.
- Missing values can be filled per column using mean or median for numeric columns, mode, or the literal value `Unknown`. The preview reports how many accepted cells were filled.
- Natural-language custom rules are compiled to a finite typed operation set. The current parser supports numeric row filters such as “remove rows where age is below 18” (also above/over and equal-to comparisons). A sentence that cannot be safely compiled is explicitly marked unsupported and is not applied; the ordinary cleaning operations still run.

**Review, privacy and exports**

The preview shows accepted, held and flagged records, inferred schema, header mapping, completeness, duplicate counts, invalid counts, outliers and detected PII. Dates that cannot be parsed, filter matches and duplicate candidates are held; invalid phones and outliers are warnings rather than automatic row deletion.

Aadhaar-like numbers, PANs, phone numbers and email addresses are detected heuristically and masked in all advanced exports. There is no unmasked export toggle. CSV, XLSX, JSON and SQL INSERT statements are available, along with a PDF quality report and a separate held-record CSV. The XLSX export includes Accepted and Held sheets. The PDF includes before/after completeness and accepted-record comparison bars plus quality counts.

**Workspace roles, schedules and versions**

The first persistent account is the workspace admin. Subsequent accounts created through the admin member panel are members. When migrating an older database without roles, the earliest persistent account becomes admin and the other existing persistent accounts become members; temporary demo accounts remain admins within their isolated demo sessions.

Members can inspect and submit datasets. Admins see the pending queue and must approve or reject a submission before a version is created. Admins can also create weekly policies. Members can queue a new file against an enabled policy; each member may have up to 20 pending files, and the workspace queue is capped at 100 pending files / 50 MB. The single-process scheduler checks every 30 seconds and processes queued files on the policy's next weekly run, then creates a version owned by the uploading member. Scheduled files use the already-approved policy and do not wait for per-file approval.

Approved datasets are kept in version history. Admins can inspect all workspace versions and create a rollback version; members can see and export their own versions. The rollback creates a new version that points to the selected prior version, rather than overwriting history.

**Storage note:** immediate previews store a source hash and the masked review result, not the uploaded raw file. A file queued for a weekly policy is stored as a SQLite BLOB until its scheduled processing completes, after which the BLOB is cleared; the status and any processing error remain in the audit record. The database and backups are not encrypted by Sieve itself. Use encrypted storage and access-controlled backups for real personal or customer data.

## API examples

POST /api with {"action":"plan","raw":"name,city\nRia, Pune\nRia,Pune","goal":"Clean the entire spreadsheet"}. Inspect the policy and trace. Then send {"action":"approve","raw":"name,city\nRia, Pune\nRia,Pune","ref":"PLAN_ID"}. Send the same delimiter on both calls. Response fields clean and rejects are complete export strings. Use {"action":"list"} for audit history. To correct a cell before approval, use action amend with the same ref, raw and delimiter plus record, column and value. The first data record is 2 and the first column is 0. Submit the resulting raw text for a fresh plan. The previous ref expires on a successful edit.

For scripted requests, run `python manage.py token shishir` in the activated environment. Use the resulting secret only in the HTTP Authorization header as a Bearer token. Set Content-Type to application/json. Tokens expire after 24 hours. See [operations](OPERATIONS.md) for account recovery, backups and deployment.

## Verification

Run the following in the activated environment. The tests and benchmark start with disposable databases.

```bash
python -m unittest -v
python benchmark.py
python scale_check.py
python evaluate.py --details
python -m pip install playwright==1.62.0
python -m playwright install chromium firefox
python browser_check.py
python layout_check.py
```

Set AXE to a local axe.min.js path before running the browser check to include automated accessibility scans. Browser checks exercise the main flow at desktop and mobile widths, check layout overflow at nine widths between 320 and 1440 CSS pixels, and use reduced motion on mobile.

The expanded planner fixture contains 120 labelled instruction cases covering strict, preserve, contacts and minimal strategies with independent duplicate handling. Run `python evaluate.py --details` to measure MiniLM exact-match accuracy. To compare with Ollama, configure `OLLAMA_URL` and `OLLAMA_MODEL` for a trusted local server, then run the same command; the report records Ollama as not run when it is not configured. Accuracy is measured as an exact match of both strategy and deduplication policy. These are curated synthetic cases, not a production benchmark. The earlier 2.2 Ollama integration check remains historical; run `python check_ollama.py` to repeat it. Worker tests check denied file and socket operations, timeout recovery, formula escaping, multi-line cells, stale inputs and simultaneous approvals. These are targeted tests, not a sandbox certification.

One local run measured a preview and approval of a 251-row CSV with one duplicate. With 2 concurrent clients and 24 completed scenarios, median elapsed time was 90.53 ms and the 95th percentile was 101.36 ms. These are loopback measurements after warm-up, including HTTP. They exclude network latency outside the test machine and are not a service guarantee.

### Larger workload

**Workload** · 6001-row CSV, profile, preview, verify and export

Each version ran three times on the same host with the order reversed for the middle pair. Each run timed 12 sequential scenarios after one warm-up. The median of the three run medians was **392.69 ms for 2.0** and **271.96 ms for 2.1**. This includes loopback HTTP and response decoding. Startup, sample creation and browser rendering are excluded. See [the measurements](evidence/scale.json) for all runs. To repeat the comparison, run the bundled scale_check.py from each version using the same dependencies and machine.

Historical 2.1 measurements are in [evidence](evidence/). See [release verification](VERIFICATION.md) for the 2.2 scope and remaining deployment checks. See [operations](OPERATIONS.md) before handling live data.
