import shutil
from pathlib import Path

import pytest

from betbot.bot import Bot
from betbot.config import Config
from betbot.ledger import Ledger
from betbot.store import Store


@pytest.fixture()
def bot(tmp_path):
    cfg = Config()
    cfg.store_path = str(tmp_path / "events.db")
    cfg.db_path = str(tmp_path / "ledger.db")
    cfg.llm_profiles = str(tmp_path / "missing.json")
    example = Path(__file__).resolve().parents[1] / "results.example.csv"
    shutil.copyfile(example, tmp_path / "results.csv")
    cfg.results_csv = str(tmp_path / "results.csv")
    cfg.tg_allowed = []
    cfg.webapp_url = "https://example.sslip.io"
    cfg.target_books = ["fonbet", "winline"]
    store = Store(cfg.store_path)
    ledger = Ledger(cfg.db_path, 1000)
    b = Bot(cfg, store, ledger)
    b.sent = []
    b.api = lambda method, **kw: b.sent.append((method, kw)) or {}
    return b


def text_of(bot):
    return "\n".join(kw.get("text", "") for m, kw in bot.sent if m == "sendMessage")


def test_add_then_scan(bot):
    bot.handle({"message": {"text": "/add Zenit - Spartak | fonbet | 2.40 3.30 3.10",
                            "chat": {"id": 7}, "from": {"id": 1}}})
    bot.handle({"message": {"text": "/add Zenit - Spartak | winline | 2.55 3.40 3.00",
                            "chat": {"id": 7}, "from": {"id": 1}}})
    bot.sent.clear()
    bot.handle({"message": {"text": "/scan", "chat": {"id": 7}, "from": {"id": 1}}})
    out = text_of(bot)
    assert "Zenit - Spartak" in out
    assert "Bundle MC" in out or "SURE BET" in out


def test_stats_and_app_button(bot):
    bot.handle({"message": {"text": "/stats", "chat": {"id": 7}, "from": {"id": 1}}})
    assert "ROI" in text_of(bot)
    bot.sent.clear()
    bot.handle({"message": {"text": "/app", "chat": {"id": 7}, "from": {"id": 1}}})
    kinds = [m for m, _ in bot.sent]
    assert "sendMessage" in kinds
    assert bot.sent[0][1]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"].startswith("https")


def test_paper_settle_verify_flow(bot):
    for book, odds in (("fonbet", "2.40 3.30 3.10"), ("winline", "2.55 3.40 3.00")):
        bot.handle({"message": {"text": f"/add Zenit - Spartak | {book} | {odds}",
                                "chat": {"id": 7}, "from": {"id": 1}}})
    bot.handle({"message": {"text": "/scan", "chat": {"id": 7}, "from": {"id": 1}}})
    bot.sent.clear()
    bot.handle({"message": {"text": "/paper 1", "chat": {"id": 7}, "from": {"id": 1}}})
    assert "Paper bet #1" in text_of(bot)
    row = bot.ledger.get(1)
    assert row["event_id"] == "zenit-spartak" and row["home"] == "Zenit"
    bot.sent.clear()
    bot.handle({"message": {"text": "/settle 1 win 2:1 1.90",
                            "chat": {"id": 7}, "from": {"id": 1}}})
    assert "Settled #1" in text_of(bot)
    row = bot.ledger.get(1)
    assert row["score"] == "2:1" and row["odds_close"] == 1.90
    assert row["clv"] == pytest.approx(row["odds"] / 1.90 - 1)
    bot.sent.clear()
    bot.handle({"message": {"text": "/verify", "chat": {"id": 7}, "from": {"id": 1}}})
    out = text_of(bot)
    assert "Model verification: 1 resolved" in out and "CLV" in out
    bot.sent.clear()
    bot.handle({"message": {"text": "/autosettle", "chat": {"id": 7}, "from": {"id": 1}}})
    assert "No open paper bets" in text_of(bot)


def test_unauthorised_user_is_ignored(bot):
    bot.cfg.tg_allowed = [42]
    bot.handle({"message": {"text": "/scan", "chat": {"id": 7}, "from": {"id": 1}}})
    assert "Not authorised" in text_of(bot)


def test_lang_override_beats_telegram_language(bot):
    bot.handle({"message": {"text": "/lang ru", "chat": {"id": 7},
                            "from": {"id": 1, "language_code": "en"}}})
    assert "русский" in text_of(bot)
    bot.sent.clear()
    bot.handle({"message": {"text": "/start", "chat": {"id": 7},
                            "from": {"id": 1, "language_code": "en"}}})
    assert "анализ вероятностей" in text_of(bot)
    bot.sent.clear()
    bot.handle({"message": {"text": "/lang en", "chat": {"id": 7},
                            "from": {"id": 1, "language_code": "ru"}}})
    assert "English" in text_of(bot)
    bot.sent.clear()
    bot.handle({"message": {"text": "/start", "chat": {"id": 7},
                            "from": {"id": 1, "language_code": "ru"}}})
    assert "probability analysis" in text_of(bot)
    # another user without /lang falls back to Telegram language_code
    bot.sent.clear()
    bot.handle({"message": {"text": "/start", "chat": {"id": 8},
                            "from": {"id": 2, "language_code": "ru"}}})
    assert "анализ вероятностей" in text_of(bot)


def test_scan_scope_and_events_taxonomy(bot):
    from betbot.odds import Event
    bot.store.upsert(Event("w1", "football", "Терсера", "A", "B", "2026-12-18T12:00:00Z",
                           {"winline": {"home": 2.0, "draw": 3.2, "away": 3.6}},
                           source="winline", country="Испания"))
    bot.handle({"message": {"text": "/scan", "chat": {"id": 7}, "from": {"id": 1}}})
    out = text_of(bot)
    assert "No events in scope 'normal' (1 stored)" in out

    bot.sent.clear()
    bot.handle({"message": {"text": "/scan all", "chat": {"id": 7}, "from": {"id": 1}}})
    out = text_of(bot)
    assert "A - B" in out or "No value" in out
    assert "League scope" not in out

    bot.handle({"message": {"text": "/add Zenit - Spartak | fonbet | 2.40 3.30 3.10",
                            "chat": {"id": 7}, "from": {"id": 1}}})
    bot.handle({"message": {"text": "/add Zenit - Spartak | winline | 2.55 3.40 3.00",
                            "chat": {"id": 7}, "from": {"id": 1}}})
    bot.sent.clear()
    bot.handle({"message": {"text": "/scan", "chat": {"id": 7}, "from": {"id": 1}}})
    out = text_of(bot)
    assert "Zenit - Spartak" in out
    assert "League scope: normal" in out and "1 of 2 events" in out

    bot.sent.clear()
    bot.handle({"message": {"text": "/events", "chat": {"id": 7}, "from": {"id": 1}}})
    out = text_of(bot)
    assert "A - B" in out and "Терсера" in out and "Испания" in out
    assert "Lower divisions" in out and "Winline" in out
    assert "Zenit - Spartak" in out and "Manual entries" in out and "Manual entry" in out

    bot.sent.clear()
    bot.handle({"message": {"text": "/events lower", "chat": {"id": 7}, "from": {"id": 1}}})
    out = text_of(bot)
    assert "A - B" in out and "Zenit - Spartak" not in out

    bot.sent.clear()
    bot.handle({"message": {"text": "/events top", "chat": {"id": 7}, "from": {"id": 1}}})
    out = text_of(bot)
    assert "No events in scope 'top'" in out
