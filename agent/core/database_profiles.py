from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


AGENT_DIR = Path(__file__).resolve().parents[1]
DATABASES_DIR = AGENT_DIR / "databases"
DEFAULT_DATABASE = os.getenv("SQL_AGENT_DATABASE", "rede_saude_publica")
ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")


@dataclass(frozen=True)
class DatabaseProfile:
    name: str
    description: str
    dbms: str
    connection: dict[str, Any]
    default_schema: str
    metadata_dir: Path
    prompt_context: str
    statement_timeout: str
    client_encoding: str
    output_subdir: str
    profile_dir: Path
    setup_sql_path: Path | None
    question_set_path: Path | None


def _read_text(path: Path | None) -> str:
    if path is None or not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def _resolve_optional_path(base_dir: Path, relative_path: str | None) -> Path | None:
    if not relative_path:
        return None
    return (base_dir / relative_path).resolve()


def _expand_env_string(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        default = match.group(2)
        return os.getenv(name, default if default is not None else "")

    return ENV_PATTERN.sub(replace, value)


def _expand_env_values(value: Any) -> Any:
    if isinstance(value, str):
        return _expand_env_string(value)
    if isinstance(value, dict):
        return {key: _expand_env_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand_env_values(item) for item in value]
    return value


def available_database_names() -> list[str]:
    if not DATABASES_DIR.exists():
        return []

    names: list[str] = []
    for profile_path in sorted(DATABASES_DIR.glob("*/profile.yaml")):
        names.append(profile_path.parent.name)
    return names


def load_database_profile(name: str = DEFAULT_DATABASE) -> DatabaseProfile:
    profile_path = DATABASES_DIR / name / "profile.yaml"
    if not profile_path.exists():
        available = ", ".join(available_database_names()) or "(none found)"
        raise ValueError(f"Unknown database profile '{name}'. Available databases: {available}")

    raw = _expand_env_values(yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {})
    profile_dir = profile_path.parent

    metadata_dir = (profile_dir / raw.get("metadata_dir", "metadata")).resolve()
    prompt_context_path = _resolve_optional_path(profile_dir, raw.get("prompt_context_path"))
    setup_sql_path = _resolve_optional_path(profile_dir, raw.get("setup_sql_path"))
    question_set_path = _resolve_optional_path(profile_dir, raw.get("question_set_path"))

    return DatabaseProfile(
        name=raw.get("name", name),
        description=raw.get("description", ""),
        dbms=raw.get("dbms", "postgres"),
        connection=raw.get("connection", {}),
        default_schema=raw.get("default_schema", "public"),
        metadata_dir=metadata_dir,
        prompt_context=_read_text(prompt_context_path),
        statement_timeout=raw.get("statement_timeout", "120s"),
        client_encoding=raw.get("client_encoding", "utf-8"),
        output_subdir=raw.get("output_subdir", name),
        profile_dir=profile_dir,
        setup_sql_path=setup_sql_path,
        question_set_path=question_set_path,
    )
