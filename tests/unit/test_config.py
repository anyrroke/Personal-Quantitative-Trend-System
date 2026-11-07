import pytest
from pydantic import ValidationError

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError

pytestmark = pytest.mark.usefixtures("clean_env")

# Clearly fake placeholder used only to test secret handling; not a real credential.
FAKE_SECRET = "test-placeholder-not-a-real-key"


def test_defaults_without_env() -> None:
    s = Settings()
    assert s.app_env == "dev"
    assert s.database_url is None
    assert s.longport_app_key is None
    assert (s.ib_host, s.ib_port) == ("127.0.0.1", 7497)


def test_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FRED_API_KEY", FAKE_SECRET)
    monkeypatch.setenv("IB_PORT", "4002")
    s = Settings()
    assert s.fred_api_key is not None
    assert s.fred_api_key.get_secret_value() == FAKE_SECRET
    assert s.ib_port == 4002


def test_reads_dotenv_file(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text(f"FMP_API_KEY={FAKE_SECRET}\n")
    monkeypatch.chdir(tmp_path)
    assert Settings().missing("fmp_api_key") == []


def test_secrets_never_rendered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LONGPORT_APP_SECRET", FAKE_SECRET)
    s = Settings()
    assert FAKE_SECRET not in repr(s)
    assert FAKE_SECRET not in str(s)
    assert FAKE_SECRET not in s.model_dump_json()


def test_missing_treats_blank_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LONGPORT_APP_KEY", "   ")
    monkeypatch.setenv("LONGPORT_APP_SECRET", FAKE_SECRET)
    s = Settings()
    assert s.missing("longport_app_key", "longport_app_secret", "longport_access_token") == [
        "LONGPORT_APP_KEY",
        "LONGPORT_ACCESS_TOKEN",
    ]


def test_require_names_env_vars() -> None:
    with pytest.raises(MissingCredentialsError) as exc:
        Settings().require("Longbridge", "longport_app_key", "longport_access_token")
    assert exc.value.env_vars == ("LONGPORT_APP_KEY", "LONGPORT_ACCESS_TOKEN")
    assert "LONGPORT_APP_KEY" in str(exc.value)
    assert "Longbridge" in str(exc.value)


def test_require_passes_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEC_USER_AGENT", "pqp test@example.com")
    Settings().require("SEC EDGAR", "sec_user_agent")


def test_invalid_enum_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    with pytest.raises(ValidationError):
        Settings()
