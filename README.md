# The Truth. · Fantasy dashboard

A phone-friendly dashboard for The Truth. in the Eurobums League (Yahoo, league 13212): waiver pickups, this week's projected matchup, move plans, a streaming planner, next week's preview, playoff odds and alerts.

- `index.html` is the page; it reads `data/*.json`.
- `img/` holds player headshots (Yahoo Sports).
- `.github/workflows/pages.yml` publishes the site to GitHub Pages on every push to `main`.

## Password

The published site asks for a password. On every deploy `lock/build.mjs` encrypts the pages and `data/*.json`, and publishes only those files, the password screen and the player photos.

- `lock/key.json` holds the key that locks the site and the unlocking key, itself encrypted with the password. The password is not stored in the repository.
- To change it: `DASH_PASSWORD='new password' node lock/set_password.mjs`, then commit `lock/key.json`. Every device has to enter the new one.
- The password covers the website only. While this repository is public, the unencrypted files and their history can be read on GitHub.

## How the data refreshes

- **Every hour (GitHub Actions, `.github/workflows/refresh.yml`)**: `scripts/refresh_public.py` pulls public ESPN data (schedule, injuries, player game logs, box scores), reruns the projection, move plan, streaming planner, calendar, alerts, next-week preview and playoff odds, commits `data/*.json` and redeploys the site. No computer needed.
- **Each morning (Claude, read only on Yahoo)**: rosters, free agents and waiver status, matchup totals, moves used and standings go into `state/league.json`. The pickup, roster and trade tables are rebuilt from the model every hour by `scripts/tables.py`.

## How suggestions are scored

Every add, drop and streamer is measured in expected category wins: this week + next week + the rest of the season (`scripts/decisions.py`).

- Player forecasts blend season and last-14-day numbers: minutes react quickly to a role change, per-minute production slowly.
- Every team is held to 15 active players (`roster_size` in `state/league.json` overrides it), so returning injured players force a drop.
- Tags in `data/tags.json` are respected: Core is never dropped, and Plan A only drops players tagged Drop candidate or not tagged.
- `scripts/backtest.py` checks the forecast and the category spread against this season's game logs. It is run by hand, not hourly.

## Breakout watch

`scripts/boxlog.py` stores every NBA box score of the season in `state/box/` (one file per finished day). `scripts/breakout.py` lists who is out on each team, projects healthy teammates from the games that looked most like tonight's lineup, and flags players whose minutes or production should beat their season average (`data/breakout.json`, Breakouts tab). `scripts/backtest_breakout.py` checks it against past weeks; run it by hand.

The big-jump chance comes from `state/breakout_model.json`, trained by `scripts/train_breakout.py` on the 2024-25 and 2025-26 seasons and tested on this one. A big jump means the next 4 games average at least 40% and 7 points of production above his season average. The hourly refresh only reads the model file.

Between Yahoo refreshes, the current matchup totals are estimated from ESPN box scores, assuming each team started its best available lineup. Adds, drops and lineup choices made in Yahoo show up after the next Yahoo refresh. Nothing here changes the Yahoo team.

Run locally: `python3 scripts/refresh_public.py` (Python 3.9+, no packages needed).
