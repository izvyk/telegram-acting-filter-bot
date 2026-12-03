"""Settings, all from environment variables (systemd: Environment= and EnvironmentFile=)."""

import os
from dataclasses import dataclass
from pathlib import Path


def _req(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is not set")
    return value


@dataclass(frozen=True)
class Config:
    # Secrets (EnvironmentFile).
    api_id: int
    api_hash: str
    bot_token: str
    llm_api_key: str

    # The actor's numeric Telegram id: the only one the bot talks to.
    owner_id: int
    folder: str

    # LLM: any OpenAI-compatible endpoint.
    llm_base_url: str
    llm_model: str
    # Sent as `reasoning_effort`; empty = don't send it.
    llm_reasoning_effort: str

    state_dir: Path

    @classmethod
    def from_env(cls) -> "Config":
        # systemd StateDirectory=; ./state for a local run.
        state = os.environ.get("STATE_DIRECTORY") or "state"
        return cls(
            api_id=int(_req("TG_API_ID")),
            api_hash=_req("TG_API_HASH"),
            bot_token=_req("BOT_TOKEN"),
            llm_api_key=_req("LLM_API_KEY"),
            owner_id=int(_req("OWNER_ID")),
            folder=os.environ.get("TG_FOLDER", "Кастинги"),
            llm_base_url=os.environ.get("LLM_BASE_URL", "https://api.haimaker.ai/v1"),
            llm_model=os.environ.get("LLM_MODEL", "meta/muse-spark-1.3-contributor"),
            llm_reasoning_effort=os.environ.get("LLM_REASONING_EFFORT", "max").strip(),
            state_dir=Path(state),
        )
