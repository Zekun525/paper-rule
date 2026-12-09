# Testing & Verification

All tests run cleanly offline using synthetic data, deterministic `DemoExperts` fixtures, and mocked `httpx` transports.

## Automated Test Suite

On Linux/macOS:

```bash
pytest -q
```

On Windows PowerShell (ensuring Git bare fixtures default to `main` matching `GitSync.init()`):

```powershell
$env:GIT_CONFIG_COUNT = "1"
$env:GIT_CONFIG_KEY_0 = "init.defaultBranch"
$env:GIT_CONFIG_VALUE_0 = "main"
python -m pytest -q
```

`tests/test_codex_installation.py` exercises optional POSIX directory symlinks and is automatically skipped on standard Windows environments where symlink privilege is restricted.

## Static Analysis, Evals & Packaging Smoke

```bash
ruff check src tests scripts evals setup.py
node --check src/paperrule/studio_web/studio.js
python evals/team_offline.py --output evals/reports/team-offline.json
python evals/team_http.py --output .test-tmp/team-http.json
python scripts/privacy_check.py
python scripts/history_privacy_check.py
```

For clean wheel packaging and CLI smoke verification:

```bash
python scripts/wheel_smoke.py dist/paperrule-0.3.0-py3-none-any.whl --temporary-root .test-tmp
```
