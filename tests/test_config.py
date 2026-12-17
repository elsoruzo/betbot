from betbot import config as cfgmod


def _clear(monkeypatch):
    for name in ("WEBAPP_URL", "PUBLIC_URL", "RENDER_EXTERNAL_URL",
                 "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
        monkeypatch.delenv(name, raising=False)


def test_platform_url_vercel_adds_https(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "betbot-elsoruzo.vercel.app")
    assert cfgmod.platform_url() == "https://betbot-elsoruzo.vercel.app"


def test_platform_url_render_wins_over_vercel(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "betbot-elsoruzo.vercel.app")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://betbot.onrender.com")
    assert cfgmod.platform_url() == "https://betbot.onrender.com"
