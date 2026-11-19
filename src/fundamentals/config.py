"""Settings loaded from the environment / `.env`.

Fails loudly: the SEC requires a declared User-Agent with a name and contact
email on every request, so the pipeline refuses to start without one.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_KEYS = {"SEC_USER_AGENT", "DATA_DIR", "ANTHROPIC_API_KEY"}
DEFAULT_ENV_FILES = (".env", "myenv.env")


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or malformed."""


@dataclass(frozen=True)
class Settings:
    sec_user_agent: str
    data_dir: Path
    anthropic_api_key: str | None = None


def validate_user_agent(value: str | None) -> str:
    """Return the cleaned User-Agent, or raise ConfigError.

    SEC fair access asks for "Company/Name contact@email": both a name and an
    email address must be present.
    """
    if value is None or not value.strip():
        raise ConfigError(
            "SEC_USER_AGENT is not set. Add it to .env, e.g. "
            'SEC_USER_AGENT="Jane Doe jane@example.com" (see .env.example).'
        )
    ua = value.strip()
    match = EMAIL_RE.search(ua)
    if match is None:
        raise ConfigError(
            f"SEC_USER_AGENT={ua!r} has no contact email address. SEC requires a name "
            'and email, e.g. "Jane Doe jane@example.com".'
        )
    name = (ua[: match.start()] + ua[match.end() :]).strip(" <>()-,;")
    if not name:
        raise ConfigError(
            f"SEC_USER_AGENT={ua!r} has an email but no name. SEC requires a name "
            'and email, e.g. "Jane Doe jane@example.com".'
        )
    return ua


def load_settings(env_file: str | Path | None = None) -> Settings:
    """Load settings from `env_file` (if it exists), overridden by real env vars.

    With no `env_file`, the first existing file in DEFAULT_ENV_FILES is used.
    """
    if env_file is None:
        env_file = next((p for p in DEFAULT_ENV_FILES if Path(p).is_file()), None)
    values: dict[str, str | None] = {}
    if env_file is not None and Path(env_file).is_file():
        values.update(dotenv_values(env_file))
    values.update({k: v for k, v in os.environ.items() if k in _KEYS})

    return Settings(
        sec_user_agent=validate_user_agent(values.get("SEC_USER_AGENT")),
        data_dir=Path(values.get("DATA_DIR") or "data"),
        anthropic_api_key=values.get("ANTHROPIC_API_KEY") or None,
    )
