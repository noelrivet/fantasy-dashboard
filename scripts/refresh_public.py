#!/usr/bin/env python3
"""Hourly public-data refresh for the dashboard (runs in GitHub Actions, no Yahoo access).

League-only facts (rosters, free-agent status, matchup totals at snapshot time, moves used,
standings) come from state/league.json, written by the Claude/Chrome league refresh.
Everything public is fetched fresh from ESPN: schedule, injuries, player game logs and box scores.
From those it recomputes the projection, move plan, streaming planner, calendar, alerts,
next-week preview and playoff odds, and patches schedule/injury fields in the player tables.

Usage: python3 scripts/refresh_public.py [--fixtures DIR] [--now 2026-12-17T10:00]
Reads/writes only files under the repo; never touches Yahoo.
"""
import argparse, concurrent.futures as cf, datetime as dt, json, math, os, random, re, sys, urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
ET = ZoneInfo('America/New_York')
SITE = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/'
GAMELOG = 'https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{}/gamelog'
ESPN2YAHOO = {'GS': 'GSW', 'NO': 'NOP', 'NY': 'NYK', 'SA': 'SAS', 'UTAH': 'UTA', 'WSH': 'WAS'}
F = ['min', 'fgm', 'fga', 'ftm', 'fta', 'tpm', 'tpa', 'pts', 'reb', 'ast', 'st', 'blk', 'to', 'dd', 'td']
SLOTS = ['PG', 'SG', 'G', 'SF', 'PF', 'F', 'C', 'C', 'Util', 'Util']
CATS = [('MIN', 'min'), ('FGM', 'fgm'), ('FG%', 'fg'), ('FTM', 'ftm'), ('FT%', 'ft'), ('3PM', 'tpm'), ('3P%', 'tp'), ('PTS', 'pts'),
        ('REB', 'reb'), ('AST', 'ast'), ('STL', 'st'), ('BLK', 'blk'), ('TO', 'to'), ('DD', 'dd'), ('TD', 'td')]
PCT = {'fg': ('fgm', 'fga'), 'ft': ('ftm', 'fta'), 'tp': ('tpm', 'tpa')}
DISP = dict(min=2, fgm=1.5, ftm=1.5, tpm=1.3, pts=3, reb=2, ast=1.5, st=1.2, blk=1.2, to=1.3, dd=1, td=1)
ZERO = {f: 0.0 for f in F}


# ---------------------------------------------------------------- fetching
class Fetcher:
    def __init__(self, fixtures=None):
        self.fixtures = fixtures

    def get(self, url):
        if self.fixtures:
            key = re.sub(r'[^A-Za-z0-9]+', '_', url.split('//', 1)[1])[-120:]
            path = os.path.join(self.fixtures, key + '.json')
            if not os.path.exists(path):
                raise IOError('no fixture ' + key)
            return json.load(open(path))
        req = urllib.request.Request(url, headers={'User-Agent': 'fantasy-dashboard-refresh/1.0'})
        last = None
        for _ in range(3):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.load(r)
            except Exception as e:  # noqa: BLE001
                last = e
        raise last


def et_date(iso):
    d = dt.datetime.fromisoformat(iso.replace('Z', '+00:00'))
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(ET).date().isoformat()


def days(a, b):
    d, e = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
    while d <= e:
        yield d.isoformat()
        d += dt.timedelta(1)


def label(ds, fmt='%a %b {d}'):
    d = dt.date.fromisoformat(ds)
    return d.strftime(fmt).replace('{d}', str(d.day))


def split_made(s):
    try:
        a, b = s.split('-')
        return float(a), float(b)
    except Exception:  # noqa: BLE001
        return 0.0, 0.0


def stat_line(names, vals):
    """names: list of ESPN labels; vals: list of strings -> dict of our F fields for one game."""
    m = dict(zip(names, vals))
    g = dict(ZERO)
    try:
        g['min'] = float(m.get('MIN') or 0)
    except ValueError:
        g['min'] = 0.0
    g['fgm'], g['fga'] = split_made(m.get('FG', '0-0'))
    g['tpm'], g['tpa'] = split_made(m.get('3PT', '0-0'))
    g['ftm'], g['fta'] = split_made(m.get('FT', '0-0'))
    for k, lab in (('pts', 'PTS'), ('reb', 'REB'), ('ast', 'AST'), ('st', 'STL'), ('blk', 'BLK'), ('to', 'TO')):
        try:
            g[k] = float(m.get(lab) or 0)
        except ValueError:
            g[k] = 0.0
    tens = sum(1 for k in ('pts', 'reb', 'ast', 'st', 'blk') if g[k] >= 10)
    g['dd'] = 1.0 if tens >= 2 else 0.0
    g['td'] = 1.0 if tens >= 3 else 0.0
    return g


def fetch_schedule(fx, first, last):
    """-> S[date][team]='vs OPP'|'@ OPP', games[date]=[(event_id, completed)]"""
    S, games = {}, {}
    for ds in days(first, last):
        sb = fx.get(SITE + 'scoreboard?dates=' + ds.replace('-', ''))
        S[ds], games[ds] = {}, []
        for ev in sb.get('events', []):
            if et_date(ev['date']) != ds:
                continue
            comp = ev['competitions'][0]
            teams = {c['homeAway']: ESPN2YAHOO.get(c['team']['abbreviation'], c['team']['abbreviation']) for c in comp['competitors']}
            if len(teams) < 2:
                continue
            S[ds][teams['home']] = 'vs ' + teams['away']
            S[ds][teams['away']] = '@ ' + teams['home']
            games[ds].append((ev['id'], bool(ev['status']['type'].get('completed'))))
    return S, games


def fetch_injuries(fx):
    out = {}
    for team in fx.get(SITE + 'injuries').get('injuries', []):
        for it in team.get('injuries', []):
            a = it.get('athlete', {})
            aid = None
            for l in a.get('links', []):
                m = re.search(r'/id/(\d+)', l.get('href', ''))
                if m:
                    aid = m.group(1)
                    break
            if not aid:
                continue
            st = (it.get('status') or '').lower()
            code = 'O' if 'out' in st or 'doubtful' in st else 'DTD'
            out[aid] = dict(code=code, status=it.get('status'), comment=it.get('shortComment') or '',
                            ret=((it.get('details') or {}).get('returnDate')))
    return out


def fetch_gamelog(fx, aid, today):
    gl = fx.get(GAMELOG.format(aid))
    names = gl.get('labels') or []
    dates = {k: et_date(v['gameDate']) for k, v in (gl.get('events') or {}).items() if v.get('gameDate')}
    games = []
    for stype in gl.get('seasonTypes', []):
        if 'Regular Season' not in stype.get('displayName', ''):
            continue
        for cat in stype.get('categories', []):
            for e in cat.get('events', []):
                g = stat_line(names, e.get('stats', []))
                games.append((dates.get(e.get('eventId'), ''), g))
    if not games:
        return None
    cut = (dt.date.fromisoformat(today) - dt.timedelta(14)).isoformat()
    recent = [g for d, g in games if d >= cut]
    avg = lambda gs: {f: sum(g[f] for g in gs) / len(gs) for f in F}
    season = avg([g for _, g in games])
    blend = {f: 0.5 * season[f] + 0.5 * avg(recent)[f] for f in F} if len(recent) >= 2 else season
    return dict(stats=blend, gp=len(games), gp14=len(recent), season=season, l14=avg(recent) if recent else None)


def fetch_box(fx, event_id):
    """-> {espn_id: stat dict} for players who played."""
    sm = fx.get(SITE + 'summary?event=' + str(event_id))
    out = {}
    for team in (sm.get('boxscore') or {}).get('players', []):
        for block in team.get('statistics', []):
            names = block.get('labels') or block.get('names') or []
            for a in block.get('athletes', []):
                if a.get('didNotPlay') or not a.get('stats'):
                    continue
                out[str(a['athlete']['id'])] = stat_line(names, a['stats'])
    return out


# ---------------------------------------------------------------- model
def elig(pos):
    ps = set(pos.split('/'))
    e = set(ps) | {'Util'}
    if ps & {'PG', 'SG'}:
        e.add('G')
    if ps & {'SF', 'PF'}:
        e.add('F')
    return e


def match(players):
    owner = [-1] * len(SLOTS)

    def aug(i, seen):
        for j, s in enumerate(SLOTS):
            if s in players[i] and not seen[j]:
                seen[j] = True
                if owner[j] < 0 or aug(owner[j], seen):
                    owner[j] = i
                    return True
        return False
    return sum(aug(i, [False] * len(SLOTS)) for i in range(len(players)))


def Phi(z):
    return 0.5 * (1 + math.erf(z / 2 ** 0.5))


class Model:
    def __init__(self, P, S):
        self.P, self.S = P, S

    def val(self, n):
        p = self.P[n]['s']
        return p['pts'] + 1.2 * p['reb'] + 1.5 * p['ast'] + 3 * p['st'] + 3 * p['blk'] + p['tpm'] - p['to']

    def avail(self, n, ds, start):
        p = self.P[n]
        if p['team'] not in self.S.get(ds, {}):
            return 0
        if ds < start.get(n, p.get('start') or '0000'):
            return 0
        if p['inj'] == 'O':
            return 1.0 if p.get('ret') and ds >= p['ret'] else 0
        return 0.75 if p['inj'] in ('Q', 'GTD', 'DTD') else 1.0

    def lineup(self, names, ds, start={}, pool_filter=None):
        cand = [n for n in names if self.avail(n, ds, start) > 0 and (pool_filter is None or n in pool_filter)]
        cand.sort(key=lambda n: -self.val(n))
        ch = []
        for n in cand:
            if match([elig(self.P[m]['pos']) for m in ch + [n]]) == len(ch) + 1:
                ch.append(n)
            if len(ch) == 10:
                break
        return ch

    def proj(self, names, dlist, start={}):
        tot, g, per = dict(ZERO), 0.0, {}
        for ds in dlist:
            L = self.lineup(names, ds, start)
            per[ds] = L
            for n in L:
                w = self.avail(n, ds, start)
                g += w
                for f in F:
                    tot[f] += w * self.P[n]['s'][f]
        return tot, g, per


def ev(us, th, cu, ct):
    out = []
    for lab, k in CATS:
        if k in PCT:
            m, a = PCT[k]
            Mu, Au, Mt, At = cu[m] + us[m], cu[a] + us[a], ct[m] + th[m], ct[a] + th[a]
            pu, pt = (Mu / Au if Au else 0), (Mt / At if At else 0)
            sd = math.sqrt((pu * (1 - pu) * us[a] / Au ** 2 if Au else 0) + (pt * (1 - pt) * th[a] / At ** 2 if At else 0)) * 1.6 + 1e-6
            out.append(dict(cat=lab, you=round(pu, 3), opp=round(pt, 3),
                            now_you=round(cu[m] / cu[a], 3) if cu[a] else None, now_opp=round(ct[m] / ct[a], 3) if ct[a] else None,
                            p=Phi((pu - pt) / sd) if sd > 1e-3 else (0.5 if pu == pt else float(pu > pt))))
        else:
            fu, ft = cu[k] + us[k], ct[k] + th[k]
            sd = math.sqrt(DISP[k] * (us[k] + th[k])) + 1e-6
            d = (ft - fu) if k == 'to' else (fu - ft)
            p = Phi(d / sd) if sd > 1e-3 else (0.5 if d == 0 else float(d > 0))
            out.append(dict(cat=lab, you=round(fu, 1), opp=round(ft, 1), now_you=round(cu[k], 1), now_opp=round(ct[k], 1), p=p))
    return out


def record_now(cu, ct):
    w = l = t = 0
    for _, k in CATS:
        if k in PCT:
            m, a = PCT[k]
            x, y = (cu[m] / cu[a] if cu[a] else 0), (ct[m] / ct[a] if ct[a] else 0)
        else:
            x, y = cu[k], ct[k]
            if k == 'to':
                x, y = y, x
        if abs(x - y) < 1e-9:
            t += 1
        elif x > y:
            w += 1
        else:
            l += 1
    return '%d–%d–%d' % (w, l, t)


def status(p):
    return 'Likely win' if p >= 0.7 else 'Lean win' if p >= 0.55 else 'Toss-up' if p > 0.45 else 'Lean loss' if p > 0.3 else 'Likely loss'


def advice(p):
    return 'Hold' if p >= 0.7 else 'Punt' if p <= 0.12 else 'Chase'


def stream_plan(M, S, ME, FA, rem, opp_tot, cu, ct, base_ev, CORE, TRADE, add_start, left, today, fa_start, spots):
    """Day-by-day streaming plan for the rest of the week: for each night with an open lineup spot, the free agent
    (and which churnable player to drop) that most raises expected categories won. Churnable = `spots` (roster spots
    Noel is willing to stream with) plus anyone the plan itself adds."""
    P = M.P

    def score(moves):
        tot, g, per = dict(ZERO), 0.0, {}
        for ds in rem:
            roster, start = list(ME), {}
            for d, x, y in moves:
                start[x] = max(d, add_start(x))
                if d <= ds:
                    roster = [m for m in roster if m != y] + [x]
            L = M.lineup(roster, ds, start)
            per[ds] = (roster, L)
            for n in L:
                w = M.avail(n, ds, start)
                g += w
                for f in F:
                    tot[f] += w * P[n]['s'][f]
        e = ev(tot, opp_tot, cu, ct)
        return sum(q['p'] for q in e), e, g, per

    plan = []
    E0, ev0, g0, per = score([])
    cur_E, cur_ev, cur_g = E0, ev0, g0
    out_days = []
    for ds in rem:
        roster, L = per[ds]
        day = dict(date=ds, label=label(ds, '%a {d}'), today=ds == today, nba_games=len(S.get(ds, {})) // 2,
                   teams=sorted(S.get(ds, {})), starters=len(L), open=10 - len(L), picks=[], note='')
        if not S.get(ds):
            day['note'] = 'nogames'
        elif len(L) == 10:
            day['note'] = 'full'
        elif ds < fa_start:
            day['note'] = 'locked'
        while ds >= fa_start and len(L) < 10 and len(plan) < left:
            added = [m[1] for m in plan]
            drops = [y for y in roster if y in spots or y in added]
            cands = []
            for x in FA:
                if x in roster or x in added or P[x]['inj'] == 'O' or P[x]['team'] not in S.get(ds, {}) or add_start(x) > ds:
                    continue
                if match([elig(P[m]['pos']) for m in L] + [elig(P[x]['pos'])]) != len(L) + 1:
                    continue
                for y in drops:
                    E, e, g, per2 = score(plan + [(ds, x, y)])
                    if x in per2[ds][1]:
                        cands.append((E, x, y, e, g, len(per2[ds][1]) > len(L)))
            if not cands:
                if not day['picks'] and not day['note']:
                    day['note'] = 'none'
                break
            cands.sort(key=lambda c: -c[0])
            E, x, y, e, g, fills = cands[0]
            if E - cur_E < 0.03:
                if not day['picks']:
                    day['note'] = 'small'
                    day['best_small'] = dict(add=x, gain=round(E - cur_E, 2))
                break
            alts, seen = [], {x}
            for c in cands[1:]:
                if c[1] not in seen:
                    seen.add(c[1])
                    alts.append(dict(add=c[1], team=P[c[1]]['team'], gain=round(c[0] - cur_E, 2)))
                if len(alts) == 2:
                    break
            q = P[x]['s']
            d_ = [(e[i]['cat'], round(100 * (e[i]['p'] - cur_ev[i]['p']))) for i in range(15)]
            day['picks'].append(dict(
                add=x, team=P[x]['team'], pos=P[x]['pos'], opp_tonight=S[ds][P[x]['team']], waiver=P[x]['owner'].startswith('W'),
                clears=P[x]['owner'][3:-1] if P[x]['owner'].startswith('W (') else None,
                games_left=sum(1 for d in rem if d >= ds and P[x]['team'] in S.get(d, {})),
                drop=y, drop_is_streamer=y in added, drop_loses=[label(d, '%a') for d in rem if d >= ds and P[y]['team'] in S.get(d, {})],
                fills=fills, gain=round(E - cur_E, 2), games_added=round(g - cur_g, 1),
                helps=[c for c in d_ if c[1] >= 2], hurts=[c for c in d_ if c[1] <= -2],
                line=dict(pts=round(q['pts'], 1), reb=round(q['reb'], 1), ast=round(q['ast'], 1), st=round(q['st'], 1), blk=round(q['blk'], 1),
                          tpm=round(q['tpm'], 1), ftm=round(q['ftm'], 1), dd=round(q['dd'], 2),
                          fg=round(q['fgm'] / q['fga'], 3) if q['fga'] else None, tp=round(q['tpm'] / q['tpa'], 3) if q['tpa'] else None),
                alts=alts))
            plan.append((ds, x, y))
            cur_E, cur_ev, cur_g, per = score(plan)
            roster, L = per[ds]
        day['open_after'] = 10 - len(L)
        out_days.append(day)
    return dict(spots=spots, base_exp=round(E0, 2), plan_exp=round(cur_E, 2), base_games=round(g0, 1), plan_games=round(cur_g, 1),
                adds=len(plan), swing=[r['cat'] for r in base_ev if 0.12 < r['p'] < 0.75],
                cats=[dict(cat=b['cat'], now=round(100 * b['p']), plan=round(100 * c['p'])) for b, c in zip(base_ev, cur_ev)],
                days=out_days)


def last_name(n):
    parts = n.split()
    return parts[-2] if parts[-1] in ('Jr.', 'Sr.', 'II', 'III', 'IV') and len(parts) > 1 else parts[-1]


# ---------------------------------------------------------------- main
def league_matchups(st, cur_wk, nxt_wk):
    """Every team's opponent (and current totals, when read) this week and next, from the league scoreboard in state.

    state/league.json may hold league_matchups = {"<week num>": {"pairs": [[team, team], ...], "totals": {team: {stat: n}}}}.
    The trade tester uses it to score trades between any two teams; without it only matchups involving you are known.
    """
    lm, out = st.get('league_matchups') or {}, {}
    for key, wk in (('this', cur_wk), ('next', nxt_wk)):
        m = wk and lm.get(str(wk['num']))
        if not m:
            continue
        opp = {}
        for a, b in m.get('pairs', []):
            opp[a], opp[b] = b, a
        out[key] = dict(opp=opp, totals=m.get('totals', {}) if key == 'this' else {})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fixtures')
    ap.add_argument('--now')
    ap.add_argument('--state', default=os.path.join(ROOT, 'state', 'league.json'))
    args = ap.parse_args()
    fx = Fetcher(args.fixtures)
    now = dt.datetime.fromisoformat(args.now).replace(tzinfo=ET) if args.now else dt.datetime.now(ET)
    today = now.date().isoformat()
    st = json.load(open(args.state))
    me = st['me']
    weeks = st['weeks']
    cur_wk = next((w for w in weeks if w['start'] <= today <= w['end']), None)
    if cur_wk is None:
        print('No league week in state covers', today, '- needs a league refresh; nothing changed.')
        write_meta(now, st, stale=True)
        return
    nxt_wk = next((w for w in weeks if w['num'] == cur_wk['num'] + 1), None)
    horizon_end = (nxt_wk or cur_wk)['end']
    sched_start = max(cur_wk['start'], (dt.date.fromisoformat(st['totals_through']) + dt.timedelta(1)).isoformat())

    # --- public data
    S, games = fetch_schedule(fx, sched_start, horizon_end)
    try:
        INJ = fetch_injuries(fx)
        inj_ok = True
    except Exception as e:  # noqa: BLE001
        print('injuries failed:', e)
        INJ, inj_ok = {}, False
    P = {}
    for p in st['players']:
        P[p['name']] = dict(name=p['name'], team=p['team'], pos=p['pos'], owner=p['owner'], espn=p.get('espn'),
                            inj=p.get('inj', ''), s=dict(p['stats']), start=st.get('start_dates', {}).get(p['name']),
                            ret=st.get('return_dates', {}).get(p['name']), src='snapshot', comment='')
    logs_ok = 0

    def job(n):
        try:
            return n, fetch_gamelog(fx, P[n]['espn'], today)
        except Exception:  # noqa: BLE001
            return n, None
    with cf.ThreadPoolExecutor(8) as pool:
        for n, g in pool.map(job, [n for n in P if P[n]['espn']]):
            if g:
                P[n]['s'] = g['stats']
                P[n]['src'] = 'espn'
                P[n]['gl'] = g
                logs_ok += 1
    if inj_ok:
        for n, p in P.items():
            i = INJ.get(p['espn'] or '')
            if i:
                p['inj'] = i['code']
                p['comment'] = i['comment']
                if i['code'] == 'O':
                    r = i.get('ret')
                    p['ret'] = (r[:10] if r else None) or p.get('ret')
            else:
                p['inj'] = ''
                p['ret'] = None
    print('game logs from ESPN: %d of %d players; injuries %s' % (logs_ok, len(P), 'ok' if inj_ok else 'from snapshot'))

    M = Model(P, S)
    ME = [n for n, p in P.items() if p['owner'] == me]
    OP = [n for n, p in P.items() if p['owner'] == cur_wk['opp']]
    NX = [n for n, p in P.items() if nxt_wk and p['owner'] == nxt_wk['opp']]
    rostered = {me, cur_wk['opp']} | ({nxt_wk['opp']} if nxt_wk else set())
    FA = [n for n, p in P.items() if p['owner'] not in rostered and (p['owner'] == 'FA' or p['owner'].startswith('W'))]
    CORE, TRADE = set(st['core']), set(st['trade'])

    # --- which days are finished (all games final)
    def done(ds):
        if ds > today:
            return False
        g = games.get(ds, [])
        return all(c for _, c in g) if g else ds < today
    # --- current matchup totals: snapshot + estimated box scores for finished days since the snapshot
    if cur_wk['start'] > st['totals_through']:
        cu, ct, est_from = dict(ZERO), dict(ZERO), cur_wk['start']
        moves_used = 0
    else:
        cu, ct, est_from = dict(st['cur_us']), dict(st['cur_th']), (dt.date.fromisoformat(st['totals_through']) + dt.timedelta(1)).isoformat()
        moves_used = st['moves_used']
    est_days = []
    box_ok = True
    for ds in [d for d in days(est_from, cur_wk['end']) if done(d)]:
        box, ok = {}, True
        for eid, _ in games.get(ds, []):
            try:
                box.update(fetch_box(fx, eid))
            except Exception as e:  # noqa: BLE001
                print('box score failed', ds, eid, e)
                ok = False
        if not ok:
            # can't count this night reliably: stop estimating and project it instead
            box_ok = False
            break
        est_days.append(ds)
        for names, tot in ((ME, cu), (OP, ct)):
            played = [n for n in names if P[n]['espn'] in box and box[P[n]['espn']]['min'] > 0]
            # assume the manager started the best lineup among players who played
            L = sorted(played, key=lambda n: -M.val(n))
            ch = []
            for n in L:
                if match([elig(P[m]['pos']) for m in ch + [n]]) == len(ch) + 1:
                    ch.append(n)
                if len(ch) == 10:
                    break
            for n in ch:
                for f in F:
                    tot[f] += box[P[n]['espn']][f]
    through = est_days[-1] if est_days else (st['totals_through'] if cur_wk['start'] <= st['totals_through'] else None)
    rem = [d for d in days(est_from, cur_wk['end']) if d not in est_days]
    nxt_days = list(days(nxt_wk['start'], nxt_wk['end'])) if nxt_wk else []

    # add-start rules: free agents can play today until tip-off (~7 pm ET); waiver claims after they clear
    fa_start = today if now.hour < 19 else (now.date() + dt.timedelta(1)).isoformat()

    def add_start(n):
        o = P[n]['owner']
        m = re.search(r'\((\w{3}) (\d+)\)', o)
        if o.startswith('W') and m:
            clear = dt.datetime.strptime('%s %s %s' % (m.group(1), m.group(2), today[:4]), '%b %d %Y').date()
            if clear.month < now.month - 6:
                clear = clear.replace(year=clear.year + 1)
            return max(fa_start, (clear + dt.timedelta(1)).isoformat())
        return fa_start

    us, gu, pu = M.proj(ME, rem)
    th, gt, pt = M.proj(OP, rem)
    B = ev(us, th, cu, ct)
    E = sum(r['p'] for r in B)

    # --- greedy move plans (respecting the weekly add limit)
    left = max(0, st['move_limit'] - moves_used)

    def greedy(allowed, k):
        r, stt, steps, prev, prevev = list(ME), {}, [], E, B
        for _ in range(k):
            best = None
            for x in FA:
                if x in r or P[x]['inj'] == 'O':
                    continue
                for y in r:
                    if y not in allowed or y in stt:
                        continue
                    r2 = [m for m in r if m != y] + [x]
                    s2 = dict(stt)
                    s2[x] = add_start(x)
                    t, g, _ = M.proj(r2, rem, s2)
                    e2 = ev(t, th, cu, ct)
                    e = sum(q['p'] for q in e2)
                    if best is None or e > best[0]:
                        best = (e, x, y, r2, s2, g, e2)
            if best is None or best[0] - prev < 0.02:
                break
            e, x, y, r, stt, g, e2 = best
            steps.append(dict(add=x, drop=y, start=stt[x], gain=round(e - prev, 2), games=round(g - gu, 1),
                              cats=[(e2[j]['cat'], e2[j]['p'] - prevev[j]['p']) for j in range(15) if e2[j]['p'] - prevev[j]['p'] > 0.03]))
            prev, prevev = e, e2
        return steps, prevev, prev, (M.proj(r, rem, stt)[1] if steps else gu)
    plans = {}
    for lab, allowed in (('safe', set(ME) - CORE - TRADE), ('any', set(ME) - CORE)):
        steps, e2, e, g = greedy(allowed, min(3, left))
        plans[lab] = dict(steps=steps, ev=e2, exp=e, games=g)
    matchup = []
    for i, r in enumerate(B):
        matchup.append(dict(category=r['cat'], now_you=r['now_you'], now_opp=r['now_opp'], proj_you=r['you'], proj_opp=r['opp'],
                            win_pct=round(100 * r['p']), win_pct_plan=round(100 * plans['safe']['ev'][i]['p']),
                            win_pct_plan_any=round(100 * plans['any']['ev'][i]['p']), projection=status(r['p']), advice=advice(r['p'])))
    same = [(s['add'], s['drop']) for s in plans['safe']['steps']] == [(s['add'], s['drop']) for s in plans['any']['steps']]
    moves = []
    for lab, title in ((('safe', 'Suggested next moves'),) if same else (('safe', 'Plan A: keeps your trade pieces'), ('any', 'Plan B: best overall'))):
        for i, s in enumerate(plans[lab]['steps']):
            w = P[s['add']]['owner'].startswith('W')
            moves.append(dict(plan=title, step=i + 1, add=s['add'], drop=s['drop'],
                              add_status=('Waiver claim, plays from %s' % label(s['start'])) if w else ('Free agent, plays from %s' % label(s['start'])),
                              exp_gain=s['gain'], games_gain=s['games'],
                              helps=', '.join('%s +%d%%' % (c, round(100 * d)) for c, d in s['cats']) or 'Small boost to many categories',
                              team=P[s['add']]['team'], pos=P[s['add']]['pos']))

    # --- next week preview
    if nxt_wk:
        u9, g9, _ = M.proj(ME, nxt_days)
        n9, h9, _ = M.proj(NX, nxt_days)
        B9 = ev(u9, n9, ZERO, ZERO)
        preview = [dict(category=r['cat'], proj_you=r['you'], proj_opp=r['opp'], win_pct=round(100 * r['p']), projection=status(r['p'])) for r in B9]
    else:
        B9, preview = None, None

    # --- streaming planner + best drop per streamer
    def deltas(x, y, ds):
        if ds <= cur_wk['end']:
            dl, opp, c1, c2, base = rem, th, cu, ct, B
        else:
            dl, opp, c1, c2, base = nxt_days, n9, ZERO, ZERO, B9
        r = [m for m in ME if m != y] + [x]
        t, _, _ = M.proj(r, dl, {x: ds})
        e2 = ev(t, opp, c1, c2)
        ch = [(e2[i]['cat'], round(100 * (e2[i]['p'] - base[i]['p']))) for i in range(15)]
        return '|'.join('%s:%d' % (c, d) for c, d in ch if abs(d) >= 2), round(sum(q['p'] for q in e2) - sum(q['p'] for q in base), 2)

    def best_drop(x, ds):
        if ds <= cur_wk['end']:
            dl, opp, c1, c2 = rem, th, cu, ct
        else:
            dl, opp, c1, c2 = nxt_days, n9, ZERO, ZERO
        res = []
        for y in ME:
            if y in CORE:
                continue
            r = [m for m in ME if m != y] + [x]
            t, _, _ = M.proj(r, dl, {x: ds})
            res.append((sum(q['p'] for q in ev(t, opp, c1, c2)), y))
        res.sort(reverse=True)
        best = res[0][1]
        safe = next((y for _, y in res if y not in TRADE), best)
        return best, safe
    stream = []
    s_days = [d for d in days(max(today, cur_wk['start']), horizon_end) if not done(d)]
    for ds in s_days:
        L = M.lineup(ME, ds)
        open_ = 10 - len(L)
        cands = [x for x in FA if P[x]['inj'] != 'O' and P[x]['team'] in S.get(ds, {}) and add_start(x) <= ds
                 and match([elig(P[m]['pos']) for m in L + [x]]) == len(L) + 1]
        cands.sort(key=lambda n: -M.val(n))
        row = dict(date=ds, nba_games=len(S.get(ds, {})) // 2, your_starters=len(L), open_slots=open_,
                   best_streamers=', '.join('%s (%s%s)' % (c, P[c]['team'], ', waiver' if P[c]['owner'].startswith('W') else '') for c in cands[:3]) if open_ > 0 else '',
                   verdict='No NBA games' if not S.get(ds) else 'Full' if open_ == 0 else ('Stream' if open_ >= 3 else 'Small gap'),
                   best_drop='', drop_note='')
        if row['best_streamers'] and (ds <= cur_wk['end'] or B9):
            x = cands[0]
            y, y2 = best_drop(x, ds)
            row.update(add=x, best_drop=y, drop_note='' if y == y2 else 'or %s to keep your trade pieces' % y2)
        if row['verdict'] == 'Stream' and not row['best_streamers']:
            row['verdict'] = 'No streamers'
        stream.append(row)

    # --- calendar (raw roster coverage, ignores injuries like the original)
    cal = []
    for ds in days(max(today, cur_wk['start']), horizon_end):
        pl = [n for n in ME if P[n]['team'] in S.get(ds, {})]
        used = match([elig(P[n]['pos']) for n in pl])
        cal.append(dict(date=ds, day=label(ds), week='This week' if ds <= cur_wk['end'] else 'Next week', nba_games=len(S.get(ds, {})) // 2,
                        players_with_games=len(pl), starters=used, open_slots=10 - used, benched_with_game=len(pl) - used,
                        playing=', '.join(sorted(last_name(n) for n in pl))))

    # --- alerts
    alerts = []
    for n in ME:
        p = P[n]
        if p['inj'] == 'O':
            if p.get('ret') and p['ret'] <= horizon_end:
                alerts.append(dict(level='Plan', text='%s is expected back around %s.%s' % (n, label(p['ret'], '%b {d}'),
                              ' Clear a roster spot before next week starts.' if nxt_wk and p['ret'] >= nxt_wk['start'] else '')))
            else:
                alerts.append(dict(level='High', text='%s is listed Out%s. He is taking a roster spot without playing.' % (n, (' (' + p['comment'] + ')') if p['comment'] and len(p['comment']) < 90 else '')))
        elif p['inj'] in ('Q', 'GTD', 'DTD'):
            alerts.append(dict(level='Watch', text='%s is day-to-day. Check his status before his next game.' % n))
    for s in stream:
        if s['date'] > cur_wk['end'] or s['open_slots'] < 3:
            continue
        dl = label(s['date'])
        if s['verdict'] == 'No streamers':
            alerts.append(dict(level='Gap', text='%s: %d of 10 lineup spots are empty, but only %d NBA games are on and none of the free agents I track play that night.' % (dl, s['open_slots'], s['nba_games'])))
        elif s['verdict'] == 'Stream' and s.get('add'):
            parts = s['best_streamers'].split('), ')
            parts = [q if q.endswith(')') else q + ')' for q in parts]
            alt = s['drop_note'].replace('or ', '').replace(' to keep your trade pieces', '') if s['drop_note'] else ''
            dm, em = deltas(s['add'], s['best_drop'], s['date'])
            da, ea = deltas(s['add'], alt, s['date']) if alt else ('', 0)
            alerts.append(dict(level='Gap', text='%s: %d of 10 lineup spots are empty.' % (dl, s['open_slots']), changes=dm, exp_gain=em,
                               alt_changes=da, alt_exp_gain=ea, add=parts[0], drop=s['best_drop'], drop_alt=alt, others=', '.join(parts[1:])))
    alerts.append(dict(level='Info', text='Moves this week: %d of %d used%s.' % (moves_used, st['move_limit'],
                       (' (' + st['moves_note'] + ')') if moves_used and st.get('moves_note') else '')))

    # --- playoff odds
    teams = st['standings']
    pct = {t: (w + 0.5 * tt) / (w + l + tt) for t, w, l, tt in teams}
    rng = random.Random(7)
    N = 20000
    made = {t[0]: 0 for t in teams}
    seedsum = {t[0]: 0 for t in teams}
    later = max(0, st['last_week'] - cur_wk['num'] - 1)

    def pair(a, b):
        return pct[a] * (1 - pct[b]) / (pct[a] * (1 - pct[b]) + pct[b] * (1 - pct[a]))
    names = [t[0] for t in teams]
    for _ in range(N):
        W = {t: w + 0.5 * tt for t, w, l, tt in teams}
        k = sum(1 for r in B if rng.random() < r['p'])
        W[me] += k
        W[cur_wk['opp']] += 15 - k
        others = [t for t in names if t not in (me, cur_wk['opp'])]
        rng.shuffle(others)
        for a, b in zip(others[::2], others[1::2]):
            pa = pair(a, b)
            k = sum(1 for _ in range(15) if rng.random() < pa)
            W[a] += k
            W[b] += 15 - k
        for wk in range(later):
            ts = names[:]
            rng.shuffle(ts)
            if wk == 0 and nxt_wk:
                ts = [me, nxt_wk['opp']] + [t for t in ts if t not in (me, nxt_wk['opp'])]
            for a, b in zip(ts[::2], ts[1::2]):
                if wk == 0 and nxt_wk and a == me and B9:
                    k = sum(1 for r in B9 if rng.random() < r['p'])
                else:
                    pa = pair(a, b)
                    k = sum(1 for _ in range(15) if rng.random() < pa)
                W[a] += k
                W[b] += 15 - k
        order = sorted(W, key=lambda t: -W[t] - rng.random() * 1e-3)
        for i, t in enumerate(order):
            if i < st['playoff_spots']:
                made[t] += 1
            seedsum[t] += i + 1
    playoffs = [dict(rank=i + 1, team=t, record='%d-%d-%d' % (w, l, tt), pct=round(pct[t], 3), playoff_odds=round(100 * made[t] / N),
                     avg_finish=round(seedsum[t] / N, 1), you='Yes' if t == me else '') for i, (t, w, l, tt) in enumerate(teams)]
    srt = sorted(teams, key=lambda x: -pct[x[0]])
    sixth = srt[st['playoff_spots'] - 1]
    mine = next(t for t in teams if t[0] == me)

    d0, d1 = dt.date.fromisoformat(cur_wk['start']), dt.date.fromisoformat(cur_wk['end'])
    summary = dict(opponent=cur_wk['opp'], week=cur_wk['num'], dates='%s %d–%d' % (d0.strftime('%b'), d0.day, d1.day) if d0.month == d1.month else '%s – %s' % (label(cur_wk['start'], '%b {d}'), label(cur_wk['end'], '%b {d}')),
                   now=record_now(cu, ct), games_you=round(gu, 1), games_opp=round(gt, 1), exp_now=round(E, 1),
                   exp_safe=round(plans['safe']['exp'], 1), exp_any=round(plans['any']['exp'], 1),
                   games_safe=round(plans['safe']['games'], 1), games_any=round(plans['any']['games'], 1), moves_used=moves_used, move_limit=st['move_limit'],
                   playoff_odds=round(100 * made[me] / N), sixth=sixth[0], sixth_gap=round((sixth[1] + .5 * sixth[3]) - (mine[1] + .5 * mine[3]), 1),
                   weeks_left=st['last_week'] - cur_wk['num'] + 1)
    if nxt_wk:
        e0, e1 = dt.date.fromisoformat(nxt_wk['start']), dt.date.fromisoformat(nxt_wk['end'])
        summary.update(next_opp=nxt_wk['opp'], next_dates='%s %d–%d' % (e0.strftime('%b'), e0.day, e1.day) if e0.month == e1.month else '%s – %s' % (label(nxt_wk['start'], '%b {d}'), label(nxt_wk['end'], '%b {d}')),
                       next_games_you=round(M.proj(ME, nxt_days)[1], 1), next_games_opp=round(M.proj(NX, nxt_days)[1], 1),
                       next_exp=round(sum(r['p'] for r in B9), 1))


    # --- swap tester: every tracked pickup x every player on your roster, this week and next
    def swap_eval(x, y, dl, opp, c1, c2):
        r = [m for m in ME if m != y] + [x]
        stt = {x: add_start(x)}
        t, g, per = M.proj(r, dl, stt)
        e2 = ev(t, opp, c1, c2)
        dd = []
        for d in dl:
            if P[x]['team'] not in S.get(d, {}) or d < fa_start:
                continue
            lab = label(d, '%a {d}')
            dd.append('%s:%s' % (lab, 'miss' if d < stt[x] or M.avail(x, d, stt) == 0 else ('open' if x in per[d] else 'full')))
        return dict(p=[round(100 * q['p']) for q in e2], exp=round(sum(q['p'] for q in e2), 2), g=round(g, 1), days='|'.join(dd))
    adds = sorted([x for x in FA if P[x]['inj'] != 'O' or (P[x].get('ret') and P[x]['ret'] <= horizon_end)], key=lambda n: -M.val(n))
    weeks_out = {'this': dict(opp=cur_wk['opp'], base=[round(100 * q['p']) for q in B], exp=round(E, 2), g=round(gu, 1))}
    if B9:
        weeks_out['next'] = dict(opp=nxt_wk['opp'], base=[round(100 * q['p']) for q in B9], exp=round(sum(q['p'] for q in B9), 2), g=round(M.proj(ME, nxt_days)[1], 1))
    pairs = {}
    for i, x in enumerate(adds):
        for j, y in enumerate(ME):
            e = {'this': swap_eval(x, y, rem, th, cu, ct)}
            if B9:
                e['next'] = swap_eval(x, y, nxt_days, n9, ZERO, ZERO)
            pairs['%d-%d' % (i, j)] = e
    best = moves[0] if moves else None
    def hot(n):
        g = P[n].get('gl')
        if not g or not g.get('l14') or g['gp14'] < 3 or g['season']['pts'] < 5:
            return None
        a, b = g['season']['pts'], g['l14']['pts']
        return [round(b, 1), round(a, 1)] if b >= 1.2 * a and b - a >= 3 else None

    def pstats(n):
        q = P[n]['s']
        return [round(q['pts'], 1), round(q['reb'], 1), round(q['ast'], 1), round(q['st'], 1), round(q['blk'], 1), round(q['tpm'], 1),
                round(q['fgm'] / q['fga'], 3) if q['fga'] else None, round(q['ftm'] / q['fta'], 3) if q['fta'] else None, round(q['to'], 1), round(q['min'], 1)]
    swaps = dict(cats=[c for c, _ in CATS], weeks=weeks_out, adds_left=left,
                 adds=[dict(n=x, t=P[x]['team'], pos=P[x]['pos'], w=P[x]['owner'].startswith('W'), start=label(add_start(x), '%a {d}'), inj=P[x]['inj'], s=pstats(x)) for x in adds],
                 drops=[dict(n=y, t=P[y]['team'], pos=P[y]['pos'], core=y in CORE, trade=y in TRADE, inj=P[y]['inj'], ret=(label(P[y]['ret'], '%b {d}') if P[y]['inj'] == 'O' and P[y].get('ret') and P[y]['ret'] <= (now.date() + dt.timedelta(14)).isoformat() else None), hot=hot(y), s=pstats(y)) for y in ME],
                 default=[adds.index(best['add']) if best and best['add'] in adds else 0, ME.index(best['drop']) if best and best['drop'] in ME else 0])
    swaps['stat_cols'] = ['PTS', 'REB', 'AST', 'STL', 'BLK', '3PM', 'FG%', 'FT%', 'TO', 'MIN']
    swaps['pairs'] = pairs


    # --- trade tester: everything the page needs to score any N-for-M trade in the browser
    trade = None
    if st.get('teams'):
        eff = max(fa_start, (dt.date.fromisoformat(fa_start) + dt.timedelta(2)).isoformat())  # Yahoo's default 2-day review
        R = [n for n, p in P.items() if p['owner'] in st['teams']]
        # per-game value in z-scores across rostered players (percentages weighted by attempts)
        zc = []
        for _, k in CATS:
            if k in PCT:
                m, a = PCT[k]
                lg = sum(P[n]['s'][m] for n in R) / max(1e-9, sum(P[n]['s'][a] for n in R))
                vals = [P[n]['s'][m] - lg * P[n]['s'][a] for n in R]
            else:
                vals = [P[n]['s'][k] for n in R]
            mu = sum(vals) / len(vals)
            sd = (sum((v - mu) ** 2 for v in vals) / len(vals)) ** 0.5 or 1
            zc.append((k, lg if k in PCT else None, mu, sd))

        def zcat(n):
            q, out = P[n]['s'], []
            for k, lg, mu, sd in zc:
                if k in PCT:
                    m, a = PCT[k]
                    v = q[m] - lg * q[a]
                else:
                    v = q[k]
                out.append(round((-1 if k == 'to' else 1) * (v - mu) / sd, 2))
            return out

        def zval(n):
            return round(sum(zcat(n)), 2)
        fills = [x for x in adds if not P[x]['owner'].startswith('W')][:6]
        dlist = sorted(set(rem) | set(nxt_days))
        trade = dict(
            eff=eff, eff_label=label(eff), fa_start=fa_start, me=me, teams=st['teams'], core=sorted(CORE), tradeable=sorted(TRADE),
            fields=F, cats=[c for c, _ in CATS], slots=SLOTS, adds_left=left, fills=fills,
            standings={t: '%d-%d-%d' % (w, l, tt) for t, w, l, tt in st['standings']},
            weeks=[dict(key='this', opp=cur_wk['opp'], days=rem, cu=cu, ct=ct)] + ([dict(key='next', opp=nxt_wk['opp'], days=nxt_days, cu=ZERO, ct=ZERO)] if nxt_wk else []),
            matchups=league_matchups(st, cur_wk, nxt_wk),
            sched={d: sorted(S.get(d, {})) for d in dlist},
            players={n: dict(o=P[n]['owner'] if n in R else 'FA', t=P[n]['team'], pos=P[n]['pos'], inj=P[n]['inj'], ret=P[n].get('ret'), start=P[n].get('start'),
                             s=[round(P[n]['s'][f], 3) for f in F], z=zval(n), zc=zcat(n), gp=(P[n].get('gl') or {}).get('gp'), hot=hot(n), ps=pstats(n))
                     for n in R + fills})

    # --- patch player tables (schedule + injury fields)
    LU = {d: M.lineup(ME, d) for d in days(max(today, cur_wk['start']), horizon_end)}
    upcoming = [d for d in LU if not done(d) and d >= fa_start]

    def nextgame(team):
        for ds in upcoming:
            if team in S.get(ds, {}):
                return ('Tonight' if ds == today else label(ds)) + ' ' + S[ds][team]
        return None

    def raw(team, dl):
        return sum(1 for d in dl if team in S.get(d, {}))
    this_left = [d for d in upcoming if d <= cur_wk['end']]
    seven = [d for d in days(today, (now.date() + dt.timedelta(6)).isoformat()) if not done(d)]

    def flag(p):
        return 'Out' if p['inj'] == 'O' else 'Day-to-day' if p['inj'] in ('Q', 'GTD', 'DTD') else 'Healthy'

    def patch(r, name, team):
        r['next_game'] = nextgame(team)
        r['games_left_week'] = raw(team, this_left)
        r['games_next_week'] = raw(team, nxt_days)
        if 'games_next7' in r:
            r['games_next7'] = raw(team, seven)
        p = P.get(name)
        if p and inj_ok:
            new = flag(p)
            if r.get('injury_flag') and r['injury_flag'] != new:
                r['injury_summary'] = (p['comment'] or ('%s (ESPN).' % new)) if new != 'Healthy' else 'No longer on the ESPN injury report.'
            r['injury_flag'] = new
            if 'injury' in r:
                r['injury'] = {'O': 'O', 'DTD': 'Q'}.get(p['inj'], '')

    w = load('waivers')
    if w is not None:
        for r in w:
            patch(r, r['player'], r['nba'])
            pos = r['pos'].replace(',', '/')
            out = []
            for d in upcoming:
                if r['nba'] not in S.get(d, {}):
                    continue
                L = LU[d]
                fits = len(L) < 10 and match([elig(P[m]['pos']) for m in L] + [elig(pos)]) == len(L) + 1
                out.append((d, '%s:%s' % (label(d, '%a {d}'), 'open' if fits else 'full')))
            r['game_days'] = '|'.join(x for _, x in out)
            r['open_games_this_week'] = sum(1 for d, x in out if d <= cur_wk['end'] and x.endswith('open'))
            r['open_games_next_week'] = sum(1 for d, x in out if d > cur_wk['end'] and x.endswith('open'))
            if r['player'] in P and P[r['player']]['owner'] not in ('FA',) and not P[r['player']]['owner'].startswith('W'):
                r['availability'] = 'Rostered'
        save('waivers', w)
    for name in ('my_roster', 'trade_targets'):
        t = load(name)
        if t is None:
            continue
        for r in t:
            team = r.get('nba') or (P.get(r['player'], {}).get('team'))
            if team:
                patch(r, r['player'], team)
        save(name, t)

    save('matchup', matchup)
    save('moves', moves)
    save('streaming', stream)
    save('next_week', preview or [])
    save('playoffs', playoffs)
    save('alerts', alerts)
    save('week_summary', [summary])
    save('calendar', cal)
    # --- day-by-day streaming plan for the rest of this week (two levels of churn)
    sp = dict(week=cur_wk['num'], opp=cur_wk['opp'], today=today, moves_used=moves_used, move_limit=st['move_limit'], adds_left=left,
              returns=[dict(player=n, label=label(P[n]['ret'], '%a %b {d}')) for n in ME
                       if P[n]['inj'] == 'O' and P[n].get('ret') and P[n]['ret'] <= horizon_end],
              next_light=[dict(label=label(d, '%a %b {d}'), games=len(S.get(d, {})) // 2) for d in nxt_days if 0 < len(S.get(d, {})) // 2 <= 5])
    # churnable spots: state 'stream' (safe) plus 'stream_bold' (extra); fallback = this week's adds, then lowest value
    free = sorted([n for n in ME if n not in CORE and n not in TRADE and P[n]['inj'] != 'O'], key=M.val)
    safe = [n for n in st.get('stream') or [] if n in free]
    if not safe:
        safe = [n for n in free if n in (st.get('moves_note') or '')][:2]
        safe += [n for n in free if n not in safe][:2 - len(safe)]
    extra = [n for n in st.get('stream_bold') or [] if n in free and n not in safe] or [n for n in free if n not in safe][:1]
    for key, spots in (('safe', safe), ('bold', safe + extra)):
        sp[key] = stream_plan(M, S, ME, FA, rem, th, cu, ct, B, CORE, TRADE, add_start, left, today, fa_start, spots)
    save('swaps', swaps)
    save('stream_plan', sp)
    if trade:
        save('trade', trade)
    try:  # playoff planner page (playoffs.html); never let it break the hourly refresh
        import playoff_plan
        playoff_plan.main(fetch=not fx.fixtures)
    except Exception as e:  # noqa: BLE001
        print('playoff_plan failed:', e)
    write_meta(now, st, through=through, est_days=est_days, logs_ok=logs_ok, nplayers=len(P), inj_ok=inj_ok, box_ok=box_ok)
    print('week %d vs %s: now %s, expected %.1f cats (%.1f with moves), playoff odds %d%%' %
          (cur_wk['num'], cur_wk['opp'], summary['now'], E, plans['any']['exp'], summary['playoff_odds']))


def load(name):
    p = os.path.join(DATA, name + '.json')
    return json.load(open(p)) if os.path.exists(p) else None


def save(name, obj):
    json.dump(obj, open(os.path.join(DATA, name + '.json'), 'w'), ensure_ascii=False, indent=0)


def write_meta(now, st, stale=False, **kw):
    snap = dt.datetime.fromisoformat(st['snapshot_at']).astimezone(ZoneInfo('America/Vancouver'))
    meta = dict(updated=now.astimezone(ZoneInfo('America/Vancouver')).strftime('%a %b %-d, %-I:%M %p PT'),
                updated_iso=now.isoformat(timespec='minutes'),
                league_as_of=snap.strftime('%a %b %-d, %-I:%M %p PT'), league_as_of_iso=snap.isoformat(timespec='minutes'), stale=stale)
    meta.update({k: v for k, v in kw.items() if v is not None})
    save('meta', [meta])


if __name__ == '__main__':
    sys.exit(main())
