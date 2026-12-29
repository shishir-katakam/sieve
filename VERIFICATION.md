# Verification

This branch expands the original 2.2 Sieve application with a separate advanced data-quality workspace. The earlier 2.1 evidence files and the 2.2 run notes below are historical reference, not verification of the expanded features.

Run `python -m unittest -v` in a Python 3.12 environment with requirements.lock installed. The suite now includes import/normalization tests for CSV, TSV, XLSX and JSON; date, phone and numeric normalization; fuzzy duplicates; outlier flags; missing-value strategies; typed natural-language filters; PII masking; member/admin approval; all advanced export formats; and weekly scheduled processing. The GitHub Actions workflow performs a clean dependency installation, backend tests, Chromium and Firefox browser checks, a local benchmark and hardened Docker runtime checks. Confirm the latest branch workflow is green before merging or deploying.

A private-CA HTTPS harness is provided in check_https.py. Set up Caddy on a Linux host and run `python check_https.py`. For the live deployment checklist, use verify_live.py only against a deployment you own or have permission to test.

The December 15 engineering session demonstrated local HTTPS and offline Docker execution with a preloaded dependency base. The full public service, target-host certificate and DNS setup, clean online Docker build and production load are separate verification steps. The advanced scheduler is intentionally single-process; multi-worker and multi-replica execution is not verified or supported.

The earlier session exercised eight structured-policy scenarios over HTTP against a real local Qwen2.5 3B Ollama instance. All eight passed with explicit instruction constraints applied. Initial runtime telemetry was disabled and the integration was rerun in a network-isolated loopback environment. No remote Ollama deployment was tested.

The backend suite was rerun on December 18, 2026 from the prepared repository using the pinned dependencies available from the December 15 build. Historical result: 37 tests passed in 4.020s. See [the log](evidence/backend.txt). That result predates the advanced workspace and must not be treated as a test result for this branch.

The planner evaluation fixture now contains 120 labelled synthetic instructions. Run `python evaluate.py --details` for MiniLM exact-match accuracy. Set `OLLAMA_URL` and `OLLAMA_MODEL` to include the Ollama comparison; without those settings the script reports Ollama as not run. No Ollama accuracy result should be inferred from the fixture alone.
