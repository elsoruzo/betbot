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
        "help_scan": "/scan [all|categories] - find value + sure bets in normal leagues (top/pro/manual)",
        "help_events": "/events [all|categories] - list stored events with category and source",
        "help_add": "/add Home - Away | book | o1 oX o2  - add odds (2 numbers for 2-way sports)",
        "help_collect": "/collect [league] - download free historical results + closing odds",
        "help_top": "/top [all|categories] - ranked profitable bets (EV x confidence) in normal leagues",
        "help_deep": "/deep N - full regression/history/pattern report on bet N",
        "help_backtest": "/backtest - walk-forward test of the model against closing odds",
        "help_analyze": "/analyze N - LLM research on bet N from the last scan",
        "help_paper": "/paper N - paper-place bet N (stores model and market probability)",
        "help_bank": "/bank - paper bankroll",
        "help_stats": "/stats - ROI, calibration and closing-line value of paper bets",
        "help_verify": "/verify - model verification: predicted vs actual, Brier, ECE, CLV",
        "help_settle": "/settle ID win|lose|void [score] [closing odds] - settle a paper bet",
        "help_autosettle": "/autosettle - settle open paper bets from stored results",
        "help_llm": "/llm - list models, /llm NAME - switch",
        "help_predict": "/predict Home - Away - model probabilities from results.csv",
        "help_app": "/app - open the Mini App (charts live there)",
        "help_lang": "/lang ru|en - switch the bot language",
        "analysis_disclaimer": "Analysis tool, not financial advice. Paper trading only.",
        "webapp_open_error": "WEBAPP_URL must be a public https URL to open the Mini App.",
        "no_events": "No events stored. Use /add, or POST /api/events.",
        "no_scope_events": "No events in scope '{scope}' ({n} stored). Use /scan all or /events all for lower/youth/women leagues.",
        "scope_line": "League scope: {scope} — {shown} of {total} events analysed. Use /scan all for every league.",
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
        "help_scan": "/scan [all|категории] - найти ценность и sure bets в нормальных лигах (top/pro/manual)",
        "help_events": "/events [all|категории] - список событий с категорией и источником",
        "help_add": "/add Home - Away | book | o1 oX o2  - добавить коэффициенты (2 числа для 2-исходных)",
        "help_collect": "/collect [league] - скачать историю + закрывающие odds",
        "help_top": "/top [all|категории] - прибыльные ставки (EV x confidence) в нормальных лигах",
        "help_deep": "/deep N - подробный отчёт (регрессия/история/паттерны) по ставке N",
        "help_backtest": "/backtest - walk-forward тест модели по закрывающим коэффициентам",
        "help_analyze": "/analyze N - LLM-исследование по ставке N из последнего /scan",
        "help_paper": "/paper N - разместить бумажную ставку N (сохраняет вероятность модели и рынка)",
        "help_bank": "/bank - бумажный банкролл",
        "help_stats": "/stats - ROI, калибровка и CLV бумажных ставок",
        "help_verify": "/verify - проверка модели: прогноз против факта, Brier, ECE, CLV",
        "help_settle": "/settle ID win|lose|void [счёт] [закрывающий кэф] - рассчитать бумажную ставку",
        "help_autosettle": "/autosettle - автоматически рассчитать открытые ставки по сохранённым результатам",
        "help_llm": "/llm - список моделей, /llm NAME - переключить",
        "help_predict": "/predict Home - Away - вероятности модели из results.csv",
        "help_app": "/app - открыть Mini App (графики там)",
        "help_lang": "/lang ru|en - переключить язык бота",
        "analysis_disclaimer": "Инструмент анализа, не финсовет. Только paper trading.",
        "webapp_open_error": "WEBAPP_URL должен быть публичным https URL, чтобы открыть Mini App.",
        "no_events": "Нет сохранённых событий. Используйте /add или POST /api/events.",
        "no_scope_events": "Нет событий в выборке '{scope}' (всего сохранено: {n}). Используйте /scan all или /events all для низших/молодёжных/женских лиг.",
        "scope_line": "Лиги: {scope} — проанализировано {shown} из {total} событий. /scan all — все лиги.",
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
