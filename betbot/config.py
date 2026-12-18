"""Configuration, loaded from environment variables and an optional .env file."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _load_dotenv(path: str = ".env") -> None:
    """Minimal .env loader: KEY=value, # comments, optional quotes. Never overrides real env."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key, value)


_load_dotenv(os.getenv("ENV_FILE", ".env"))


def _list(name: str, default: str = "") -> list:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


def _ids(name: str) -> list:
    out = []
    for x in _list(name):
        try:
            out.append(int(x))
        except ValueError:
            pass
    return out


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _url_env(name: str) -> str:
    """Read a URL from the environment, adding https:// to bare hosts."""
    value = (os.getenv(name) or "").strip().rstrip("/")
    if not value:
        return ""
    return value if value.startswith(("http://", "https://")) else f"https://{value}"


def platform_url() -> str:
    """Stable public URL provided by the hosting platform (Render / Vercel)."""
    for name in ("RENDER_EXTERNAL_URL", "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
        value = _url_env(name)
        if value:
            return value
    return ""


@dataclass
class Config:
    # --- books and data -------------------------------------------------
    # bookmakers you would actually bet at (names as they appear in your odds data)
    target_books: list = field(default_factory=lambda: [b.lower() for b in _list(
        "TARGET_BOOKS", "fonbet,winline,betboom,ligastavok,olimp")])
    odds_csv: str = os.getenv("ODDS_CSV", "sample_odds.csv")
    store_path: str = os.getenv("STORE_PATH", "events.db")
    results_csv: str = os.getenv("RESULTS_CSV", "results.csv")  # home,away,hg,ag
    db_path: str = os.getenv("DB_PATH", "ledger.db")

    # --- external odds sources -----------------------------------------
    odds_api_key: str = os.getenv("ODDS_API_KEY", "")
    odds_regions: str = os.getenv("ODDS_REGIONS", "eu,uk")
    sport_keys: list = field(default_factory=lambda: _list("SPORT_KEYS", "soccer_epl"))
    feeds: list = field(default_factory=lambda: _list("FEEDS", "fonbet"))
    feed_timeout: float = _float("FEED_TIMEOUT", 12.0)

    # --- staking and filters -------------------------------------------
    start_bankroll: float = _float("BANKROLL", 1000.0)
    min_edge: float = _float("MIN_EDGE", 0.03)
    max_odds: float = _float("MAX_ODDS", 8.0)
    max_disagreement: float = _float("MAX_DISAGREEMENT", 0.12)
    w_market: float = _float("W_MARKET", 0.7)
    kelly_mult: float = _float("KELLY_MULT", 0.25)
    max_per_bet: float = _float("MAX_PER_BET", 0.03)
    max_total: float = _float("MAX_TOTAL", 0.15)
    sim_n: int = _int("SIM_N", 20000)
    seed_sample: bool = _bool("SEED_SAMPLE", False)

    # --- LLM research ---------------------------------------------------
    llm_profiles: str = os.getenv("LLM_PROFILES", "profiles.json")
    llm_default: str = os.getenv("LLM_PROFILE", "")
    news_enabled: bool = _bool("NEWS_ENABLED", True)
    news_locale: str = os.getenv("NEWS_LOCALE", "en")

    # --- Telegram -------------------------------------------------------
    tg_token: str = os.getenv("TELEGRAM_TOKEN", "")
    tg_allowed: list = field(default_factory=lambda: _ids("TELEGRAM_ALLOWED_IDS"))
    bot_mode: str = os.getenv("BOT_MODE", "polling").lower()  # polling | webhook | off
    tg_setup_on_start: bool = _bool("BETBOT_TELEGRAM_SETUP", True)
    webapp_url: str = os.getenv("WEBAPP_URL", "") or platform_url()
    webhook_secret: str = os.getenv("WEBHOOK_SECRET", "")

    # --- app / security -------------------------------------------------
    public_url: str = os.getenv("PUBLIC_URL", "") or os.getenv("WEBAPP_URL", "") or platform_url()
    app_password: str = os.getenv("APP_PASSWORD", "")
    api_token: str = os.getenv("API_TOKEN", "")

    # --- server ---------------------------------------------------------
    host: str = os.getenv("HOST", "127.0.0.1")
    port: int = _int("PORT", 8000)
    cors_origins: list = field(default_factory=lambda: _list("CORS_ORIGINS"))

    @property
    def webapp_base(self) -> str:
        """Public https base URL, or a local fallback for development."""
        base = (self.webapp_url or self.public_url).rstrip("/")
        return base or f"http://127.0.0.1:{self.port}"

    @property
    def auth_required(self) -> bool:
        return bool(self.app_password or self.api_token)

    def book_names(self) -> list:
        return list(dict.fromkeys(self.target_books))
