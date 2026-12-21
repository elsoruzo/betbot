"""Telegram bot. Long polling by default, so it works from any VM without a public URL;
webhook mode is supported by app.py when WEBAPP_URL is set.
"""
from __future__ import annotations

import logging
import threading
import time
import traceback

import httpx

from .config import Config
from .engine import analyze_event, load_strengths, predict_football, scan
from .ledger import Ledger
from .llm import LLM, LLMError, load_profiles, news, research, tilt_from_research
from .store import Store
from . import analysis as deep
from . import datacollect
from . import leagues

from .i18n import lang_from_telegram, t
from .public_url import stable_webapp_url


def build_help(lang: str) -> str:
    return "\n".join([
        t(lang, "help_header"),
        t(lang, "help_scan"),
        t(lang, "help_events"),
        t(lang, "help_add"),
        t(lang, "help_collect"),
        t(lang, "help_top"),
        t(lang, "help_deep"),
        t(lang, "help_backtest"),
        t(lang, "help_analyze"),
        t(lang, "help_paper"),
        t(lang, "help_bank"),
        t(lang, "help_stats"),
        t(lang, "help_settle"),
        t(lang, "help_llm"),
        t(lang, "help_predict"),
        t(lang, "help_app"),
        t(lang, "help_lang"),
        t(lang, "analysis_disclaimer"),
    ])


def build_commands(lang: str) -> list:
    return [
        {"command": "scan", "description": t(lang, "help_scan")},
        {"command": "events", "description": t(lang, "help_events")},
        {"command": "add", "description": t(lang, "help_add")},
        {"command": "collect", "description": t(lang, "help_collect")},
        {"command": "top", "description": t(lang, "help_top")},
        {"command": "deep", "description": t(lang, "help_deep")},
        {"command": "backtest", "description": t(lang, "help_backtest")},
        {"command": "stats", "description": t(lang, "help_stats")},
        {"command": "llm", "description": t(lang, "help_llm")},
        {"command": "app", "description": t(lang, "help_app")},
    ]


class Bot:
    def __init__(self, cfg: Config, store: Store, ledger: Ledger):
        self.cfg = cfg
        self.store = store
        self.ledger = ledger
        self.url = f"https://api.telegram.org/bot{cfg.tg_token}/"
        self.profiles = load_profiles(cfg.llm_profiles)
        self.llm_name = cfg.llm_default or next(iter(self.profiles), "")
        self.last = {"bets": [], "analyses": []}
        self.stop_event = threading.Event()
        self._last_lang = "en"
        self._langs: dict = {}  # per-chat override set by /lang

    # ---- transport ------------------------------------------------------
    def api(self, method: str, **kw) -> dict:
        # The request URL contains the bot token: keep httpx from logging it,
        # even if the host runtime turned INFO logging back on.
        for _name in ("httpx", "httpcore", "httpx2", "httpcore2"):
            _logger = logging.getLogger(_name)
            _logger.setLevel(logging.WARNING)
            _logger.propagate = False
            _logger.disabled = True
        try:
            return httpx.post(self.url + method, json=kw, timeout=70).json()
        except Exception as ex:  # noqa: BLE001
            # Do not print the raw exception: it can contain the bot URL/token.
            print(f"[bot] {method}: {type(ex).__name__}", flush=True)
            return {}

    def say(self, chat, text, keyboard=None):
        for i in range(0, len(text), 3900):
            body = {"chat_id": chat, "text": text[i:i + 3900], "disable_web_page_preview": True}
            if keyboard and i == 0:
                body["reply_markup"] = keyboard
            self.api("sendMessage", **body)

    def llm(self):
        profile = self.profiles.get(self.llm_name)
        return LLM(profile) if profile else None

    def app_keyboard(self, lang: str = "en"):
        url = stable_webapp_url(self.cfg.webapp_url or getattr(self.cfg, "public_url", ""))
        if not url.startswith("https://"):
            return None
        label = "Открыть BetBot" if lang == "ru" else "Open BetBot"
        return {"inline_keyboard": [[{"text": label, "web_app": {"url": url}}]]}

    # ---- commands -------------------------------------------------------
    def _lang(self, chat):
        if chat in self._langs:
            return self._langs[chat]
        return getattr(self, "_last_lang", "en")

    @staticmethod
    def _greet_text(lang: str) -> str:
        return ("BetBot: анализ вероятностей и бумажные ставки."
                if lang == "ru" else "BetBot: probability analysis and paper trading.")

    def c_start(self, chat, arg):
        lang = self._lang(chat)
        self.say(chat, self._greet_text(lang) + "\n\n" + build_help(lang), self.app_keyboard(lang))

    def c_lang(self, chat, arg):
        lang = "ru" if (arg or "").lower().startswith("ru") else "en"
        self._langs[chat] = lang
        self._last_lang = lang
        self.say(chat, ("Язык установлен: русский." if lang == "ru" else "Language set: English.") + "\n\n" + build_help(lang), self.app_keyboard(lang))

    c_help = c_start  # /help shows the same localized help.

    def c_app(self, chat, arg):
        lang = self._lang(chat)
        kb = self.app_keyboard(lang)
        if not kb:
            return self.say(chat, t(lang, "webapp_open_error"))
        self.say(chat, ("Tap to open:" if lang != "ru" else "Нажмите, чтобы открыть:"), kb)

    def c_scan(self, chat, arg):
        lang = self._langs.get(chat) or self._last_lang
        all_events = self.store.events()
        if not all_events:
            return self.say(chat, t(lang, "no_events"))
        scope = (arg or "").strip() or "normal"
        events = leagues.filter_events(all_events, scope=scope)
        if not events:
            return self.say(chat, t(lang, "no_scope_events", scope=scope, n=len(all_events)))
        res = scan(self.cfg, events)
        self.last = res
        out = []
        for a in res["arbs"]:
            legs = ", ".join(f"{k}@{o} {b} ({s:.0%})" for k, b, o, s in a["arb"]["legs"])
            out.append(f"SURE BET {a['event'].label}: +{a['arb']['profit_pct']:.2f}%\n{legs}\n"
                       "(verify live odds; limits and line moves kill most of these)")
        for i, r in enumerate(res["bets"], 1):
            out.append(f"{i}. {r['event'].label} -> {r['outcome']} @ {r['odds']} ({r['book']})\n"
                       f"   p={r['p']:.1%} (market {r['market_p']:.1%}) EV={r['ev']:+.1%} "
                       f"stake={r['stake']}")
        if res["sim"]:
            s = res["sim"]
            out.append(f"Bundle MC (my probabilities assumed true): P(profit)={s['p_profit']:.0%}, "
                       f"mean={s['mean_pnl']:+.1f}, 5th pct={s['p5']:+.1f}, worst={s['worst']:+.1f}. "
                       "Not 100%.")
        if len(events) != len(all_events):
            out.append(t(lang, "scope_line", scope=scope, shown=len(events), total=len(all_events)))
        self.say(chat, "\n".join(out) or f"No value in {len(res['analyses'])} events.")

    def c_events(self, chat, arg):
        lang = self._langs.get(chat) or self._last_lang
        all_events = self.store.events()
        if not all_events:
            return self.say(chat, t(lang, "no_events"))
        scope = (arg or "").strip() or "all"
        events = leagues.filter_events(all_events, scope=scope)
        if not events:
            return self.say(chat, t(lang, "no_scope_events", scope=scope, n=len(all_events)))
        lines = []
        for ev in events[:25]:
            tax = leagues.event_taxonomy(ev)
            cat = tax["category_name_ru"] if lang == "ru" else tax["category_name_en"]
            prices = " | ".join(
                f"{b}: " + "/".join(f"{o.get(k):.2f}" for k in ("home", "draw", "away") if o.get(k))
                for b, o in ev.books.items())
            where = ev.league or ev.sport
            if ev.country:
                where += f", {ev.country}"
            lines.append(f"[{cat} · {tax['source_name']}] {ev.label} ({where})\n  {prices or 'no odds'}")
        more = len(events) - 25
        self.say(chat, "\n".join(lines) + (f"\n... and {more} more" if more > 0 else ""))

    def c_collect(self, chat, arg):
        league = (arg.strip().split() or ["E0"])[0]
        fd = league in datacollect.FOOTBALL_DATA_LEAGUES
        source = "football-data" if fd else "openligadb" if league in datacollect.OPENLIGADB_LEAGUES else "football-data"
        seasons = ["2627", "2526"] if fd else [2026, 2025]
        self.say(chat, f"Collecting {league} ({source}, {', '.join(map(str, seasons))}). "
                       "This can take up to a minute.")
        try:
            res = datacollect.collect(self.store, source, [league], seasons, timeout=40)
        except Exception as ex:  # noqa: BLE001
            return self.say(chat, f"Collect failed: {type(ex).__name__}: {ex}")
        msg = (f"Stored {res['added']} new results (total {res['stored_total']}). "
               f"Fetched {res['fetched']} rows from {source}.")
        if res["errors"]:
            msg += "\nErrors:\n" + "\n".join("- " + e for e in res["errors"][:4])
        msg += "\nNow /top or /deep N. Available football-data leagues: " + \
               ", ".join(datacollect.FOOTBALL_DATA_LEAGUES)
        self.say(chat, msg)

    def _history(self):
        prepared = deep.prepare(self.store.results())
        bt = (deep.backtest(self.store.results(), prepared_rows=prepared["rows"],
                            w_market=self.cfg.w_market)
              if len(prepared["rows"]) >= 150 else {"available": False})
        return prepared, bt

    def c_top(self, chat, arg):
        prepared, bt = self._history()
        if len(prepared["rows"]) < 80:
            return self.say(chat,
                              ("Not enough history yet. Run /collect E0 (or import a CSV), then /top again." if self._last_lang != "ru"
                               else "Недостаточно истории. Запустите /collect E0 (или импортируйте CSV), а затем /top снова."))
        scope = (arg or "").strip() or "normal"
        res = deep.rank_events(self.store, self.cfg, prepared, limit=5, backtest_result=bt,
                               scope=scope)
        lines = [res["conclusions"][1] if res["picks"] else res["conclusions"][0]]
        for i, p in enumerate(res["picks"], 1):
            lines.append(f"{i}. {p['event']['home']} - {p['event']['away']}: "
                         f"{p['outcome']} @ {p['odds']:.2f} ({p['book']})\n"
                         f"   p={p['p']:.1%} market={p['market_p']:.1%} EV={p['ev']:+.1%} "
                         f"stake={p['stake']:.2f} ({p['confidence_label']})")
        if not res["picks"]:
            lines.append("No positive-EV price right now. Check /events and add fresher odds." 
                          if self._last_lang != "ru" else
                          "Сейчас нет цен по positive-EV. Проверьте /events и добавьте более свежие odds.")
        if bt.get("available"):
            lines.append(f"Backtest: {bt['bets']} bets, ROI {bt['roi']:+.1%} "
                         f"(95% CI {bt['roi_ci'][0]:+.0%}..{bt['roi_ci'][1]:+.0%}), "
                         f"{bt['matches']} matches.")
        self.say(chat, "\n".join(lines))

    def c_deep(self, chat, arg):
        if not self.last.get("bets"):
            self.c_scan(chat, "")
            if not self.last.get("bets"):
                return
        try:
            r = self.last["bets"][int(arg) - 1]
        except (ValueError, IndexError):
            return self.say(chat, ("Usage: /deep N, after /scan." if self._last_lang != "ru"
                                      else "Использование: /deep N, после /scan."))
        prepared, bt = self._history()
        try:
            report = deep.analyse_event(self.store, self.cfg, r["event"], prepared,
                                        deep.fit_models(prepared["rows"]), bt)
        except Exception as ex:  # noqa: BLE001
            return self.say(chat, f"Analysis failed: {type(ex).__name__}: {ex}")
        lines = report["conclusions"][:4]
        t = report.get("technical") or {}
        if t.get("available"):
            moves = ", ".join(f"{k} {v['drift_pct']:+.1f}%" for k, v in t["outcomes"].items())
            lines.append("Odds movement: " + moves)
        if report.get("patterns"):
            top = [p for p in report["patterns"] if p["verdict"] != "noise"][:3]
            if top:
                lines.append("Patterns: " + "; ".join(
                    f"{p['team']} {p['name']} {p['hits']}/{p['n']} z={p['z']:.1f}" for p in top))
        if bt.get("available"):
            lines.append(f"Model vs market Brier skill: {bt['skill_brier']:+.3f} "
                         f"({'beats' if bt['skill_brier'] > 0 else 'does not beat'} the closing line).")
        lines.append("Charts: open the Mini App (/app) → Analysis.")
        self.say(chat, "\n".join(lines))

    def c_backtest(self, chat, arg):
        prepared, bt = self._history()
        if not bt.get("available"):
            return self.say(chat,
                             ("Backtest needs 150+ matches with closing odds. "
                              "Run /collect E0 (football-data includes closing prices)." if self._last_lang != "ru"
                              else "Для backtest нужно 150+ матчей с закрывающими odds. "
                                   "Запустите /collect E0 (football-data включает closing prices)."))
        lines = [f"Walk-forward: {bt['matches']} matches, {bt['bets']} flat-stake bets",
                 f"ROI {bt['roi']:+.1%} (95% CI {bt['roi_ci'][0]:+.1%}..{bt['roi_ci'][1]:+.1%}), "
                 f"hit rate {bt['hit_rate']:.1%}, avg edge {bt['avg_edge']:+.1%}",
                 f"Brier {bt['brier']:.4f} vs market {bt['market_brier']:.4f} "
                 f"(skill {bt['skill_brier']:+.3f})",
                 f"Log-loss {bt['logloss']:.4f} vs market {bt['market_logloss']:.4f}"]
        for k, v in bt.get("by_outcome", {}).items():
            lines.append(f"  {k}: {v['n']} bets, ROI {v['roi']:+.1%}, hit {v['hit']:.1%}")
        lines.append("Positive skill is unusual. If the interval spans zero, the edge is not proven.")
        self.say(chat, "\n".join(lines))

    def c_analyze(self, chat, arg):
        try:
            r = self.last["bets"][int(arg) - 1]
        except (ValueError, IndexError):
            return self.say(chat, t(self._last_lang, "scan_first_analyze"))
        llm = self.llm()
        if not llm:
            return self.say(chat,
                             ("No LLM profile configured (see profiles.json)." if self._last_lang != "ru"
                              else "Не настроен LLM профиль (см. profiles.json)."))
        ev = r["event"]
        analysis = next((a for a in self.last["analyses"] if a["event"].id == ev.id), None)
        if not analysis:
            return self.say(chat,
                             ("That event is no longer in the last scan; run /scan again." if self._last_lang != "ru"
                              else "Это событие больше не в последнем /scan; выполните /scan ещё раз."))
        market = {x["outcome"]: x["market_p"] for x in analysis["rows"]}
        ctx = news(f"{ev.home} {ev.away}", locale=self.cfg.news_locale) if self.cfg.news_enabled else ""
        try:
            res = research(llm, ev, ctx, market)
        except LLMError as ex:
            return self.say(chat, f"LLM error: {ex}")
        a = analyze_event(ev, self.cfg, load_strengths(self.cfg), tilt_from_research(res))
        if not a:
            return self.say(chat, t(self._last_lang, "reprice_failed"))
        row = next((x for x in a["rows"] if x["outcome"] == r["outcome"]), None)
        if not row:
            return self.say(chat, t(self._last_lang, "outcome_disappeared"))
        notes = "\n".join("- " + n for n in res["notes"]) or "- (no notes)"
        self.say(chat, f"LLM ({self.llm_name}) confidence {res['confidence']:.0%}\n{notes}\n"
                       f"Re-priced: p={row['p']:.1%} (was {r['p']:.1%}), EV={row['ev']:+.1%}\n"
                       "Tilt capped at +/-0.15 log-odds; the model only saw the headlines above.")

    def c_paper(self, chat, arg):
        try:
            r = self.last["bets"][int(arg) - 1]
        except (ValueError, IndexError):
            return self.say(chat, t(self._last_lang, "scan_first_paper"))
        ev = r["event"]
        bid = self.ledger.place(
            ev.label, r["outcome"], r["book"], r["odds"], r["stake"], r["p"],
            event_id=ev.id, league=ev.league, sport=ev.sport, home=ev.home, away=ev.away,
            event_start=ev.start, market_p=r.get("market_p"), model_p=r.get("model_p"))
        mp = r.get("market_p")
        mp_txt = f" (market {mp:.1%})" if mp is not None else ""
        self.say(chat, f"Paper bet #{bid}: {ev.label} {r['outcome']} @ {r['odds']} "
                       f"stake {r['stake']}\n"
                       f"p={r['p']:.1%}{mp_txt}; "
                       f"settle with /settle {bid} win|lose|void, or /autosettle after /collect.")

    def c_bank(self, chat, arg):
        b = self.ledger.bankroll()
        self.say(chat, f"Balance {b['balance']:.2f} | in play {b['in_play']:.2f} | free {b['free']:.2f}")

    def c_stats(self, chat, arg):
        s = self.ledger.stats()
        v = s.get("verification") or {}
        lines = [f"Settled {s['settled']} (open {s['open']}) | win rate {s['win_rate']:.0%} | "
                 f"staked {s['staked']:.2f} | PnL {s['pnl']:+.2f} | ROI {s['roi']:+.1%} | "
                 f"max drawdown {s['max_drawdown']:.2f}"]
        if v.get("mean_p") is not None and v.get("n"):
            lines.append(f"Model expected {v['mean_p']:.1%} win rate vs actual {v['hit_rate']:.1%} "
                         f"(expected wins {v['expected_wins']:.1f} of {v['n']})")
        if v.get("roi_ci") and v.get("n"):
            lines.append(f"ROI 95% CI {v['roi_ci'][0]:+.1%}..{v['roi_ci'][1]:+.1%}")
        if v.get("brier") is not None:
            mk = v.get("market") or {}
            lines.append(f"Brier {v['brier']:.4f}" +
                         (f" vs market {mk['brier']:.4f}" if mk.get("brier") is not None else "") +
                         f" | log-loss {v['logloss']:.4f} | ECE {v['ece']:.3f}")
        if v.get("clv"):
            c = v["clv"]
            lines.append(f"CLV {c['mean_clv']:+.2%} over {c['n']} bets, "
                         f"beat close {c['beat_close_rate']:.0%}")
        for note in (v.get("assessment") or {}).get("notes", [])[:4]:
            lines.append("• " + note)
        self.say(chat, "\n".join(lines))

    def c_verify(self, chat, arg):
        v = self.ledger.verification()
        a = v.get("assessment") or {}
        lines = [f"Model verification: {v['n']} resolved bets"
                 + (f" (+{v['voids']} void)" if v.get("voids") else ""),
                 f"Level: {a.get('level', 'unknown')} | calibration: {a.get('calibration', 'unknown')}"
                 f" | ROI: {a.get('roi', 'unknown')}"]
        if v.get("mean_p") is not None and v.get("n"):
            lines.append(f"Predicted win rate {v['mean_p']:.1%} vs actual {v['hit_rate']:.1%}; "
                         f"expected wins {v['expected_wins']:.1f} of {v['n']}")
        lines.append(f"PnL {v['pnl']:+.2f} on {v['staked']:.2f} staked | ROI {v['roi']:+.1%} "
                     f"(95% CI {v['roi_ci'][0]:+.1%}..{v['roi_ci'][1]:+.1%})")
        if v.get("expected_pnl") is not None:
            lines.append(f"Expected PnL {v['expected_pnl']:+.2f} vs actual {v['pnl']:+.2f}")
        if v.get("brier") is not None:
            lines.append(f"Brier {v['brier']:.4f} (skill vs base {v['brier_skill']:+.3f}), "
                         f"log-loss {v['logloss']:.4f}, ECE {v['ece']:.3f}")
        if v.get("market"):
            lines.append(f"Market: Brier {v['market']['brier']:.4f}, "
                         f"log-loss {v['market']['logloss']:.4f}, ECE {v['market']['ece']:.3f}")
        if v.get("clv"):
            c = v["clv"]
            lines.append(f"CLV {c['mean_clv']:+.2%} avg, median {c['median_clv']:+.2%}, "
                         f"beat close {c['beat_close_rate']:.0%} ({c['n']} bets)")
        for k, item in (v.get("by_outcome") or {}).items():
            lines.append(f"  {k}: {item['n']} bets, hit {item['hit_rate']:.0%} "
                         f"vs p {item.get('mean_p', 0):.0%}, ROI {item['roi']:+.1%}")
        for note in a.get("notes", []):
            lines.append("• " + note)
        self.say(chat, "\n".join(lines))

    def c_autosettle(self, chat, arg):
        settled = self.ledger.auto_settle(self.store)
        if not settled:
            return self.say(chat, "No open paper bets matched stored results.")
        lines = [f"Settled {len(settled)} paper bet(s):"]
        for s in settled[:12]:
            clv = f", CLV {s['clv']:+.2%}" if s.get("clv") is not None else ""
            lines.append(f"#{s['id']} {s['event']} {s['outcome']} {s['result']} "
                         f"{s.get('score') or ''} PnL {s['pnl']:+.2f}{clv}")
        if len(settled) > 12:
            lines.append(f"... and {len(settled) - 12} more")
        lines.append("Run /verify for calibration and closing-line value.")
        self.say(chat, "\n".join(lines))

    def c_settle(self, chat, arg):
        try:
            parts = arg.split()
            if len(parts) < 2:
                raise ValueError
            i, result = int(parts[0]), parts[1].lower()
            score = None
            odds_close = None
            for token in parts[2:]:
                if score is None and (":" in token or "-" in token) and any(ch.isdigit() for ch in token):
                    score = token
                else:
                    val = float(token.replace(",", "."))
                    if val > 1:
                        odds_close = val
            pnl = self.ledger.settle(i, result, score=score, odds_close=odds_close, source="manual")
            self.say(chat, f"Settled #{i}: {pnl:+.2f}" if pnl is not None
                     else "Unknown or already settled bet.")
        except Exception:  # noqa: BLE001
            self.say(chat,
                      ("Usage: /settle ID win|lose|void [score] [closing odds]" if self._last_lang != "ru"
                       else "Использование: /settle ID win|lose|void [счёт] [закрывающий кэф]"))

    def c_llm(self, chat, arg):
        if arg in self.profiles:
            self.llm_name = arg
        names = ", ".join(f"{n} ({self.profiles[n].get('model', '?')})" for n in self.profiles) or "none"
        self.say(chat, f"Active: {self.llm_name or 'none'}\nAvailable: {names}")

    def c_add(self, chat, arg):
        try:
            teams, book, odds = [x.strip() for x in arg.split("|")]
            home, away = [x.strip() for x in teams.split(" - ")]
            o = [float(x.replace(",", ".")) for x in odds.split()]
            row = {"event_id": f"{home}-{away}".lower().replace(" ", "_"),
                   "sport": "manual", "league": "manual", "home": home, "away": away,
                   "bookmaker": book.lower()}
            if len(o) == 3:
                row.update(o_home=o[0], o_draw=o[1], o_away=o[2])
            elif len(o) == 2:
                row.update(o_home=o[0], o_away=o[1])
            else:
                raise ValueError
            from .odds import Event
            self.store.upsert(Event(row["event_id"], row["sport"], row["league"], home, away, "",
                                    {row["bookmaker"]: {k.replace("o_", ""): v
                                     for k, v in row.items() if k.startswith("o_")}},
                                    source="manual"))
            self.say(chat,
                      ("Added. Add the same match for 2+ bookmakers, ideally a sharp reference too, "
                       "then /scan." if self._last_lang != "ru"
                       else "Добавлено. Добавьте тот же матч для 2+ букмекеров (лучше чтобы один был «sharp»), "
                            "и затем /scan."))
        except Exception:  # noqa: BLE001
            self.say(chat, t(self._last_lang, "usage_add"))

    def c_predict(self, chat, arg):
        try:
            home, away = [x.strip() for x in arg.split(" - ")]
        except ValueError:
            return self.say(chat, t(self._last_lang, "usage_predict"))
        p = predict_football(self.cfg, home, away)
        if not p:
            return self.say(chat, t(self._last_lang, "no_results_csv"))
        probs = p["probabilities"]
        self.say(chat, f"{home} - {away}\n"
                       f"xG {p['expected_goals']['home']:.2f} : {p['expected_goals']['away']:.2f}\n"
                       f"home {probs['home']:.1%} | draw {probs['draw']:.1%} | away {probs['away']:.1%}\n"
                       f"fair odds {p['fair_odds']['home']:.2f} / {p['fair_odds']['draw']:.2f} / "
                       f"{p['fair_odds']['away']:.2f}")

    # ---- loop -----------------------------------------------------------
    def handle(self, update: dict) -> None:
        m = update.get("message") or {}
        text = m.get("text") or ""
        chat = (m.get("chat") or {}).get("id")
        if not text.startswith("/") or chat is None:
            return
        sender = (m.get("from") or {}).get("id")
        print(f"[bot] {sender} chat={chat}: {text[:60]}")
        if self.cfg.tg_allowed and sender not in self.cfg.tg_allowed:
            return self.say(chat, "Not authorised / Не авторизован.")
        cmd, _, arg = text.partition(" ")
        name = cmd[1:].split("@")[0]
        # Priority: per-chat /lang override, else Telegram language_code.
        lang = self._langs.get(chat) or (lang_from_telegram(update) if isinstance(update, dict) else "en")
        if lang not in ("ru", "en"):
            lang = "en"
        self._last_lang = lang
        fn = getattr(self, "c_" + name, None)
        if fn:
            try:
                fn(chat, arg.strip())
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                self.say(chat, "Internal error / Внутренняя ошибка, see logs.")

    def configure(self) -> None:
        # Telegram UI descriptions are not per-user; we push English+RU-friendly text.
        # Users still get real localization in message bodies.
        self.api("setMyCommands", commands=[
            {"command": "scan", "description": "scan (RU/EN)"},
            {"command": "events", "description": "events (RU/EN)"},
            {"command": "add", "description": "add odds (RU/EN)"},
            {"command": "collect", "description": "collect (RU/EN)"},
            {"command": "top", "description": "top (RU/EN)"},
            {"command": "deep", "description": "deep (RU/EN)"},
            {"command": "backtest", "description": "backtest (RU/EN)"},
            {"command": "stats", "description": "stats (RU/EN)"},
            {"command": "verify", "description": "model verification (RU/EN)"},
            {"command": "autosettle", "description": "auto-settle open bets (RU/EN)"},
            {"command": "llm", "description": "llm (RU/EN)"},
            {"command": "app", "description": "open app (RU/EN)"},
            {"command": "lang", "description": "language / язык"},
        ])
        kb = self.app_keyboard()
        if kb:
            url = stable_webapp_url(self.cfg.webapp_url or getattr(self.cfg, "public_url", ""))
            self.api("setChatMenuButton", menu_button={
                "type": "web_app", "text": "BetBot", "web_app": {"url": url}})

    def run(self) -> None:
        print("bot polling; Ctrl+C to stop")
        self.configure()
        offset = None
        while not self.stop_event.is_set():
            try:
                data = self.api("getUpdates", offset=offset, timeout=50)
                for u in data.get("result", []):
                    offset = u["update_id"] + 1
                    self.handle(u)
            except Exception as ex:  # noqa: BLE001
                print("poll error:", ex)
                time.sleep(5)

    def stop(self) -> None:
        self.stop_event.set()


def start_thread(cfg: Config, store: Store, ledger: Ledger) -> tuple:
    bot = Bot(cfg, store, ledger)
    thread = threading.Thread(target=bot.run, name="telegram-bot", daemon=True)
    thread.start()
    return bot, thread
