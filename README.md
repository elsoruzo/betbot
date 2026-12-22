# BetBot — one app: API, probability engine, Telegram bot and Mini App

Betting treated as a math problem: price the market, remove the bookmaker margin, compare
with your own model, size with fractional Kelly, simulate the bundle, and paper-trade it
until the numbers prove an edge.

**It cannot guarantee profit.** Spreading bets lowers variance, not the vig. A bundle is
only +EV if each bet is +EV. The Monte Carlo output shows this honestly.

```
FastAPI  ──  /api/*            JSON API + OpenAPI docs
   │
   ├── webapp/index.html      Telegram Mini App (no build step)
   ├── Telegram bot           long polling or webhook
   ├── SQLite                 events/odds store + paper ledger
   ├── mathx/models           devig (power/Shin), Dixon-Coles, Elo, Kelly, arbitrage, MC
   └── LLM layer              any OpenAI-compatible endpoint + Anthropic
```

## Quick start (Windows / Linux)

```bash
cd betbot_app
python -m venv .venv
.venv\Scripts\activate          # Linux: source .venv/bin/activate
pip install -r requirements.txt

copy .env.example .env          # Linux: cp
copy profiles.example.json profiles.json
copy results.example.csv results.csv   # replace with real historical results

# dev with fake sample odds, API on http://127.0.0.1:8000
set SEED_SAMPLE=1 && python main.py api
```

Open `http://127.0.0.1:8000` for the Mini App, `http://127.0.0.1:8000/docs` for the API.
A one-shot CLI scan also works: `python main.py scan`.

## Telegram

1. **@BotFather** → `/newbot` → copy the token into `TELEGRAM_TOKEN`.
2. Get your numeric id from **@userinfobot** → `TELEGRAM_ALLOWED_IDS=123456789`.
3. Set `BOT_MODE=polling` and run `python main.py bot`, or leave it in `main.py api`
   (the API process starts the bot thread).

Commands: `/scan`, `/events`, `/add Home - Away | fonbet | 2.40 3.30 3.10`, `/top`,
`/deep N`, `/backtest`, `/collect E0`, `/analyze N`, `/paper N`, `/bank`, `/stats`,
`/verify`, `/autosettle`, `/settle ID win|lose|void [score] [closing odds]`, `/llm`,
`/predict`, `/app`.

The Mini App and webhook mode need **https**. Long polling does not, which is why it is
the default: a home PC behind NAT works fine.

## Deploy to Oracle Cloud (Always Free)

**1. Create the VM.** Oracle Console → Compute → Instances → Create.
- Image: **Ubuntu 24.04** (or 22.04)
- Shape: **VM.Standard.A1.Flex** (Ampere ARM, Always Free: up to 4 OCPU / 24 GB)
- Add your SSH public key, download the private key.

**2. Open the ports.** Networking → VCN → Security Lists → Default → Add Ingress Rules:
`0.0.0.0/0` → TCP **80** and TCP **443**. (Port 22 is already open.)

**3. Ship and run.** From this folder on your PC:

```powershell
.\deploy\push.ps1 -VmIp 123.45.67.89 -Key C:\Users\you\.ssh\oracle.key
```

or manually:

```bash
scp -i oracle.key -r betbot_app ubuntu@123.45.67.89:/tmp/
ssh -i oracle.key ubuntu@123.45.67.89
cd /tmp/betbot_app && bash deploy/oracle.sh
```

The script installs Docker, fixes Oracle's iptables rules, derives a free
`<public-ip>.sslip.io` hostname, generates `APP_PASSWORD`, gets a Let's Encrypt
certificate through Caddy, and starts everything. It prints the URL and password.

**4. Finish in the console.**
- Put `TELEGRAM_TOKEN` and `TELEGRAM_ALLOWED_IDS` in `/opt/betbot/.env`, then
  `sudo docker compose -f /opt/betbot/docker-compose.yml up -d`.
- @BotFather → your bot → **Bot Settings → Menu Button** → paste `https://<ip>.sslip.io`.
- Optional: switch `BOT_MODE=webhook` (the app registers the webhook on startup; requires
  the https URL, which you now have).

No domain is required. `sslip.io` resolves `1.2.3.4.sslip.io` to `1.2.3.4`, and Caddy
gets a real certificate for it. If you have a domain, point an A record at the VM and set
`DOMAIN=` in `.env`.

## Deploy to Vercel Hobby + private snapshot repo (free, no card)

Vercel Hobby runs the FastAPI app as a serverless Python function with no credit
card. Because the function filesystem (`/tmp`) is ephemeral, SQLite is snapshotted
as `betbot-data.zip` and restored on cold start. Two backends are supported:

* **Private GitHub repository (preferred)** — `GITHUB_DATA_REPO`, `GITHUB_DATA_TOKEN`.
  Commits through the Contents API normally finish in 1–3 s, so mutating requests
  stay fast.
* **Private Hugging Face Dataset (fallback)** — `HF_DATA_REPO`, `HF_TOKEN`. Hugging
  Face throttles dataset commits to roughly one per 30 s after a short burst, which
  can make writes waiting on the upload take ~25–30 s. It is used only when the
  GitHub variables are not set.

1. **Data repo.** Create a private GitHub repository (e.g. `user/betbot-data`) and a
   token that can read/write its contents (`GITHUB_DATA_REPO`, `GITHUB_DATA_TOKEN`).
   Alternatively create a private Dataset and fine-grained token with read+write
   access (`HF_DATA_REPO`, `HF_TOKEN`). An existing local `events.db` / `ledger.db`
   is uploaded as `betbot-data.zip` on first backup.
2. **Project.** Link and deploy from this folder:

   ```powershell
   npx vercel@latest link --yes --scope <team> --project betbot
   npx vercel@latest deploy --prod --yes
   ```

   `vercel.json` sets `maxDuration: 300` and excludes tests, deploy scripts, Docker
   files and README from the function bundle. `.vercelignore` keeps `.env*`, local
   databases and caches out of the upload.
3. **Environment variables** (Production):

   | Variable | Value / purpose |
   |---|---|
   | `BOT_MODE` | `webhook` |
   | `TELEGRAM_TOKEN`, `TELEGRAM_ALLOWED_IDS`, `WEBHOOK_SECRET` | bot auth and webhook validation |
   | `BETBOT_DYNAMIC_URL` | `0` (disable tunnel URL file logic) |
   | `STABLE_WEBAPP_URL` | `https://<user>.github.io/betbot-web` — permanent Mini App front-end |
   | `CORS_ORIGINS` | `https://<user>.github.io` |
   | `APP_PASSWORD` (and optional `API_TOKEN`) | Mini App / API auth outside Telegram |
   | `GITHUB_DATA_REPO`, `GITHUB_DATA_TOKEN` | private repo + token for the SQLite snapshot (preferred) |
   | `HF_DATA_REPO`, `HF_TOKEN` | optional Hugging Face fallback when the GitHub vars are absent |
   | `HF_RESTORE` | `1` (default) — restore before opening SQLite |
   | `HF_SYNC_BACKUP` | `1` — snapshot synchronously inside mutating requests |
   | `HF_SYNC_CHECK_INTERVAL` | `1.0` (default) — minimum seconds between remote revision checks |
   | `STORE_PATH`, `DB_PATH` | `/tmp/events.db`, `/tmp/ledger.db` |
   | `HF_HOME` | `/tmp/hf-home` (writable cache; only needed for the Hugging Face fallback) |
   | `BETBOT_TELEGRAM_SETUP` | `1` for the first boot, then `0` (see below) |
   | LLM keys, `FEEDS`, `TARGET_BOOKS`, limits | same meaning as locally |

   Do **not** set `WEBAPP_URL`, `PUBLIC_URL` or `DOMAIN` on Vercel: `platform_url()`
   automatically uses `VERCEL_PROJECT_PRODUCTION_URL` for the webhook URL.
   `BETBOT_TELEGRAM_SETUP=0` stops every cold instance from calling
   `setWebhook`/`setChatMenuButton` (which triggers Telegram 429s).
4. **Telegram one-time setup.** With `BETBOT_TELEGRAM_SETUP=1`, the first boot calls
   `setWebhook` (`https://<project>.vercel.app/telegram/webhook`, with `secret_token`)
   and sets the menu button to `STABLE_WEBAPP_URL`. Afterwards set
   `BETBOT_TELEGRAM_SETUP=0` and redeploy. The webhook stays registered with Telegram.
5. **Point GitHub Pages at the API.** Publish `webapp/index.html` and `config.js`:

   ```powershell
   .\deploy\publish-web.ps1 -ApiBase https://<project>.vercel.app -SkipPages
   ```

   `config.js` is served by GitHub Pages; the Mini App reads `BETBOT_API_BASE` and
   sends authenticated requests cross-origin to Vercel (allowed by `CORS_ORIGINS`).
   The site root on Vercel (`/`) also serves the same Mini App same-origin.

**Serverless behaviour.** Startup restores `betbot-data.zip` from the configured
repository before SQLite opens, and the worker is seeded with the restored manifest so
an unchanged cold instance does not re-upload the same snapshot. Any mutating API call
or Telegram webhook request triggers `hf_data.request_backup()`: SQLite is backed up
consistently (including WAL) and uploaded before the response completes. Background
threads are not relied on because Vercel freezes them after the request. When the
Hugging Face fallback is active, `huggingface_hub` 2.x uses `httpx2`; both
`httpx*`/`httpcore*` loggers are silenced so request URLs (Telegram bot token URLs,
signed download URLs) never reach logs. Hub telemetry and progress bars are disabled
too.

Vercel can keep several function instances warm at once, each with its own `/tmp` copy
of SQLite. To keep paper-bet edits/deletes and `/add` visible across them, the request
middleware calls `hf_data.sync_if_configured()` before every `/api/*` request (except
`/api/health`) and before `/telegram/webhook`: it compares the repository's current
commit (GitHub `commits/main` or a lightweight Hugging Face HEAD request, throttled by
`HF_SYNC_CHECK_INTERVAL`), and only when a newer commit exists downloads the snapshot
and copies changed databases in place with SQLite's online backup API (unchanged
archives are skipped by manifest digest). Local changes that failed to upload are kept
and pushed first instead of being overwritten. If both backends are configured, the
GitHub repository is used.

Limits to keep in mind: 300 s function duration, 4.5 MB request body, 2 GB RAM,
ephemeral `/tmp`, and functions scale to zero (cold starts re-download the snapshot).
The Hugging Face dataset commit history is squashed periodically by `hf_data`; `GET
/health` and `GET /api/health` show the restored event count and are useful after each
deploy. Keep the snapshot repository **private**; the bot writes all SQLite state there.

## Deploy from a home PC (free, no card): GitHub Pages + auto-renewing tunnel

This legacy fallback keeps the API on your PC; prefer Vercel above so the PC can be
turned off. When no VM/domain is available, the Mini App is split in two:

- **Permanent HTTPS front-end** on GitHub Pages (`STABLE_WEBAPP_URL`, e.g.
  `https://<user>.github.io/betbot-web/`), committed as a public repo. The Telegram menu
  button and `/app` always point here.
- **API tunnel** via tunnelmole (cached node client, no account, no card), with
  localhost.run over SSH and serveo as fallbacks. Its random hostname is written to
  `data/public_url.txt`; with `BETBOT_DYNAMIC_URL=1` the server reads that file per request,
  so a renewed tunnel needs no restart. The Pages copy pulls the current API host from
  `config.js` and reaches it cross-origin (`CORS_ORIGINS=https://<user>.github.io`).

Scripts (`deploy/`):

| Script | Purpose |
|---|---|
| `tunnel.ps1` | Starts tunnelmole (default) / localhost.run / cloudflared / serveo, updates `deploy.env`, `data/public_url.txt`, Telegram menu button, and republishes Pages `config.js` |
| `publish-web.ps1` | Pushes `webapp/index.html` + `config.js` to the Pages repo via GitHub API (token from the git credential store or `GITHUB_TOKEN`) |
| `tunnel-watchdog.ps1` | Every 60 s: restarts `uvicorn` if the port is down, renews the tunnel (tunnelmole → localhost.run → serveo fallback) if two public URL probes fail, and republishes `config.js` if Pages points at a stale tunnel |
| `install-autostart.ps1` | Registers the watchdog as a logon Scheduled Task (current user, no admin) |

```powershell
.\deploy\install-autostart.ps1     # register + start the watchdog now
.\deploy\publish-web.ps1           # manual front-end / config.js publish
```

Logs: `%LOCALAPPDATA%\betbot\watchdog.log`. Free tunnel hostnames change every few hours;
after a renewal GitHub Pages needs about a minute to rebuild `config.js`, so if the Mini App
was already open during the switch, reopen it from the bot menu. GitHub Pages never needs a
credit card; Oracle Cloud and Cloudflare named tunnels do require a card / own domain.
tunnelmole is used first for low latency; if its TLS relay is blocked by the ISP
(`ECONNRESET` on `service.tunnelmole.com:8083`), the watchdog falls back to localhost.run
over plain SSH (works everywhere, but the free tier adds latency and may rotate the
subdomain), then to serveo.

## Russian bookmakers — what actually works

Fonbet, Winline, BetBoom, Liga Stavok and Olimp have **no public odds API**. Their web
clients use private endpoints behind geo-fencing and anti-bot protection; `fonbet.ru/api/*`
returns the SPA HTML, and `line01w.bk6bba-resources.com` times out outside RU/CIS.

So the app ships three layers:

| Layer | Works? | How |
|---|---|---|
| Manual entry | always | Mini App form, `POST /api/events`, Telegram `/add` |
| Fonbet feed | sometimes (RU/CIS) | `POST /api/feeds/refresh`, `FEEDS=fonbet` |
| The Odds API | yes, with a free key | `ODDS_API_KEY`, sharp reference prices |

Manual is not a downgrade: two books for one match is all the devigging needs, and a sharp
reference book (Pinnacle via The Odds API) makes the estimate better.

The football model can be trained from the SQLite history, not only from `results.csv`.
`POST /api/data/collect` fills it from the free sources below; `/predict` still reads
`results.csv` for a quick standalone estimate. `results.example.csv` is a tiny placeholder.

## Historical data and the analysis lab

Two keyless sources cover the data needs:

| Source | Gives | Leagues |
|---|---|---|
| football-data.co.uk | results + closing 1X2 odds (Pinnacle/bet365/average) | England E0-E3, Germany D1-D2, Spain, Italy, France, NL, BE, PT, TR, SCO, GR |
| OpenLigaDB | German results, no odds | Bundesliga 1-3 |

Collect from the Mini App (**Analysis -> Collect data**), from Telegram (`/collect E0`),
or from the API:

```bash
curl -X POST http://127.0.0.1:8000/api/data/collect -H 'Content-Type: application/json' \
  -d '{"source":"football-data","leagues":["E0","D1","SP1","I1","F1"],"seasons":["2627","2526"]}'
```

CSV import accepts `home,away,hg,ag,date,league,oh,od,oa,book` (header names are matched
case-insensitively; `FTHG`/`FTAG`/`PSCH` etc. also work). The store deduplicates.

The Analysis tab and `/api/analysis/{event_id}` return one report per stored event:

- **Regression**: Poisson GLM for goals (Elo, form, goal difference, rest, home),
  logistic models for home win / over 2.5 / BTTS, OLS for total goals. Coefficients,
  standard errors, z/t, p-values, pseudo-R², AUC and AIC are included.
- **Time-weighted Dixon-Coles**: per-league attack/defence with exponential time decay
  (`xi=0.0025`, so recent matches weigh more), L2 shrinkage toward the league mean and a
  low-score correlation `rho` chosen by weighted profile likelihood. It is log-pooled at
  65% with the Elo/form Poisson GLM to form the pure model; the ensemble is then
  log-pooled with the devigged market. The event report shows both components, expected
  goals and each team's attack/defence strength.
- **Name resolution**: Russian bookmakers publish Cyrillic club and league names ("Арсенал",
  "АПЛ", "Серия A") while the imported football-data history is in English. `betbot/teamnames.py`
  maps known aliases to the history spelling before any lookup, so live events actually reach
  the regression models. The mapping is conservative: a club is translated only if the target
  exists in stored history; an unknown club gets no model estimate instead of a guess.
- **Cross-league ties**: the goal models are calibrated inside one league and their ratings are
  not comparable across leagues, so Champions League / Europa League matches between clubs from
  different domestic leagues stay market-only (the report says so explicitly). Matches between
  two clubs from the same stored league still get the model.
- **Prediction**: expected goals, full scoreline matrix and 90% intervals from draws of
  the coefficient distribution (multivariate normal).
- **History**: league baselines, team form (last 10), head-to-head, rest days.
- **Patterns**: streaks, BTTS/over/clean-sheet rates tested against the league base rate
  with a two-proportion z-test, with **Benjamini-Hochberg q-values** across all tests per
  fixture so a "signal" verdict survives multiple-testing control. Sample size is shown.
- **Technical**: odds history per book, RSI(14), EMA(5/20), drift, volatility,
  cross-book dispersion and a bounded money-flow score (price momentum + RSI mean
  reversion + EMA crossover) that flags `steam / inflow / outflow / neutral`. One snapshot
  is reported as unavailable instead of inventing a trend.
- **Backtest**: honest walk-forward — both models are refit only on earlier matches
  (Dixon-Coles every 30 league matches, GLM every 200), flat 1-unit stakes at closing
  odds, bootstrap 95% ROI interval, Brier / log-loss / ECE for blend, pure model and
  market, a calibration table, by-outcome split and a table of staking filters
  (edge threshold, max odds, no-draw) with confidence intervals. Filter results include a
  multiple-comparison caveat: a good row in a grid of strategies is not proof by itself.
- **Ranking**: `/api/top` scores every outcome by `EV x confidence` and returns at most
  one pick per event. "High" confidence is reserved for models that have matched the
  closing line out of sample.

Everything above is deterministic pure Python (no numpy/scipy). The LLM layer is separate
and cannot change these numbers. Charts are inline SVG in `/api/charts/*.svg`.

**Expect a negative backtest.** The closing line is a strong opponent; on the five-league
sample the pure model (Dixon-Coles + GLM) improves on the earlier GLM but still has
negative Brier/log-loss skill versus the closing line, and the market-weighted blend is
close to the market. The app reports that instead of hiding it. A positive ROI with a
confidence interval that spans zero is not proof of an edge.

What is **not** in the model, for an honest reason: lineups, injuries and player-level
state. There is no reliable free API for them, and scraping rumours into a probability
would add noise, not information. With only 1X2 closing odds as the benchmark, the
defence against overfitting is walk-forward refitting, shrinkage, log-pooling with the
market and the verification loop below.

### Paper bets and model verification

Paper bets store `event_id`, teams, league, kick-off, the blended probability `p`,
`market_p`, `model_p` and the expected PnL. Settling (manually with result + optional
score and closing odds, or automatically against `results`) records the score, the closing
price and **CLV = odds taken / closing odds − 1**. `/api/data/import`, `/api/data/collect`
and `POST /api/bets/auto-settle` self-settle open bets when the match appears in history
(conservative team-name + ±2 day matching).

`GET /api/stats` (and the Ledger tab, `/stats`, `/verify`) returns a `verification` block:
resolved count, predicted vs actual win rate, expected wins, calibration gap, expected vs
actual PnL, ROI with bootstrap 95% CI, profit factor, drawdown, Brier/log-loss skill
against the base rate, Brier/log-loss/ECE for blend vs model vs market, a binned
calibration table, CLV stats (mean/median/beat-close rate), by-outcome and by-book splits,
and a plain-language assessment (`insufficient` below 30 resolved bets). With a small
sample the app says so instead of declaring the model "right".

Paper bets are editable: `PATCH /api/bets/{id}` accepts any subset of `outcome`, `book`,
`odds`, `stake`, `p`, `market_p`, `model_p`, `event_start`, `result`, `score` and
`odds_close`; `status`, `pnl`, `expected_pnl` and `clv` are recomputed from the merged row
so an edited bet never keeps stale derived numbers. `DELETE /api/bets/{id}` removes a bet
(404 if it does not exist). Both mutations trigger the remote snapshot backup like every
other ledger change.

### Mini App

The Mini App (`webapp/index.html`, also served at the Vercel root) has five tabs:

- **Scan** — run a market scan for a league scope; value bets are ranked by EV, the most
  profitable potential bet (`#1 · Top bet`) is highlighted in gold with the potential
  profit for the suggested stake, and `#2`/`#3` by EV are outlined in green. Each card
  shows the kick-off date and time in the user's local timezone.
- **Events** — add odds, refresh feeds, filter by scope / category / source / sport and
  see every stored event with its kick-off time.
- **Analysis** — rank profitable bets (Top tab highlight + local date/time + potential
  profit), open the full event report (best-EV outcome row highlighted), run the
  walk-forward backtest, and inspect the data sources/categories.
- **Ledger** — paper bankroll, model verification, and every paper bet with its kick-off
  time, probabilities, closing odds and CLV. Open bets settle via `Win / Lose / Void` or
  `Settle by score`; every bet has **Edit** (form for outcome, bookmaker, odds, stake,
  probabilities, kick-off, result, score, closing odds) and **Delete** (with confirmation,
  `DELETE /api/bets/{id}`).
- **Model** — LLM profile test/selection, football model prediction, sure-bet / Kelly /
  Monte Carlo calculators.

The **?** button in the header (and next to *Run scan*) opens the built-in instructions
in the current language (RU/EN). The language switch in the header reloads the app with
the chosen locale.

## League categories, sources and default scope

Bookmaker lines include hundreds of minor competitions. Every stored event gets a
deterministic `category` and `source` (`betbot/leagues.py`):

| Category | In default scope | Examples |
|---|---|---|
| `top` | yes | EPL, La Liga, Serie A, Bundesliga, Ligue 1, RPL, UEFA cups, KHL, NHL, NBA |
| `pro` | yes | second tiers of major countries, domestic cups, strong mid-size leagues |
| `manual` | yes | events added via `/add`, `POST /api/events` or the Mini App |
| `women`, `youth`, `friendly`, `esports`, `lower`, `other` | no | women's/youth/reserve leagues, friendlies, cyber, third tiers and below, exotic leagues |

The `normal` scope (default for `/scan`, `/top`, `POST /api/scan`, `GET /api/top`) means
`top + pro + manual`. Pass `all` (or explicit category ids such as `top,pro`) to widen it;
`/events` and `GET /api/events` list all events by default and accept `scope`, `category`,
`source`, `sport`, `country`, `league`, `q`, `sort` and `reverse` filters.

Sources are shown per event and in `GET /api/config` / `GET /api/data`:
`winline` (data_ng WebSocket), `fonbet` (line endpoint), `the-odds-api`, `football-data`,
`openligadb`, `csv` and `manual`. Winline championship metadata (`idCountry`, `levelOnSite`,
`idSortLevel`, `idSortNewLevel`) is parsed so ambiguous names like "Лига 1" or
"Премьер Лига" are classified with their country. Events from older databases without
country metadata are migrated conservatively (ambiguous names go to `other`) and are
reclassified on the next feed refresh.

The Winline refresh keeps a bounded sports mix (300 events: football 57% normal + 7% other
categories, hockey 15%, basketball 10%, other sports up to 5% each, normal leagues first),
so KHL, NHL, NBA, EPL, La Liga, Ligue 1, RPL and the UEFA cups are actually present in the
store instead of the cap being filled by football-only or esports-only listings.

## LLM research

`profiles.json` is a dict of named profiles. Any OpenAI-compatible endpoint works:

```json
"local-ollama": {
  "kind": "openai_compat",
  "base_url": "http://localhost:11434/v1",
  "model": "qwen2.5:14b",
  "api_key": ""
}
```

- Local: Ollama (`11434`), LM Studio (`1234`), llama.cpp (`8080`), vLLM (`8001`),
  your FreeLLMBackend router (`${LLM_BASE_URL}`).
- Hosted: Gemini, Groq, OpenRouter, Z.ai, OpenAI, Anthropic.
- Keys use `"api_key": "env:NAME"`, so no secret is stored in the JSON.

The model sees Google News RSS headlines plus the devigged market probabilities and returns
`{"adjust": {...}, "confidence": ..., "notes": [...]}`. The tilt is capped at **±0.15
log-odds**, so the LLM can inform the price but never set it.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | public liveness |
| GET | `/api/config` | books, limits, LLM profiles, feeds |
| GET/POST | `/api/events` | list (with `scope/category/source/sport/country/q/sort` filters) / add event + odds |
| DELETE | `/api/events/{id}` | remove |
| POST | `/api/feeds/refresh` | pull configured feeds |
| GET | `/api/data` | stored history summary + sources |
| POST | `/api/data/collect` | download results/odds from football-data or OpenLigaDB |
| POST | `/api/data/import` | import results CSV |
| DELETE | `/api/data/results` | wipe stored historical results |
| POST | `/api/scan` | value bets + arbs + MC (`scope`, `categories`, `sources`, `sports`; default `normal`) |
| GET | `/api/scan/last` | last result |
| GET | `/api/top` | ranked most probable profitable bets (`scope`, `categories`, `sources`, `sports`; default `normal`) |
| GET | `/api/analysis/{event_id}` | regression, history, patterns, technical, conclusions |
| GET | `/api/backtest` | walk-forward model vs closing odds |
| GET | `/api/charts/{event_id}.svg` | analysis dashboard |
| GET | `/api/charts/backtest.svg` | equity + calibration |
| GET | `/api/charts/ledger.svg` | paper-bankroll curve |
| POST | `/api/events/{id}/research` | LLM re-pricing |
| POST | `/api/arbitrage` | sure-bet check |
| POST | `/api/kelly` | stake sizing |
| POST | `/api/simulate` | Monte Carlo |
| POST | `/api/predict` | Dixon-Coles for a fixture |
| GET/POST | `/api/ledger`, `/api/bets` | paper ledger / place a bet (stores event, market and model probabilities, expected PnL) |
| PATCH | `/api/bets/{id}` | edit a paper bet (partial: `outcome`, `book`, `odds`, `stake`, `p`, `market_p`, `model_p`, `event_start`, `result`, `score`, `odds_close`); PnL / expected PnL / CLV are recalculated |
| DELETE | `/api/bets/{id}` | delete a paper bet |
| POST | `/api/bets/{id}/settle` | settle as win/lose/void with optional `score` and `odds_close` (CLV) |
| POST | `/api/bets/auto-settle` | settle open bets from stored `results` (also runs after data import/collect) |
| GET | `/api/stats` | bankroll, ROI + bootstrap 95% CI, calibration/Brier/log-loss/ECE/CLV `verification` |

Auth: if `APP_PASSWORD` (or `API_TOKEN`) is set, send `X-App-Password: <pw>` or
`Authorization: Bearer <pw>`. Inside Telegram the Mini App sends signed `initData`
(HMAC-validated), so the password prompt is skipped.

## Math notes

- **Devig:** power method by default, Shin available. Implied probabilities from one book
  sum to >100%; the difference is the margin.
- **Model:** time-weighted Dixon-Coles (per league, decay `xi=0.0025`, L2 shrinkage,
  low-score `rho` by profile likelihood) log-pooled 65/35 with an Elo/form Poisson GLM.
  Elo for 2-way sports.
- **Blend:** logarithmic opinion pool with the devigged market, `W_MARKET=0.7` by default.
- **Multiple testing:** pattern z-tests get Benjamini-Hochberg q-values; the backtest
  reports several bet filters side by side, so treat single-row wins cautiously.
- **Staking:** fractional Kelly (0.25), 3% per bet, 15% total exposure, one outcome per event.
- **Arbitrage:** `sum(1/odds) < 1`. Real arbs are 0.5–3% and disappear in minutes.
- **Uncertainty:** the bundle MC assumes your probabilities are true. `GET /api/stats`
  bootstraps realized ROI/PnL, scores probability quality with Brier/log-loss/ECE and
  tracks CLV; that is the honest test of whether the model is right, not just lucky.

## Layout

```
app.py                 FastAPI app, lifespan, Telegram webhook
main.py                CLI: scan | bot | api | predict
betbot/api.py          routes, auth, request models
betbot/bot.py          Telegram commands + polling loop
betbot/config.py       env/.env configuration
betbot/store.py        SQLite events/odds/results/odds history
betbot/feeds.py        Fonbet attempt, The Odds API, manual fallback
betbot/engine.py       market scan, devig, serialisation
betbot/mathx.py        devig, EV, Kelly, arbitrage, pooling, Monte Carlo
betbot/models.py       Dixon-Coles, Elo
betbot/datacollect.py  football-data.co.uk, OpenLigaDB, CSV import
betbot/stats.py        pure-Python regression, bootstrap, tests, indicators
betbot/analysis.py     regression model, patterns, technical, backtest, ranking
betbot/teamnames.py    Cyrillic bookmaker team/league aliases -> history spelling
betbot/charts.py       inline SVG charts (line/bar/heatmap/scatter/donut)
betbot/ledger.py       paper trading
betbot/llm.py          OpenAI-compatible + Anthropic clients
betbot/hf_data.py      GitHub/Hugging Face snapshot restore + synchronous/background SQLite backups
webapp/index.html      Mini App (Scan / Events / Analysis / Ledger / Model)
vercel.json            Vercel function config (maxDuration, bundle excludes)
.vercelignore         local env/databases excluded from Vercel uploads
deploy/oracle.sh       one-shot VM setup (Docker + Caddy + HTTPS)
deploy/push.ps1        Windows → VM upload and run
deploy/tunnel.ps1      public HTTPS tunnel + menu button + Pages config sync
deploy/publish-web.ps1 GitHub Pages front-end publisher
deploy/tunnel-watchdog.ps1  keeps uvicorn + tunnel + Pages config alive
deploy/install-autostart.ps1 logon Scheduled Task for the watchdog
betbot/public_url.py   dynamic tunnel URL / STABLE_WEBAPP_URL resolver
```

Paper trading only. Not financial advice.
