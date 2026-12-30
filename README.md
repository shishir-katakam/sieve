# Sieve · Sandboxed data quality workspace

Sieve turns CSV, JSON and Excel workbooks into reviewed, reproducible cleaned datasets. It combines local instruction planning with deterministic type-aware validation. Every proposed change is previewed; exports are replayed in an isolated worker and checked against the preview before approval.

The sandbox never accepts arbitrary Python, shell commands or SQL. Natural-language filters compile into a small typed rule language. SQL is generated as an export artifact; it is never executed by the application.

## Quick start

Use Linux x86-64 or Ubuntu under WSL2, Python 3.12 with venv, and a current browser. The first install needs access to PyPI. Model weights, vocabulary files, fonts and icons for the default MiniLM workflow are bundled. No API key or JavaScript build step is required.

The worker requires \`libseccomp.so.2\`. On Debian or Ubuntu install the \`libseccomp2\` system package. If the filter cannot load, the worker stops.

From the extracted project folder run:

\`\`\`bash
bash start.sh
\`\`\`

Open [the local app](http://127.0.0.1:8102). The demo uses synthetic workspaces, expires after one hour and is erased at sign-out. Do not use a demo for data you need to keep.

For a persistent workspace, stop the demo with Ctrl+C and run these commands in the same folder:

\`\`\`bash
source .venv/bin/activate
python manage.py add shishir
python manage.py run
\`\`\`

The first persistent account is created as an administrator. Later accounts are members by default. Use a unique password of at least 12 characters.

## Import and data limits

Import \`.csv\`, \`.tsv\`, \`.json\` and \`.xlsx\` files by selecting or dropping them into the workspace. JSON accepts arrays of objects or arrays. Excel import reads the first worksheet; macro-enabled workbooks are rejected and formulas are never evaluated. A workbook is read as data, not opened in Excel.

The default limits are 500,000 bytes per uploaded file, 10,000 data records, 50 unique header columns and 8,192 characters per cell. A malformed record can contain up to 100 fields so it can be held for inspection; accepted records must match the header width. The API request limit also accounts for JSON/base64 encoding.

## Data quality pipeline

Sieve profiles the file and infers email, phone, date, numeric and categorical columns. Header mapping standardizes common variations such as \`E-Mail ID\` to \`email\`, \`Mobile Number\` to \`phone\`, and \`Full Name\` to \`name\`. Review the resulting schema mapping and column types in the proposed plan.

The deterministic quality pass includes:

- Dates normalized to ISO \`YYYY-MM-DD\`. The default interpretation for ambiguous slash dates is day/month/year; choose month/day/year in agent settings when appropriate. Unparseable dates are held.
- Phone values have spaces, brackets and separators removed and are normalized to a plus-prefixed country code. Ten-digit Indian mobile numbers are normalized to \`+91\`; malformed numbers are held.
- Names and place fields have repeated whitespace removed and are standardized to title case. Known city variants such as \`Hyd\` and \`Hydrabad\` map to \`Hyderabad\`.
- Numeric columns accept common currency symbols, comma separators and percentage signs. Invalid numeric text is held. Domain checks flag age values outside 0–120, negative salaries/income and marks/percentages above 100; IQR bounds also flag statistical outliers when enough values are present.
- Fuzzy duplicate detection checks similar names sharing a normalized phone number. Exact-row and email-key deduplication remain available through the existing policy controls.
- Missing values can be left unchanged, held for review, or filled per column using mean, median, mode or \`Unknown\`. Mean and median require numeric columns. Review the selected strategy before approval.
- Natural-language conditions such as “remove rows where age is below 18” are converted to typed predicates. Matching rows are held with a reason rather than destructively deleted.

Type inference and schema mapping are heuristic; inspect them on important datasets. A date such as \`01/02/2026\` is inherently ambiguous without a locale choice. Fuzzy matching can produce false positives for people with similar names and shared phone numbers, so held rows remain inspectable.

The original Strict, Contacts, Preserve and Minimal policies remain available. They still control completeness, email validation, whitespace and exact/email deduplication. The advanced quality pass runs before these policy operations.

## Review, exports and audit

The workflow is preview → review → approve → replay → export. A preview is bound to the original file, format, delimiter and cleaning settings and expires after ten minutes. Approval reruns the selected program in a fresh worker and compares the output fingerprint. Editing the source invalidates the prior review.

After approval, download:

- Accepted CSV and held-row CSV.
- Accepted Excel workbook (\`.xlsx\`) and JSON.
- SQL \`INSERT\` statements. These are generated text; Sieve does not connect to a target database or execute the statements.
- A PDF quality report with completeness, invalid, duplicate and outlier counts, plus vector before/after charts.
- An audit JSON record.

Spreadsheet-formula prefixes are escaped in CSV output. Enable PII masking to mask Aadhaar, PAN, phone and email values in accepted-data CSV/Excel/JSON/SQL exports and the held-row CSV. The browser preview remains a review surface and may show original values; protect access to the workspace accordingly.

## AI planner evaluation

MiniLM is the default local instruction planner. Ollama can be configured for persistent accounts; it receives the instruction and aggregate profiling information, not raw records or column names. The deterministic compiler validates the model's policy and explicit recognized constraints take precedence.

The repository includes \`evaluation_cases.json\` with 120 labelled planner cases across policy strategies and duplicate modes. Run:

\`\`\`bash
python evaluate.py
\`\`\`

To compare with a trusted local Ollama instance:

\`\`\`bash
OLLAMA_URL=http://127.0.0.1:11434 OLLAMA_MODEL=qwen2.5:3b python evaluate.py
\`\`\`

The script reports measured accuracy, split results and per-case predictions in \`evaluation_results.json\`. Ollama results are reported as unavailable when no server is configured; no accuracy figures are assumed. The benchmark set is a project evaluation set, not an independent external validation.

## Roles, weekly cleaning and versions

Persistent accounts use two roles. Members can upload files and prepare cleaning previews. Administrators can review the pending queue and approve exports. The first persistent account is administrator; subsequent accounts are members. From the trusted server shell, use \`python manage.py promote USER\` or \`python manage.py demote USER\` to change roles. The last persistent administrator cannot be demoted.

Administrators can save a reviewed policy as a weekly schedule. Members can queue a new CSV, JSON or Excel file for that policy. Scheduled uploads are temporarily stored in SQLite until the next weekly run, then their raw content is cleared after success or failure. The scheduler runs inside the single application process; keep one Sieve application process per database and do not run multiple replicas against the same database.

Each approved cleaned CSV is saved as a version for its uploader. The Versions view can restore a prior version as a new download; it does not overwrite the current browser file. Sieve retains the latest 50 versions and 100 audit runs per workspace. Normal interactive previews do not persist raw uploads. Scheduled uploads are the explicit exception because the weekly worker needs the source file after the browser session ends.

## Security model and retention

A restricted subprocess profiles, previews and replays data. It has a three-second CPU limit, five-second wall limit, 192 MiB address-space limit and a Linux seccomp syscall allowlist. It cannot open files or create network sockets after trusted libraries are loaded. No more than three workers run at once.

Persistent account passwords use Argon2id. Sessions use HttpOnly SameSite=Strict cookies and server-side token digests. Each workspace has a separate owner ID in the database. The application uses local SQLite storage; it does not encrypt database contents itself. Use encrypted disks and access-controlled encrypted backups. Treat the database and backups as sensitive, especially when scheduled uploads are enabled.

## API

The main endpoint is \`POST /api\`. For example:

\`\`\`json
{
  "action": "plan",
  "raw": "Name,Age\\nAsha,17\\nBala,21",
  "format": "csv",
  "goal": "remove rows where age is below 18",
  "quality_options": {
    "map_schema": true,
    "date_order": "dmy",
    "mask_pii": true,
    "missing": {"age": "leave"}
  }
}
\`\`\`

Inspect the returned policy, inferred types, schema mapping and held rows before approval. Then submit the exact same \`raw\` source and \`ref\` with \`action: "approve"\`. The server reuses the saved format and settings, so a browser cannot change the cleaning configuration after preview. Members cannot approve their own exports.

Use \`{"action":"list"}\` for run history, \`{"action":"pending"}\` for the administrator queue, \`{"action":"versions"}\` for saved dataset versions and \`{"action":"schedules"}\` for weekly policies. Scheduled upload requires explicit consent to temporary server-side storage.

For scripted requests, run \`python manage.py token USER\` in the activated environment. Send the resulting secret only in the HTTP Authorization header as a Bearer token. Tokens expire after 24 hours.

## Verification

Run in the activated environment:

\`\`\`bash
python -m pip check
python -m unittest -v
python evaluate.py
python benchmark.py
python scale_check.py
python -m pip install playwright==1.62.0
python -m playwright install chromium firefox
python browser_check.py
python layout_check.py
\`\`\`

The tests use disposable databases and synthetic data. Browser checks exercise desktop/mobile flows, reduced motion and layout overflow. Set \`AXE\` to a local \`axe.min.js\` path to include the automated accessibility scan.

## Deployment status

The project is designed for one Linux host, one application process, local SQLite and one dedicated origin. Production deployment, DNS and live HTTPS are not verified by the repository's current local test suite. For an IOMP demo on localhost, this does not block local use. See [OPERATIONS.md](OPERATIONS.md) before using live data or exposing the service.
