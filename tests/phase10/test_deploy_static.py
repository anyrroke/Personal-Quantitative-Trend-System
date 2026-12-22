"""WP10-1 / WP10-2 / WP10-6 static rules for the deployment files and operation scripts (they
are also exercised for real in the local acceptance run; Docker builds are BLOCKED on this
machine - see docs/audits/phase-10-local-deployment/containerization.md)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = [*sorted((ROOT / "scripts").glob("pqp-*.sh")), ROOT / "scripts/lib/pqp-common.sh"]
COMPOSE = ROOT / "deploy" / "docker-compose.yml"
DOCKERFILES = [ROOT / "deploy" / "Dockerfile", ROOT / "deploy" / "web.Dockerfile"]


def test_required_operation_scripts_exist_and_are_executable() -> None:
    for name in ("start", "stop", "restart", "status", "logs", "health", "backup", "user"):
        path = ROOT / "scripts" / f"pqp-{name}.sh"
        assert path.is_file() and path.stat().st_mode & 0o111, name


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_scripts_parse_with_macos_bash_3_2(path: Path) -> None:
    bash = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")
    assert bash
    subprocess.run([bash, "-n", str(path)], check=True)
    text = path.read_text()
    assert "declare -A" not in text and ",,}" not in text and "^^}" not in text  # bash 4 only


def test_scripts_never_delete_volumes_data_or_touch_production() -> None:
    text = "\n".join(p.read_text() for p in SCRIPTS)
    assert "down -v" not in text and "rm -rf" not in text and "dropdb" not in text
    assert "DATABASE_URL" not in text.replace("APP_DATABASE_URL", "")  # never the prod URL
    # refuses the production / shared test / system database names (P10-FIX-02 rule)
    assert "pqp|pqp_test|postgres|template0|template1|*_test" in text


def test_compose_binds_localhost_only_and_hides_the_database() -> None:
    doc = yaml.safe_load(COMPOSE.read_text())
    app, db = doc["services"]["app"], doc["services"]["db"]
    assert "ports" not in db
    assert all(str(p).startswith("127.0.0.1:") for p in app["ports"])
    assert doc["networks"]["internal"]["internal"] is True and db["networks"] == ["internal"]
    assert app["read_only"] is True and app["cap_drop"] == ["ALL"]
    assert app["depends_on"]["db"]["condition"] == "service_healthy"
    assert "healthcheck" in db and app["restart"] == db["restart"] == "unless-stopped"
    for svc in (app, db):  # no .env is loaded or mounted into any container
        assert "env_file" not in svc
        assert not any(".env" in str(v) for v in svc.get("volumes", []))
    assert "command" not in app  # no implicit migration on start


def test_images_are_pinned_never_latest() -> None:
    images = [s["image"] for s in yaml.safe_load(COMPOSE.read_text())["services"].values()]
    froms = [line.split()[1] for f in DOCKERFILES for line in f.read_text().splitlines()
             if line.startswith(("FROM ", "ARG PYTHON_IMAGE", "ARG UV_IMAGE"))]  # fmt: skip
    for ref in images + froms:
        if ref.startswith("${"):  # FROM ${PYTHON_IMAGE}: pinned by its ARG line (checked too)
            continue
        assert ":" in ref and not ref.endswith(":latest"), ref
    assert "uv sync --frozen" in (ROOT / "deploy" / "Dockerfile").read_text()
    assert "npm ci" in (ROOT / "deploy" / "web.Dockerfile").read_text()


def test_dockerignore_excludes_secrets_state_and_vcs() -> None:
    lines = set((ROOT / ".dockerignore").read_text().split())
    assert {".env", ".env.*", ".git", ".venv", "web/node_modules", "*.dump.age"} <= lines


def test_container_runs_as_non_root_with_graceful_stop() -> None:
    text = (ROOT / "deploy" / "Dockerfile").read_text()
    assert "USER pqp" in text and "STOPSIGNAL SIGTERM" in text and "HEALTHCHECK" in text
    assert "--no-proxy-headers" in text


def test_image_points_the_migration_tool_at_the_copied_proposal() -> None:
    text = (ROOT / "deploy" / "Dockerfile").read_text()
    assert "COPY docs/migrations/app_0001/ docs/migrations/app_0001/" in text
    assert "WORKDIR /app" in text and "PQP_MIGRATIONS_DIR=/app/docs/migrations" in text


def test_a_reused_pid_of_another_program_is_not_treated_as_our_server(tmp_path: Path) -> None:
    """Independent review P1-4: stop must never signal an unrelated process."""
    sleeper = subprocess.Popen(["sleep", "30"])
    try:
        home = tmp_path / "home"
        (home / "run").mkdir(parents=True)
        (home / "run" / "api.pid").write_text(str(sleeper.pid))
        script = (
            f'source "{ROOT}/scripts/lib/pqp-common.sh"; '
            "if pqp_api_pid >/dev/null; then echo OURS; else echo NOT_OURS; fi"
        )
        out = subprocess.run(["/bin/bash", "-c", script], env={"HOME": str(tmp_path),
                             "PQP_HOME": str(home), "PATH": "/usr/bin:/bin"},
                             capture_output=True, text=True, check=True)  # fmt: skip
        assert out.stdout.strip() == "NOT_OURS"
        assert sleeper.poll() is None  # untouched
    finally:
        sleeper.kill()
