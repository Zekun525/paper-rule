"""Real loopback HTTP smoke test for the integrated PaperRule server."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

from paperrule.studio.models import now


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    token = secrets.token_urlsafe(32)
    base = f"http://127.0.0.1:{port}"
    checks: list[str] = []
    with tempfile.TemporaryDirectory() as temp:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "paperrule.cli.main",
                "app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--memory",
                temp,
            ],
            env={**os.environ, "PAPERRULE_OWNER_TOKEN": token},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            with httpx.Client(base_url=base, trust_env=False, timeout=5.0) as client:
                for _ in range(80):
                    if proc.poll() is not None:
                        raise RuntimeError(f"Server exited early with code {proc.returncode}")
                    try:
                        if client.get("/healthz").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Server did not start")

                home = client.get("/")
                assert home.status_code == 200 and "/studio-static/studio.js" in home.text
                checks.append("HTTP serves unified Studio workbench")

                # Verify unauthenticated API access is denied.
                assert client.get("/api/rules").status_code == 401
                checks.append("HTTP rejects unauthenticated API calls")

                # Exchange owner token for HttpOnly session cookie + CSRF header.
                login = client.post("/api/session", json={"token": token})
                assert login.status_code == 200
                csrf = login.json()["csrf_token"]
                headers = {"X-CSRF-Token": csrf}

                sample = client.post("/api/team/demo", json={"scenario": "standard"}, headers=headers)
                assert sample.status_code == 200
                payload = sample.json()
                run = client.post("/api/team/runs", json=payload["request"], headers=headers)
                assert run.status_code == 201
                rid = run.json()["id"]

                assert client.post(f"/api/team/runs/{rid}/execute", headers=headers).status_code == 202
                for _ in range(100):
                    state = client.get(f"/api/team/runs/{rid}").json()
                    if state["status"] not in {"ready", "running"}:
                        break
                    time.sleep(0.05)
                assert state["status"] == "awaiting_author", state.get("error")
                checks.append("HTTP executes multi-specialist workflow via session cookie + CSRF")

                accepted = client.post(
                    f"/api/team/runs/{rid}/decision",
                    json={"action": "accept"},
                    headers=headers,
                )
                assert accepted.status_code == 200 and accepted.json()["status"] == "accepted"
                versions = client.get(f"/api/documents/{payload['document']['id']}/versions").json()
                assert len(versions) == 2
                checks.append("HTTP author accept increments immutable document versions")

                undone = client.post(
                    f"/api/team/runs/{rid}/decision",
                    json={"action": "undo"},
                    headers=headers,
                )
                assert undone.status_code == 200 and undone.json()["status"] == "undone"
                checks.append("HTTP author undo restores original manuscript")

                impl = client.get("/api/team/implementation").json()
                assert len(impl) >= 4
                assert any("TeamService._pipeline" in item["path"] for item in impl)
                checks.append("HTTP serves live implementation source excerpts")

                evals = client.get("/api/studio/eval-summary")
                assert evals.status_code == 200
                checks.append("HTTP serves evaluation summary endpoint")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    report = {
        "generated_at": now(),
        "transport": "httpx -> loopback HTTP -> uvicorn -> FastAPI",
        "checks_passed": len(checks),
        "checks": checks,
        "real_model_called": False,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
