"""Settings, all from environment variables (systemd: Environment= and EnvironmentFile=)."""

import os
from dataclasses import dataclass
from pathlib import Path


def _req(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is not set")
    return value


def _decision(model: str) -> bool:
    # As llm.decision_model (llm imports this module).
    return "decision" in model.lower()


def _shadow() -> tuple[tuple[str, str, str], ...]:
    """LLM_SHADOW_MODELS: "model[@effort] ..." (effort "none": don't send it;
    no @: the main one). LLM_SHADOW_KEYS: their API keys in the same order,
    one per model so each shows on its own in the gateway's usage; missing
    ones use LLM_API_KEY. Decision models always use DECISION_API_KEY."""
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
    # The gateway's (OpenAI-compatible), Anthropic's for Claude models, and
    # the decisions endpoint's (OpenRouter's) for decision models; each
    # needed only if some model goes there.
    llm_api_key: str
    anthropic_api_key: str
    decision_api_key: str

    # The actor's numeric Telegram id: the bot's owner.
    owner_id: int

    # LLM: a Claude model ("claude-...") through Anthropic's API, any other
    # through this OpenAI-compatible endpoint.
    llm_base_url: str
    # Decision models (a name with "decision" in it) go to its DECISION_PATH:
    # OpenRouter's /decisions, Haimaker's /systemone. With the gateway's own
    # base URL they use the gateway's key (LLM_API_KEY), else DECISION_API_KEY.
    decision_base_url: str
    llm_model: str
    # Sent as `reasoning_effort` (Claude: the effort); empty = don't send it
    # (Claude: no thinking).
    llm_reasoning_effort: str
    # Models tried alongside on every post, for comparison only: their
    # verdicts are logged, never acted on. (model, reasoning effort, API key)
    llm_shadow: tuple[tuple[str, str, str], ...]
    # Asked instead when the main model is out of order (Anthropic's credits
    # spent, an outage); empty: none. Several, space-separated: a chain.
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
    decision_path: str = "/decisions"
    # A short check of each post for everyone, before the full ones (gate.py):
    # "on"; "log": only log what it would skip; "": none.
    gate: str = ""
    # The Mini App (worker/): its public https address, and the unix socket
    # its requests come to (web.py). Empty: profiles are texts in the chat.
    webapp_url: str = ""
    webapp_socket: str = ""

    @classmethod
    def from_env(cls) -> "Config":
        # systemd StateDirectory=; ./state for a local run.
        state = os.environ.get("STATE_DIRECTORY") or "state"
        model = os.environ.get("LLM_MODEL", "meta/muse-spark-1.3-contributor").strip()
        shadow = _shadow()
        fallback = " ".join(os.environ.get("LLM_FALLBACK_MODEL", "").replace(",", " ").split())
        apply_token = os.environ.get("APPLY_BOT_TOKEN", "").strip()
        apply_model = os.environ.get("APPLY_LLM_MODEL", "").strip()
        if any(_decision(m) for m in fallback.split()):
            raise SystemExit("LLM_FALLBACK_MODEL can't be a decision model: it writes the texts a decision model can't")
        if apply_token and _decision(apply_model or model):
            raise SystemExit("APPLY_LLM_MODEL must be a model that writes text, not a decision model")
        if _decision(model) and not fallback:
            raise SystemExit("a decision model as LLM_MODEL needs LLM_FALLBACK_MODEL: a model that writes "
                             "answers for it in an outage and writes texts")
        gate = os.environ.get("GATE", "").strip().lower()
        if gate not in ("", "log", "on"):
            raise SystemExit("GATE must be on, log or empty")
        if gate and not _decision(model):
            raise SystemExit("GATE needs a decision model as LLM_MODEL")
        main = (model, *fallback.split(), *([apply_model] if apply_token and apply_model else []))
        every = (*main, *(s[0] for s in shadow))
        claude = [m for m in every if m.startswith("claude-")]
        decision = [m for m in every if _decision(m)]
        other = [m for m in (*main, *(s[0] for s in shadow if not s[2]))
                 if not m.startswith("claude-") and not _decision(m)]
        llm_base_url = os.environ.get("LLM_BASE_URL", "https://api.haimaker.ai/v1").strip()
        decision_base_url = os.environ.get("DECISION_BASE_URL", "https://openrouter.ai/api/v1").strip()
        on_gateway = decision_base_url.rstrip("/") == llm_base_url.rstrip("/")
        return cls(
            api_id=int(_req("TG_API_ID")),
            api_hash=_req("TG_API_HASH"),
            bot_token=_req("BOT_TOKEN"),
            llm_api_key=_req("LLM_API_KEY") if other else os.environ.get("LLM_API_KEY", "").strip(),
            anthropic_api_key=_req("ANTHROPIC_API_KEY") if claude else "",
            decision_api_key=(("" if not decision else _req("LLM_API_KEY") if on_gateway
                               else _req("DECISION_API_KEY"))),
            owner_id=int(_req("OWNER_ID")),
            llm_base_url=llm_base_url,
            decision_base_url=decision_base_url,
            llm_model=model,
            llm_reasoning_effort=os.environ.get("LLM_REASONING_EFFORT", "max").strip(),
            llm_shadow=shadow,
            llm_fallback_model=fallback,
            apply_bot_token=apply_token,
            apply_llm_api_key=os.environ.get("APPLY_LLM_API_KEY", "").strip(),
            apply_llm_model=apply_model,
            state_dir=Path(state),
            admin_ids=frozenset(int(x) for x in os.environ.get("ADMIN_IDS", "").replace(",", " ").split()),
            webapp_url=os.environ.get("WEBAPP_URL", "").strip().rstrip("/"),
            webapp_socket=os.environ.get("WEBAPP_SOCKET", "").strip(),
            decision_path="/" + os.environ.get("DECISION_PATH", "/decisions").strip().strip("/"),
            gate=gate,
        )
