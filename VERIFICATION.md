# Verification

This repository contains the 2.2 implementation from the December 15 engineering work. The earlier 2.1 evidence files remain as historical reference.

Run `python -m unittest -v` in a Python 3.12 environment with requirements.lock installed. The GitHub Actions workflow performs a clean dependency installation, backend tests, Chromium and Firefox browser checks, a local benchmark and hardened Docker runtime checks. The workflow's result must be checked after the initial push.

A private-CA HTTPS harness is provided in check_https.py. Set up Caddy on a Linux host and run `python check_https.py`. For the live deployment checklist, use verify_live.py only against a deployment you own or have permission to test.

The December 15 engineering session demonstrated local HTTPS and offline Docker execution with a preloaded dependency base. The full public service, target-host certificate and DNS setup, clean online Docker build, production load and CI run are separate verification steps.

The earlier session exercised eight structured-policy scenarios over HTTP against a real local Qwen2.5 3B Ollama instance. All eight passed with explicit instruction constraints applied. Initial runtime telemetry was disabled and the integration was rerun in a network-isolated loopback environment. No remote Ollama deployment was tested.

The backend suite was rerun on December 18, 2026 from the prepared repository using the pinned dependencies available from the December 15 build. Result: Ran 37 tests in 4.020s — all passed. See [the log](evidence/backend.txt).
