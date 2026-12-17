from __future__ import annotations


def lang_from_telegram(update: dict) -> str:
    m = update.get("message") or {}
    from_ = m.get("from") or {}
    lc = (from_.get("language_code") or "").lower()
    if lc.startswith("ru"):
        return "ru"
    return "en"


def t(lang: str, key: str, **kw) -> str:
    lang = "ru" if lang == "ru" else "en"
    db = MESSAGES[lang]
    s = db.get(key) or MESSAGES["en"].get(key) or key
    if kw:
        for k, v in kw.items():
            s = s.replace("{" + k + "}", str(v))
    return s


MESSAGES = {
    "en": {
        "not_authorised": "Not authorised.",
        "help_header": "Commands",
        "help_scan": "/scan - find value + sure bets",
        "help_events": "/events - list stored events",
        "help_add": "/add Home - Away | book | o1 oX o2  - add odds (2 numbers for 2-way sports)",
        "help_collect": "/collect [league] - download free historical results + closing odds",
        "help_top": "/top - ranked most probable profitable bets (EV x confidence)",
        "help_deep": "/deep N - full regression/history/pattern report on bet N",
        "help_backtest": "/backtest - walk-forward test of the model against closing odds",
        "help_analyze": "/analyze N - LLM research on bet N from the last scan",
        "help_paper": "/paper N - paper-place bet N",
        "help_bank": "/bank - paper bankroll",
        "help_stats": "/stats - ROI, win rate, drawdown",
        "help_settle": "/settle ID win|lose|void",
        "help_llm": "/llm - list models, /llm NAME - switch",
        "help_predict": "/predict Home - Away - model probabilities from results.csv",
        "help_app": "/app - open the Mini App (charts live there)",
        "help_lang": "/lang ru|en - switch the bot language",
        "analysis_disclaimer": "Analysis tool, not financial advice. Paper trading only.",
        "webapp_open_error": "WEBAPP_URL must be a public https URL to open the Mini App.",
        "no_events": "No events stored. Use /add, or POST /api/events.",
        "cmd_locked": "Locked.",
        "internal_error": "Internal error, see logs.",
        "usage_add": "Usage: /add Zenit - Spartak | fonbet | 2.4 3.3 3.1",
        "usage_predict": "Usage: /predict Zenit - Spartak",
        "no_results_csv": "No results.csv or team not in it. Add results (home,away,hg,ag).",
        "scan_first_analyze": "Run /scan first, then /analyze N.",
        "reprice_failed": "Could not re-price that event.",
        "outcome_disappeared": "Outcome disappeared from the market.",
        "scan_first_paper": "Run /scan first, then /paper N.",
        "paper_placed": "Paper bet placed",
        "analysis_failed": "Analysis failed",
        "llm_error": "LLM error",
        "not_authorised": "Not authorised.",
    },
    "ru": {
        "not_authorised": "Не авторизован.",
        "help_header": "Команды",
        "help_scan": "/scan - найти ценность и sure bets",
        "help_events": "/events - список сохранённых событий",
        "help_add": "/add Home - Away | book | o1 oX o2  - добавить коэффициенты (2 числа для 2-исходных)",
        "help_collect": "/collect [league] - скачать историю + закрывающие odds",
        "help_top": "/top - ранжирование самых вероятных прибыльных ставок (EV x confidence)",
        "help_deep": "/deep N - подробный отчёт (регрессия/история/паттерны) по ставке N",
        "help_backtest": "/backtest - walk-forward тест модели по закрывающим коэффициентам",
        "help_analyze": "/analyze N - LLM-исследование по ставке N из последнего /scan",
        "help_paper": "/paper N - разместить бумажную ставку N",
        "help_bank": "/bank - бумажный банкролл",
        "help_stats": "/stats - ROI, win rate, просадка",
        "help_settle": "/settle ID win|lose|void",
        "help_llm": "/llm - список моделей, /llm NAME - переключить",
        "help_predict": "/predict Home - Away - вероятности модели из results.csv",
        "help_app": "/app - открыть Mini App (графики там)",
        "help_lang": "/lang ru|en - переключить язык бота",
        "analysis_disclaimer": "Инструмент анализа, не финсовет. Только paper trading.",
        "webapp_open_error": "WEBAPP_URL должен быть публичным https URL, чтобы открыть Mini App.",
        "no_events": "Нет сохранённых событий. Используйте /add или POST /api/events.",
        "cmd_locked": "Заблокировано.",
        "internal_error": "Внутренняя ошибка, see logs.",
        "usage_add": "Использование: /add Zenit - Spartak | fonbet | 2.4 3.3 3.1",
        "usage_predict": "Использование: /predict Zenit - Spartak",
        "no_results_csv": "Нет results.csv или команда не найдена. Добавьте результаты (home,away,hg,ag).",
        "scan_first_analyze": "Сначала выполните /scan, затем /analyze N.",
        "reprice_failed": "Не удалось переоценить это событие.",
        "outcome_disappeared": "Исход исчез с рынка.",
        "scan_first_paper": "Сначала выполните /scan, затем /paper N.",
        "paper_placed": "Бумажная ставка размещена",
        "analysis_failed": "Ошибка анализа",
        "llm_error": "Ошибка LLM",
        "not_authorised": "Не авторизован.",
    },
}
