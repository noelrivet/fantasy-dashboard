# The Truth. · Fantasy dashboard

A phone-friendly dashboard for The Truth. in the Eurobums League (Yahoo, league 13212): waiver pickups, this week's projected matchup, move plans, a streaming planner, next week's preview, playoff odds and alerts.

- `index.html` is the page; it reads `data/*.json`.
- `img/` holds player headshots (Yahoo Sports).
- `.github/workflows/pages.yml` publishes the site to GitHub Pages on every push to `main`.

## How the data refreshes

- **Every hour (GitHub Actions, `.github/workflows/refresh.yml`)**: `scripts/refresh_public.py` pulls public ESPN data (schedule, injuries, player game logs, box scores), reruns the projection, move plan, streaming planner, calendar, alerts, next-week preview and playoff odds, commits `data/*.json` and redeploys the site. No computer needed.
- **Each morning (Claude, read only on Yahoo)**: rosters, free agents and waiver status, matchup totals, moves used and standings go into `state/league.json`. The pickup, roster and trade tables are rebuilt from the model every hour by `scripts/tables.py`.

## How suggestions are scored

Every add, drop and streamer is measured in expected category wins: this week + next week + the rest of the season (`scripts/decisions.py`).

- Player forecasts blend season and last-14-day numbers: minutes react quickly to a role change, per-minute production slowly.
- Every team is held to 15 active players (`roster_size` in `state/league.json` overrides it), so returning injured players force a drop.
- Tags in `data/tags.json` are respected: Core is never dropped, and Plan A only drops players tagged Drop candidate or not tagged.
- `scripts/backtest.py` checks the forecast and the category spread against this season's game logs. It is run by hand, not hourly.

Between Yahoo refreshes, the current matchup totals are estimated from ESPN box scores, assuming each team started its best available lineup. Adds, drops and lineup choices made in Yahoo show up after the next Yahoo refresh. Nothing here changes the Yahoo team.

Run locally: `python3 scripts/refresh_public.py` (Python 3.9+, no packages needed).
