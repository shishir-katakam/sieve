# Verification

## Expanded data quality branch

The expanded data quality platform was verified by GitHub Actions on December 30, 2026, on branch `feat/expanded-data-quality-platform`, commit `40302121645ddab94690bb50d91633a8d74d62c7`.

Workflow: https://github.com/shishir-katakam/sieve/actions/runs/52763778530

All workflow steps passed:

- 59 unit tests, including the original application tests and new data quality tests.
- 120-case MiniLM planner evaluation.
- Chromium and Firefox browser checks, including mobile widths down to 320 CSS pixels.
- Local benchmark.
- Docker build.
- Unit tests inside the read-only, capability-dropped container.
- Docker smoke test.

MiniLM selected the expected policy on 106 of 120 labelled cases (88.33%). The development split accuracy was 88.10%; the holdout split accuracy was 88.89%. These are results on the repository's own small labelled evaluation set, not an independent benchmark. Ollama comparison was not run in this CI job because no Ollama server was configured; the evaluator reports it as `not_configured` rather than estimating a score.

The tests exercise CSV, JSON and XLSX import, Excel date serials, date and phone normalization, schema mapping, numeric parsing, domain and IQR outliers, fuzzy duplicates, missing-value handling, PII masking, SQL/XLSX/JSON/PDF exports, preview/approval replay, role-based review, weekly queued processing, versions and rollback.

## Remaining deployment verification

Production deployment, public DNS, live HTTPS certificates, reverse-proxy configuration, multi-host load and production retention policies have not been verified. Sieve is still designed for one application process on one Linux host with local SQLite. The weekly scheduler runs inside that process; do not share its database across replicas.

The optional Ollama planner requires a trusted configured Ollama instance. This CI run did not measure Ollama accuracy. Configure `OLLAMA_URL` and `OLLAMA_MODEL`, then run `python evaluate.py` to compare it against MiniLM.

## Running the verification suite

Use Python 3.12 with the pinned dependencies:

```bash
python -m pip check
python -m unittest -v
python evaluate.py
python benchmark.py
python scale_check.py
python -m pip install playwright==1.62.0
python -m playwright install chromium firefox
python browser_check.py
python layout_check.py
docker build -t local-check .
bash docker_smoke.sh local-check
```

Historical 2.1 and 2.2 evidence files remain in `evidence/` for reference. Their measurements predate the expanded data quality branch and should not be read as measurements of this version.
