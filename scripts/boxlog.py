#!/usr/bin/env python3
"""Every NBA box score of the season, one small file per finished day in state/box/.

The breakout watch needs everyone's minutes, not only the players tracked on Yahoo, so this keeps the whole league.
A finished day never changes, so it is fetched once. Usage: python3 scripts/boxlog.py (fills any missing days).
"""
import concurrent.futures as cf, datetime as dt, json, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOX = os.path.join(ROOT, 'state', 'box')
FIRST_DAY = '2026-10-15'  # before the 2026-27 opener; days without regular-season games are stored empty
COLS = ['min', 'fgm', 'fga', 'ftm', 'fta', 'tpm', 'tpa', 'pts', 'reb', 'ast', 'st', 'blk', 'to', 'dd', 'td']


def fetch_day(fx, ds, site, line, abbr, et_date):
    """-> list of games [{id, teams: {TEAM: [[espn id, name, position, started, *COLS], ...]}}], or None if not all final."""
    out = []
    for ev in fx.get(site + 'scoreboard?dates=' + ds.replace('-', '')).get('events', []):
        kind = ev['status']['type']
        if et_date(ev['date']) != ds or (ev.get('season') or {}).get('type') != 2 or kind.get('name') in ('STATUS_POSTPONED', 'STATUS_CANCELED'):
            continue
        if not kind.get('completed'):
            return None
        teams = {}
        for t in (fx.get(site + 'summary?event=' + ev['id']).get('boxscore') or {}).get('players', []):
            code, rows = t['team']['abbreviation'], []
            for block in t.get('statistics', []):
                names = block.get('labels') or block.get('names') or []
                for a in block.get('athletes', []):
                    if a.get('didNotPlay') or not a.get('stats'):
                        continue
                    g, who = line(names, a['stats']), a['athlete']
                    if g['min'] > 0:
                        rows.append([str(who['id']), who['displayName'], (who.get('position') or {}).get('abbreviation', ''), int(bool(a.get('starter')))] + [int(g[c]) for c in COLS])
            teams[abbr.get(code, code)] = rows
        if len(teams) != 2 or not all(teams.values()):
            return None  # box score not posted yet: try again next hour
        out.append(dict(id=ev['id'], teams=teams))
    return out


def update(fx, today, site, line, abbr, et_date):
    """Store every finished day that is missing. A day that fails is retried next run."""
    os.makedirs(BOX, exist_ok=True)
    d, todo = dt.date.fromisoformat(FIRST_DAY), []
    while d.isoformat() <= today:
        if not os.path.exists(os.path.join(BOX, d.isoformat() + '.json')):
            todo.append(d.isoformat())
        d += dt.timedelta(1)

    def job(ds):
        try:
            return ds, fetch_day(fx, ds, site, line, abbr, et_date)
        except Exception as e:  # noqa: BLE001
            print('box scores failed for', ds, e)
            return ds, None
    with cf.ThreadPoolExecutor(8) as pool:
        for ds, games in pool.map(job, todo):
            if games is None or (ds == today and not games):
                continue
            with open(os.path.join(BOX, ds + '.json'), 'w') as f:
                json.dump(games, f, ensure_ascii=False, separators=(',', ':'))


def load(before=None, folder=BOX):
    """-> [(date, {team: {espn id: dict(name, pos, start, **stats)}})] in date order, one entry per game."""
    out = []
    for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        ds = fn[:10]
        if not fn.endswith('.json') or (before and ds >= before):
            continue
        for g in json.load(open(os.path.join(folder, fn))):
            out.append((ds, {t: {r[0]: dict(name=r[1], pos=r[2], start=r[3], **dict(zip(COLS, r[4:]))) for r in rows} for t, rows in g['teams'].items()}))
    return out


if __name__ == '__main__':
    import refresh_public as R
    update(R.Fetcher(), dt.datetime.now(R.ET).date().isoformat(), R.SITE, R.stat_line, R.ESPN2YAHOO, R.et_date)
    print(len(load()), 'games stored')
