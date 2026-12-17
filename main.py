"""CLI entry point.

    python main.py scan      # one-off analysis of ODDS_CSV (or The Odds API)
    python main.py predict "Zenit" "Spartak"
    python main.py bot       # Telegram bot only
    python main.py api       # API + Mini App + bot in one process
"""
import sys

from betbot.config import Config
from betbot.engine import load_strengths, predict_football, result_payload, scan
from betbot.ledger import Ledger
from betbot.odds import load_events
from betbot.store import Store


def show(payload):
    for a in payload["arbs"]:
        legs = ", ".join(f"{x['outcome']}@{x['odds']} {x['book']} ({x['share']:.0%})"
                         for x in a["arb"]["legs"])
        print(f"SURE BET {a['event']['label']}: +{a['arb']['profit_pct']:.2f}%  {legs}")
    for i, r in enumerate(payload["bets"], 1):
        print(f"{i}. {r['event']} -> {r['outcome']} @ {r['odds']} ({r['book']})  "
              f"p={r['p']:.1%} market={r['market_p']:.1%} EV={r['ev']:+.1%} stake={r['stake']}")
    if payload["sim"]:
        s = payload["sim"]
        print(f"bundle sim: P(profit)={s['p_profit']:.0%} mean={s['mean_pnl']:+.1f} "
              f"p5={s['p5']:+.1f} worst={s['worst']:+.1f}")
    if not (payload["arbs"] or payload["bets"]):
        print(f"nothing found in {len(payload['analyses'])} events")


def main():
    cfg = Config()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "scan"
    if cmd == "bot":
        from betbot.bot import Bot
        if not cfg.tg_token:
            sys.exit("Set TELEGRAM_TOKEN")
        Bot(cfg, Store(cfg.store_path), Ledger(cfg.db_path, cfg.start_bankroll)).run()
    elif cmd == "api":
        import uvicorn
        uvicorn.run("app:app", host=cfg.host, port=cfg.port)
    elif cmd == "predict":
        if len(sys.argv) < 4:
            sys.exit('Usage: python main.py predict "Home" "Away"')
        res = predict_football(cfg, sys.argv[2], sys.argv[3], load_strengths(cfg))
        print(res or "no results.csv, or team not found")
    else:
        show(result_payload(scan(cfg, load_events(cfg)), cfg))


if __name__ == "__main__":
    main()
