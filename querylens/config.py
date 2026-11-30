"""Configuration primitives for QueryLens v4.

Everything is self-hosted and local-first. Secrets come from environment
variables (or Streamlit secrets) in production; the UI keeps them in session
state only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class ProviderKind(str, Enum):
    """Supported inference runtime. Ollama is the only production option."""

    OLLAMA = "ollama"


class Dialect(str, Enum):
    AUTO = "auto"
    ESQL = "esql"
    DSL = "dsl"


class ApprovalPolicy(str, Enum):
    ALWAYS = "always"
    RISKY_ONLY = "risky_only"
    NEVER = "never"


def default_db_path() -> Path:
    raw = os.getenv("QUERYLENS_DB_PATH", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".querylens" / "querylens.db"


@dataclass
class ProviderConfig:
    kind: ProviderKind = ProviderKind.OLLAMA
    base_url: str = "http://localhost:11434"
    model: str = ""
    timeout: int = 300
    temperature: float = 0.1

    @classmethod
    def from_env(cls) -> "ProviderConfig":
        return cls(
            kind=ProviderKind.OLLAMA,
            base_url=os.getenv("QUERYLENS_LLM_URL", "http://localhost:11434"),
            model=os.getenv("QUERYLENS_MODEL", ""),
            timeout=int(os.getenv("QUERYLENS_LLM_TIMEOUT", "300")),
            temperature=float(os.getenv("QUERYLENS_TEMPERATURE", "0.1")),
        )


@dataclass
class ESConfig:
    host: str = ""
    username: str = ""
    password: str = ""
    api_key: str = ""
    verify_tls: bool = True
    timeout: int = 60
    environment: str = "production"

    @property
    def is_configured(self) -> bool:
        return bool(self.host.strip())

    @classmethod
    def from_env(cls) -> "ESConfig":
        return cls(
            host=os.getenv("QUERYLENS_ES_HOST", ""),
            username=os.getenv("QUERYLENS_ES_USER", ""),
            password=os.getenv("QUERYLENS_ES_PASSWORD", ""),
            api_key=os.getenv("QUERYLENS_ES_API_KEY", ""),
            verify_tls=os.getenv("QUERYLENS_ES_VERIFY_TLS", "true").lower()
            not in {"0", "false", "no"},
            timeout=int(os.getenv("QUERYLENS_ES_TIMEOUT", "60")),
            environment=os.getenv("QUERYLENS_ENV", "production"),
        )


@dataclass
class AppConfig:
    provider: ProviderConfig = field(default_factory=ProviderConfig)
    es: ESConfig = field(default_factory=ESConfig)
    dialect: Dialect = Dialect.AUTO
    approval_policy: ApprovalPolicy = ApprovalPolicy.ALWAYS
    allow_production_auto_execute: bool = False
    max_evaluator_loops: int = 2
    db_path: Path = field(default_factory=default_db_path)

    @classmethod
    def from_env(cls) -> "AppConfig":
        return cls(
            provider=ProviderConfig.from_env(),
            es=ESConfig.from_env(),
            dialect=Dialect(os.getenv("QUERYLENS_DIALECT", "auto").lower()),
            approval_policy=ApprovalPolicy(
                os.getenv("QUERYLENS_APPROVAL_POLICY", "always").lower()
            ),
            allow_production_auto_execute=os.getenv(
                "QUERYLENS_ALLOW_PROD_AUTO", "false"
            ).lower()
            in {"1", "true", "yes"},
            max_evaluator_loops=int(os.getenv("QUERYLENS_MAX_EVALUATOR_LOOPS", "2")),
            db_path=default_db_path(),
        )
