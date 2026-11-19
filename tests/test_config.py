from pathlib import Path

import pytest

from fundamentals.config import ConfigError, load_settings, validate_user_agent


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in ("SEC_USER_AGENT", "DATA_DIR", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)


def write_env(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_loads_valid_env_file(tmp_path):
    env = write_env(tmp_path, 'SEC_USER_AGENT="Jane Doe jane@example.com"\nDATA_DIR=/tmp/x\n')
    s = load_settings(env)
    assert s.sec_user_agent == "Jane Doe jane@example.com"
    assert s.data_dir == Path("/tmp/x")
    assert s.anthropic_api_key is None


def test_env_var_overrides_file(tmp_path, monkeypatch):
    env = write_env(tmp_path, 'SEC_USER_AGENT="File User file@example.com"\n')
    monkeypatch.setenv("SEC_USER_AGENT", "Env User env@example.com")
    assert load_settings(env).sec_user_agent == "Env User env@example.com"


def test_data_dir_defaults(tmp_path):
    env = write_env(tmp_path, 'SEC_USER_AGENT="Jane Doe jane@example.com"\n')
    assert load_settings(env).data_dir == Path("data")


def test_default_env_file_lookup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "myenv.env").write_text('SEC_USER_AGENT="My Env me@example.com"\n')
    assert load_settings().sec_user_agent == "My Env me@example.com"
    (tmp_path / ".env").write_text('SEC_USER_AGENT="Dot Env dot@example.com"\n')
    assert load_settings().sec_user_agent == "Dot Env dot@example.com"


def test_missing_user_agent_raises(tmp_path):
    env = write_env(tmp_path, "DATA_DIR=data\n")
    with pytest.raises(ConfigError, match="SEC_USER_AGENT is not set"):
        load_settings(env)


def test_missing_env_file_and_no_var_raises(tmp_path):
    with pytest.raises(ConfigError, match="SEC_USER_AGENT is not set"):
        load_settings(tmp_path / "does_not_exist.env")


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_user_agent_raises(value):
    with pytest.raises(ConfigError, match="not set"):
        validate_user_agent(value)


@pytest.mark.parametrize(
    "value", ["Jane Doe", "Jane Doe jane@", "Jane jane.example.com", "MyBot/1.0"]
)
def test_user_agent_without_email_raises(value):
    with pytest.raises(ConfigError, match="no contact email"):
        validate_user_agent(value)


@pytest.mark.parametrize("value", ["jane@example.com", "<jane@example.com>"])
def test_user_agent_without_name_raises(value):
    with pytest.raises(ConfigError, match="no name"):
        validate_user_agent(value)


@pytest.mark.parametrize(
    "value",
    ["Jane Doe jane@example.com", "Acme Research admin@acme.co.uk", "Jane Doe <jane@example.com>"],
)
def test_valid_user_agents(value):
    assert validate_user_agent(f"  {value}  ") == value
