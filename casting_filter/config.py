"""Settings, all from environment variables (systemd: Environment= and EnvironmentFile=)."""

import os
from dataclasses import dataclass
from pathlib import Path


def _req(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is not set")
    return value


def _shadow() -> tuple[tuple[str, str, str], ...]:
    """LLM_SHADOW_MODELS: "model[@effort] ..." (effort "none": don't send it;
    no @: the main one). LLM_SHADOW_KEYS: their API keys in the same order,
    one per model so each shows on its own in the gateway's usage; missing
    ones use LLM_API_KEY."""
    models = os.environ.get("LLM_SHADOW_MODELS", "").replace(",", " ").split()
    keys = os.environ.get("LLM_SHADOW_KEYS", "").replace(",", " ").split()
    main_effort = os.environ.get("LLM_REASONING_EFFORT", "max").strip()
    out = []
    for i, item in enumerate(models):
        model, _, effort = item.partition("@")
        if not model:
            continue
        effort = main_effort if not effort else "" if effort.lower() == "none" else effort
        out.append((model, effort, keys[i] if i < len(keys) else os.environ.get("LLM_API_KEY", "").strip()))
    return tuple(out)


@dataclass(frozen=True)
class Config:
    # Secrets (EnvironmentFile).
    api_id: int
    api_hash: str
    bot_token: str
    # The gateway's (OpenAI-compatible), and Anthropic's for Claude models;
    # each needed only if some model goes there.
    llm_api_key: str
    anthropic_api_key: str

    # The actor's numeric Telegram id: the bot's owner.
    owner_id: int

    # LLM: a Claude model ("claude-...") through Anthropic's API, any other
    # through this OpenAI-compatible endpoint.
    llm_base_url: str
    llm_model: str
    # Sent as `reasoning_effort` (Claude: the effort); empty = don't send it
    # (Claude: no thinking).
    llm_reasoning_effort: str
    # Models tried alongside on every post, for comparison only: their
    # verdicts are logged, never acted on. (model, reasoning effort, API key)
    llm_shadow: tuple[tuple[str, str, str], ...]
    # Asked instead when the main model is out of order (Anthropic's credits
    # spent, an outage); empty: none.
    llm_fallback_model: str
    # The application bot's token (@BotFather); empty: no application bot.
    apply_bot_token: str
    # Its own LLM API key, so the gateway's usage keeps the filter's cost
    # apart; empty: LLM_API_KEY.
    apply_llm_api_key: str
    # Its model: few requests and the text matters, so maybe a stronger one;
    # empty: the main model. Its fallback is LLM_FALLBACK_MODEL.
    apply_llm_model: str

    state_dir: Path

    # ADMIN_IDS: numeric Telegram ids of people who may change the list of
    # chats, set on the server (the owner can make invited users admins
    # too, with /admin). They get no castings unless invited.
    admin_ids: frozenset[int] = frozenset()

    @classmethod
    def from_env(cls) -> "Config":
        # systemd StateDirectory=; ./state for a local run.
        state = os.environ.get("STATE_DIRECTORY") or "state"
        model = os.environ.get("LLM_MODEL", "meta/muse-spark-1.3-contributor").strip()
        shadow = _shadow()
        fallback = os.environ.get("LLM_FALLBACK_MODEL", "").strip()
        apply_token = os.environ.get("APPLY_BOT_TOKEN", "").strip()
        apply_model = os.environ.get("APPLY_LLM_MODEL", "").strip()
        main = (model, *([fallback] if fallback else []), *([apply_model] if apply_token and apply_model else []))
        claude = [m for m in (*main, *(s[0] for s in shadow)) if m.startswith("claude-")]
        other = [m for m in (*main, *(s[0] for s in shadow if not s[2])) if not m.startswith("claude-")]
        return cls(
            api_id=int(_req("TG_API_ID")),
            api_hash=_req("TG_API_HASH"),
            bot_token=_req("BOT_TOKEN"),
            llm_api_key=_req("LLM_API_KEY") if other else os.environ.get("LLM_API_KEY", "").strip(),
            anthropic_api_key=_req("ANTHROPIC_API_KEY") if claude else "",
            owner_id=int(_req("OWNER_ID")),
            llm_base_url=os.environ.get("LLM_BASE_URL", "https://api.haimaker.ai/v1"),
            llm_model=model,
            llm_reasoning_effort=os.environ.get("LLM_REASONING_EFFORT", "max").strip(),
            llm_shadow=shadow,
            llm_fallback_model=fallback,
            apply_bot_token=apply_token,
            apply_llm_api_key=os.environ.get("APPLY_LLM_API_KEY", "").strip(),
            apply_llm_model=apply_model,
            state_dir=Path(state),
            admin_ids=frozenset(int(x) for x in os.environ.get("ADMIN_IDS", "").replace(",", " ").split()),
        )
