"""Server-owned, versioned voice settings. Each ticket receives an immutable snapshot."""

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

Mode = Literal["duplex", "pipeline"]
ModelID = Annotated[
    str,
    Field(
        min_length=1,
        max_length=100,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*(/[a-zA-Z0-9][a-zA-Z0-9._-]*){0,3}$",
    ),
]


class Parameters(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, hide_input_in_errors=True
    )

    @field_validator("*", mode="before")
    @classmethod
    def no_credentials_in_model_fields(cls, value):
        if isinstance(value, str) and value.lower().startswith(("sk-", "bearer ")):
            raise ValueError("Do not paste a credential into a model field")
        return value


class Duplex(Parameters):
    model: str = Field(
        default="gpt-live-1.1",
        max_length=80,
        pattern=r"^gpt-live-[0-9][A-Za-z0-9._-]*$",
    )
    # Read older SQLite records and old admin clients without sending a
    # Responses model to LiveKit or persisting a dead setting on the next edit.
    backend: ModelID | None = Field(default=None, exclude=True, repr=False)
    voice: Literal["marin", "cedar", "beacon", "cinder", "stone", "vesper"] = "marin"


class Pipeline(Parameters):
    asr: ModelID = "FunAudioLLM/SenseVoiceSmall"
    llm: ModelID = "Qwen/Qwen3-8B"
    tts: ModelID = "FunAudioLLM/CosyVoice2-0.5B"
    voice: Literal[
        "anna", "claire", "bella", "diana", "alex", "benjamin", "charles", "david"
    ] = "claire"


class VoiceConfig(Parameters):
    enabled: bool
    mode: Mode
    duplex: Duplex
    pipeline: Pipeline


class Update(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    version: int = Field(ge=0)
    config: VoiceConfig
    # Omitted = keep. null = remove the stored override, falling back to the server environment.
    keys: dict[Mode, SecretStr | None] = Field(default_factory=dict)

    @field_validator("keys")
    @classmethod
    def valid_keys(cls, credentials):
        for secret in credentials.values():
            if secret is not None:
                check_key(secret.get_secret_value())
        return credentials


def check_key(key: str):
    if not (
        12 <= len(key) <= 512 and key.isascii() and key.isprintable() and " " not in key
    ):
        raise ValueError("Invalid voice API credential")


class StaleConfig(Exception):
    pass


class MissingKey(Exception):
    pass


class KeyUnavailable(Exception):
    pass


@dataclass(frozen=True, repr=False)
class CallConfig:
    config: VoiceConfig
    key: str
    version: int


class VoiceStore:
    """Single host SQLite, with optimistic concurrency across processes on that host."""

    def __init__(
        self,
        path: Path,
        initial: VoiceConfig,
        keys: dict[Mode, str],
        encryption_key: str,
    ):
        self.path = path
        self.initial = initial
        self.keys = keys
        self.box = Fernet(encryption_key.encode()) if encryption_key else None
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(self._open()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1),"
                " version INTEGER NOT NULL, config TEXT NOT NULL, duplex BLOB, pipeline BLOB)"
            )

    @classmethod
    def load(cls, duplex: Duplex, api_key: str):
        pipeline_key = os.getenv("VOICE_PIPELINE_API_KEY", "")
        if pipeline_key:
            check_key(pipeline_key)
        return cls(
            Path(os.getenv("VOICE_CONFIG_PATH") or "private/voice.sqlite3"),
            VoiceConfig(
                enabled=bool(api_key),
                mode="duplex",
                duplex=duplex,
                pipeline=Pipeline(),
            ),
            {"duplex": api_key, "pipeline": pipeline_key},
            os.getenv("VOICE_CONFIG_KEY", ""),
        )

    def _open(self):
        return sqlite3.connect(self.path, timeout=2)

    def _read(self, db):
        row = db.execute(
            "SELECT version, config, duplex, pipeline FROM settings WHERE id=1"
        ).fetchone()
        if not row:
            return 0, self.initial, {"duplex": None, "pipeline": None}
        return (
            row[0],
            VoiceConfig.model_validate_json(row[1]),
            {"duplex": row[2], "pipeline": row[3]},
        )

    def _key(self, mode: Mode, sealed) -> str:
        if not sealed[mode]:
            return self.keys[mode]
        if not self.box:
            raise KeyUnavailable
        try:
            # Bind each encrypted key to its destination, even if columns are swapped.
            provider, key = self.box.decrypt(sealed[mode]).decode().split(":", 1)
            if provider != mode:
                raise KeyUnavailable
            return key
        except (InvalidToken, ValueError):
            raise KeyUnavailable from None

    def snapshot(self) -> CallConfig | None:
        with closing(self._open()) as db:
            version, config, sealed = self._read(db)
        if not config.enabled:
            return None
        key = self._key(config.mode, sealed)
        return CallConfig(config, key, version) if key else None

    def _public(self, version, config, sealed):
        sources = {}
        for mode in self.keys:
            try:
                available = self._key(mode, sealed)
            except KeyUnavailable:
                sources[mode] = "locked"
            else:
                sources[mode] = (
                    "saved" if sealed[mode] else "environment" if available else "empty"
                )
        return {
            "version": version,
            "config": config.model_dump(),
            "sources": sources,
            "environment": {mode: bool(value) for mode, value in self.keys.items()},
            "can_store_keys": self.box is not None,
        }

    def public(self):
        with closing(self._open()) as db:
            return self._public(*self._read(db))

    def save(self, change: Update):
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            version, _, sealed = self._read(db)
            if change.version != version:
                raise StaleConfig
            for mode, secret in change.keys.items():
                if secret is None:
                    sealed[mode] = None
                elif self.box is None:
                    raise KeyUnavailable
                else:
                    sealed[mode] = self.box.encrypt(
                        (mode + ":" + secret.get_secret_value()).encode()
                    )
            config = change.config
            if config.enabled and not self._key(config.mode, sealed):
                raise MissingKey
            version += 1
            db.execute(
                "INSERT OR REPLACE INTO settings (id, version, config, duplex, pipeline) VALUES (1, ?, ?, ?, ?)",
                (
                    version,
                    config.model_dump_json(),
                    sealed["duplex"],
                    sealed["pipeline"],
                ),
            )
            return self._public(version, config, sealed)
