from betbot import public_url as pu


def test_static_mode_env_wins_and_file_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(pu, "URL_FILE", tmp_path / "public_url.txt")
    monkeypatch.delenv("BETBOT_DYNAMIC_URL", raising=False)
    monkeypatch.setenv("WEBAPP_URL", "https://env.example/")
    pu.write_public_url("https://file.example/")
    assert pu.read_public_url("https://default.example") == "https://env.example"


def test_dynamic_mode_file_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(pu, "URL_FILE", tmp_path / "public_url.txt")
    monkeypatch.setenv("BETBOT_DYNAMIC_URL", "1")
    monkeypatch.setenv("WEBAPP_URL", "https://stale.example")
    pu.write_public_url("https://fresh.example/")
    assert pu.read_public_url("https://default.example") == "https://fresh.example"


def test_dynamic_mode_falls_back_to_env_then_default(tmp_path, monkeypatch):
    monkeypatch.setattr(pu, "URL_FILE", tmp_path / "public_url.txt")
    monkeypatch.setenv("BETBOT_DYNAMIC_URL", "true")
    monkeypatch.setenv("WEBAPP_URL", "https://env.example")
    assert pu.read_public_url("https://default.example") == "https://env.example"
    monkeypatch.delenv("WEBAPP_URL")
    assert pu.read_public_url("https://default.example") == "https://default.example"


def test_stable_webapp_url_wins_for_telegram_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(pu, "URL_FILE", tmp_path / "public_url.txt")
    monkeypatch.setenv("BETBOT_DYNAMIC_URL", "1")
    monkeypatch.delenv("STABLE_WEBAPP_URL", raising=False)
    pu.write_public_url("https://tunnel.example")
    assert pu.stable_webapp_url("https://env.example") == "https://tunnel.example"
    monkeypatch.setenv("STABLE_WEBAPP_URL", "https://pages.example/app/")
    assert pu.stable_webapp_url("https://env.example") == "https://pages.example/app"
    monkeypatch.setenv("STABLE_WEBAPP_URL", "http://insecure.example")
    assert pu.stable_webapp_url("https://env.example") == "https://tunnel.example"


def test_vercel_platform_url_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(pu, "URL_FILE", tmp_path / "public_url.txt")
    for name in ("BETBOT_DYNAMIC_URL", "WEBAPP_URL", "PUBLIC_URL", "RENDER_EXTERNAL_URL",
                 "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "betbot-elsoruzo.vercel.app")
    assert pu.read_public_url() == "https://betbot-elsoruzo.vercel.app"


def test_non_https_values_are_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(pu, "URL_FILE", tmp_path / "public_url.txt")
    monkeypatch.setenv("BETBOT_DYNAMIC_URL", "1")
    monkeypatch.delenv("WEBAPP_URL", raising=False)
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    pu.URL_FILE.write_text("http://plain.example\n", encoding="utf-8")
    assert pu.read_public_url() == ""
    pu.write_public_url("https://ok.example/")
    assert pu.read_public_url() == "https://ok.example"
