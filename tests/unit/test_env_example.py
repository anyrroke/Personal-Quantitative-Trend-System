from pathlib import Path

from pydantic import SecretStr

from pqp.core.config import Settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


def _parse() -> dict[str, str]:
    entries = {}
    for line in ENV_EXAMPLE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            entries[key] = value
    return entries


def test_env_example_matches_settings() -> None:
    assert set(_parse()) == {name.upper() for name in Settings.model_fields}


def test_env_example_has_no_secret_values() -> None:
    entries = _parse()
    for name, field in Settings.model_fields.items():
        if SecretStr in getattr(field.annotation, "__args__", ()):
            assert entries[name.upper()] == "", f"{name.upper()} must be blank in .env.example"
