# The Truth. · Fantasy dashboard

A phone-friendly dashboard for The Truth. in the Eurobums League (Yahoo, league 13212): waiver pickups, this week's projected matchup, move plans, a streaming planner, next week's preview, playoff odds and alerts.

- `index.html` is the page; it reads `data/*.json`.
- `img/` holds player headshots (Yahoo Sports).
- `.github/workflows/pages.yml` publishes the site to GitHub Pages on every push to `main`.

Data is refreshed by Claude from Yahoo (read only). A GitHub-only hourly refresh will be added once Yahoo approves Fantasy API access. Nothing here changes the Yahoo team.
