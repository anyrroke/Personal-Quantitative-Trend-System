"""Audit evidence must never contain credentials (Phase 3B-F2-2a, P1-4).

Scans every file under docs/audits/ and docs/migrations/ - including git-ignored ones such as
docs/audits/phase3b-r1.2.1/e2e-run.log - for credential patterns. Each pattern has positive
and negative self-tests so a broken pattern cannot silently pass.
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCANNED = (ROOT / "docs" / "audits", ROOT / "docs" / "migrations")

PATTERNS: dict[str, re.Pattern[str]] = {
    # scheme://user:password@host  (a password is present)
    "url_with_password": re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/:@'\"<>]+:[^\s/@'\"<>{}%]+@"),
    # KEY=value / KEY: value for secret-looking names with a real-looking value
    "secret_assignment": re.compile(
        r"(?i)\b[A-Z0-9_]*(PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APP_KEY|PRIVATE_KEY)\s*[=:]\s*['\"]?(?![<{%$:]|\s|set\b|none\b|null\b|\*+)[^\s'\"]{6,}"
    ),
    # SQL: PASSWORD '<literal>'
    "sql_password_literal": re.compile(r"(?i)\bPASSWORD\s+'[^'\s]{4,}'"),
    "bearer_token": re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{16,}"),
    "private_key_block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "scram_hash": re.compile(r"SCRAM-SHA-256\$\d+:"),
    "md5_role_hash": re.compile(r"\bmd5[0-9a-f]{32}\b"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "openai_style_key": re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
}

POSITIVE = {
    "url_with_password": ["postgresql+psycopg://pqp:hunter2secret@localhost:5432/pqp"],
    "secret_assignment": [
        "FMP_API_KEY=abcd1234efgh",
        "LONGPORT_ACCESS_TOKEN: 'eyJhbGciOi'",
        "password=Sup3rS3cret",
    ],
    "sql_password_literal": ["ALTER ROLE pqp_app PASSWORD 'hunter2x'"],
    "bearer_token": ["Authorization: Bearer abcdefghijklmnop1234"],
    "private_key_block": ["-----BEGIN RSA PRIVATE KEY-----"],
    "scram_hash": ["SCRAM-SHA-256$4096:abc"],
    "md5_role_hash": ["md5" + "0123456789abcdef" * 2],
    "aws_access_key": ["AKIAABCDEFGHIJKLMNOP"],
    "github_token": ["ghp_" + "a" * 36],
    "openai_style_key": ["sk-" + "a" * 24],
}
NEGATIVE = [  # legitimate text that appears in the audit documents
    "postgresql+psycopg://local_superuser@/pqp_test?host=/tmp",
    "e.g. postgresql+psycopg://pqp:password@localhost:5432/pqp".replace("password", "<password>"),
    "password=set",
    "--   \\password <reviewer>",
    "ALTER ROLE {} PASSWORD {}",
    "PASSWORD %(p)s",
    "MIGRATION_DATABASE_URL=",
    "APP_DB_ROLE=pqp_app",
    "sha256 4c2b70c2102c6a588d8b75f2d89175b9e331ef3233e7e4f8e8506c4c94cb4acc",
]


def _files() -> list[Path]:
    return sorted(
        p for base in SCANNED for p in base.rglob("*") if p.is_file() and p.name != ".DS_Store"
    )


def test_scanned_set_includes_git_ignored_evidence() -> None:
    names = {p.relative_to(ROOT).as_posix() for p in _files()}
    assert "docs/audits/phase3b-r1.2.1/e2e-run.log" in names  # git-ignored, still scanned
    visible = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "docs/audits", "docs/migrations"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    assert visible and set(visible) <= names  # every tracked / untracked evidence file is scanned


@pytest.mark.parametrize("name", sorted(PATTERNS))
def test_patterns_detect_their_samples(name: str) -> None:
    for sample in POSITIVE[name]:
        assert PATTERNS[name].search(sample), (name, sample)


def test_patterns_do_not_flag_legitimate_text() -> None:
    for sample in NEGATIVE:
        hits = [n for n, p in PATTERNS.items() if p.search(sample)]
        assert not hits, (sample, hits)


def test_no_credentials_in_audit_or_migration_evidence() -> None:
    findings = []
    for path in _files():
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            findings.append(f"{path.relative_to(ROOT)}: not UTF-8 text (cannot be scanned)")
            continue
        for lineno, line in enumerate(content.splitlines(), start=1):
            for name, pattern in PATTERNS.items():
                if pattern.search(line):
                    findings.append(f"{path.relative_to(ROOT)}:{lineno}: {name}")
    assert findings == []
