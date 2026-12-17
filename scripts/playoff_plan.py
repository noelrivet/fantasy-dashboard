#!/usr/bin/env python3
"""Playoff planner data (data/playoff_plan.json) for playoffs.html.

Uses the real NBA schedule for the fantasy playoff weeks (ESPN scoreboard, cached in
state/playoff_schedule.json), the current player values in data/trade.json and the
roster tags in data/tags.json. Called at the end of refresh_public.py; can also run alone:
    python3 scripts/playoff_plan.py
"""
import datetime as dt, glob, itertools, json, os, sys, urllib.request
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
E2Y = {'NY': 'NYK', 'SA': 'SAS', 'GS': 'GSW', 'NO': 'NOP', 'UTAH': 'UTA', 'WSH': 'WAS'}
# Yahoo league settings: "6 teams - Week 20, 21 and 22 (ends Sunday, Apr 4)", trade end date March 4, 2027
WEEKS = [dict(num=20, start='2027-03-15', end='2027-03-21', label='Round 1'),
         dict(num=21, start='2027-03-22', end='2027-03-28', label='Semifinal'),
         dict(num=22, start='2027-03-29', end='2027-04-04', label='Final')]
DEADLINE = '2027-03-04'
CACHE = os.path.join(ROOT, 'state', 'playoff_schedule.json')


def get_json(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'fantasy-dashboard-refresh/1.0'})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def load_schedule(fetch=True):
    """-> {date: {team: 'vs OPP' | '@ OPP'}}; refreshes the cache from ESPN when it can."""
    cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
    if fetch:
        d0, d1 = dt.date.fromisoformat(WEEKS[0]['start']), dt.date.fromisoformat(WEEKS[-1]['end'])
        new = {}
        try:
            for i in range((d1 - d0).days + 1):
                ds = (d0 + dt.timedelta(i)).isoformat()
                sb = get_json('https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=' + ds.replace('-', ''))
                new[ds] = {}
                for ev in sb.get('events', []):
                    c = {x['homeAway']: E2Y.get(x['team']['abbreviation'], x['team']['abbreviation']) for x in ev['competitions'][0]['competitors']}
                    if len(c) == 2:
                        new[ds][c['home']] = 'vs ' + c['away']; new[ds][c['away']] = '@ ' + c['home']
            if sum(len(v) for v in new.values()) > 100:
                cache = new
                json.dump(cache, open(CACHE, 'w'), indent=0, sort_keys=True)
        except Exception as e:  # noqa: BLE001
            print('playoff_plan: schedule fetch failed, using cache:', e)
    return cache


def main(fetch=True):
    REPO = ROOT; OUT = os.path.join(ROOT, 'data', 'playoff_plan.json')
    S = load_schedule(fetch)
    if not S:
        print('playoff_plan: no schedule'); return 1
    DAYS = sorted(S)
    for w in WEEKS: w['days'] = [d for d in DAYS if w['start'] <= d <= w['end']]
    T = json.load(open(REPO + '/data/trade.json'))
    TAGS = json.load(open(REPO + '/data/tags.json'))
    P = T['players']; ME = T['me']; SLOTS = T['slots']
    def elig(pos):
        ps = set(pos.split('/')); e = set(ps) | {'Util'}
        if ps & {'PG', 'SG'}: e.add('G')
        if ps & {'SF', 'PF'}: e.add('F')
        return e
    def lineup(names):
        """greedy by value with max matching: returns set of starters"""
        names = sorted(names, key=lambda n: -P[n]['z'])
        owner = [-1] * len(SLOTS); E = [elig(P[n]['pos']) for n in names]; start = set()
        for i in range(len(names)):
            snap = owner[:]
            def aug(i, seen):
                for j, s in enumerate(SLOTS):
                    if s in E[i] and not seen[j]:
                        seen[j] = True
                        if owner[j] < 0 or aug(owner[j], seen):
                            owner[j] = i; return True
                return False
            if aug(i, [False] * len(SLOTS)): start.add(names[i])
            else: owner[:] = snap
        return start
    K = 5.0
    def val(n): return max(0.5, P[n]['z'] + K)
    def team_eval(roster):
        out = {'days': {}, 'score': 0.0}
        for d in DAYS:
            playing = [n for n in roster if P[n]['t'] in S[d]]
            st = lineup(playing)
            out['days'][d] = dict(playing=playing, start=sorted(st), sit=[n for n in playing if n not in st])
            out['score'] += sum(val(n) for n in st)
        return out
    rosters = {t: sorted([n for n, p in P.items() if p['o'] == t and not (t == ME and TAGS.get(n) == 'drop')], key=lambda n: -P[n]['z'])[:15] for t in T['teams']}  # everyone healthy by March, 15 roster spots
    # league comparison per week
    league = []
    for t, r in rosters.items():
        ev = team_eval(r)
        league.append(dict(team=t, me=t == ME, weeks=[sum(len(ev['days'][d]['start']) for d in w['days']) for w in WEEKS],
                           games=[sum(len(ev['days'][d]['playing']) for d in w['days']) for w in WEEKS]))
    for wi in range(3):
        order = sorted(league, key=lambda x: -x['weeks'][wi])
        for i, x in enumerate(order): x.setdefault('rank', [0, 0, 0])[wi] = i + 1
    league.sort(key=lambda x: -sum(x['weeks']))
    mine = [n for n in rosters[ME] if TAGS.get(n) != 'drop']; dropped = [n for n, p in P.items() if p['o'] == ME and TAGS.get(n) == 'drop']; ev = team_eval(mine)
    nights = []
    for d in DAYS:
        e = ev['days'][d]; n_play = len(e['playing']); n_start = len(e['start'])
        nights.append(dict(teams=sorted(S[d]), d=d, dow=dt.date.fromisoformat(d).strftime('%a')[0:2], dn=int(d[-2:]), nba=len(S[d]) // 2,
                           playing=n_play, start=n_start, empty=10 - n_start, sit=e['sit']))
    def team_games(team, days): return sum(1 for d in days if team in S[d])
    def b2b(team):
        return sum(1 for a, b in zip(DAYS, DAYS[1:]) if team in S[a] and team in S[b])
    players = []
    for n in sorted(mine, key=lambda n: -P[n]['z']):
        p = P[n]
        cells = []
        for d in DAYS:
            if p['t'] not in S[d]: cells.append('')
            elif n in ev['days'][d]['start']: cells.append('S')
            else: cells.append('B')
        players.append(dict(name=n, team=p['t'], pos=p['pos'], z=p['z'], tag=TAGS.get(n, ''), cells=cells,
                            opp=[S[d].get(p['t'], '') for d in DAYS],
                            wk=[team_games(p['t'], w['days']) for w in WEEKS],
                            starts=[sum(1 for d in w['days'] if n in ev['days'][d]['start']) for w in WEEKS], b2b=b2b(p['t'])))
    # NBA team games per week
    teams = sorted({t for d in DAYS for t in S[d]})
    light = [d for d in DAYS if len(S[d]) // 2 <= 7]
    nba = sorted([dict(t=t, wk=[team_games(t, w['days']) for w in WEEKS], light=sum(1 for d in light if t in S[d])) for t in teams], key=lambda x: (-sum(x['wk']), -x['light']))
    HS = {}
    for f in glob.glob(REPO + '/data/*.json'):
        try: j = json.load(open(f))
        except Exception: continue
        rows = j if isinstance(j, list) else (j.get('data') if isinstance(j, dict) and isinstance(j.get('data'), list) else [])
        for r in rows:
            if isinstance(r, dict) and r.get('headshot') and r.get('player'): HS.setdefault(r['player'], r['headshot'])
    # trades
    def starts_by_week(e): return [sum(len(e['days'][d]['start']) for d in w['days']) for w in WEEKS]
    base = ev['score']; base_w = starts_by_week(ev)
    STREAM = '__stream__'
    def eval_with_stream(r):
        e = team_eval(r)
        # one open roster spot streamed: on each night with an empty slot, a replacement-level FA (z ~ -4) fills it
        add = 0; filled = []
        for d in DAYS:
            if len(e['days'][d]['start']) < 10: add += 1.0; filled.append(d)
        return e, e['score'] + add, filled
    give_pool = [n for n in mine if TAGS.get(n) in ('trade', 'drop', 'hold')]
    rivals = {q: pq for q, pq in P.items() if not (pq['o'] in (ME, 'FA') or pq['o'].startswith('W'))}
    one = []
    for g in give_pool:
        for q, pq in rivals.items():
            if not (P[g]['z'] - 1.0 <= pq['z'] <= P[g]['z'] + 1.0): continue
            e2 = team_eval([x for x in mine if x != g] + [q]); w2 = starts_by_week(e2)
            ds = sum(w2) - sum(base_w)
            if ds >= 1 and e2['score'] > base:
                one.append(dict(kind='1for1', give=[g], get=q, owner=pq['o'], starts=ds, dw=[w2[i] - base_w[i] for i in range(3)], gain=round(e2['score'] - base, 1)))
    one.sort(key=lambda c: (-c['starts'], -c['gain']))
    two = []
    for g1, g2 in itertools.combinations(give_pool, 2):
        for q, pq in rivals.items():
            if pq['z'] > max(P[g1]['z'], P[g2]['z']) + 1.5: continue
            e2, sc, filled = eval_with_stream([x for x in mine if x not in (g1, g2)] + [q]); w2 = starts_by_week(e2)
            streams = [sum(1 for d in filled if d in w['days']) for w in WEEKS]
            ds = sum(w2) + sum(streams) - sum(base_w)
            if ds >= 3:
                two.append(dict(kind='2for1', give=[g1, g2], get=q, owner=pq['o'], starts=ds, streams=streams,
                                dw=[w2[i] + streams[i] - base_w[i] for i in range(3)], gain=round(sc - base, 1)))
    two.sort(key=lambda c: (-c['gain'], -c['starts']))
    def pickn(lst, n):
        out, ug, uq = [], {}, set()
        for c in lst:
            if c['get'] in uq or any(ug.get(g, 0) >= 1 for g in c['give']): continue
            out.append(c); uq.add(c['get'])
            for g in c['give']: ug[g] = ug.get(g, 0) + 1
            if len(out) == n: break
        return out
    pick = pickn(one, 2); pick += [c for c in pickn([c for c in two if c['get'] not in {x['get'] for x in pick}], 2)]
    for c in pick:
        q = P[c['get']]; c.update(tq=q['t'], posq=q['pos'], zq=q['z'], wq=[team_games(q['t'], w['days']) for w in WEEKS],
                                 zg=[P[g]['z'] for g in c['give']], tg=[P[g]['t'] for g in c['give']], tags=[TAGS.get(g) for g in c['give']])
        zg = [sum(P[g]['zc'][i] for g in c['give']) / (1 if c['kind'] == '1for1' else 1) for i in range(len(T['cats']))]
        c['_d'] = [(T['cats'][i], q['zc'][i] - (zg[i] if c['kind'] == '1for1' else max(P[g]['zc'][i] for g in c['give']))) for i in range(len(T['cats'])) if T['cats'][i] not in ('MIN', 'FGM', 'FTM', 'TD')]
    CATS = T['cats']
    for c in pick:
        diff = sorted(c.pop('_d'), key=lambda x: -x[1])
        c['plus'] = [k for k, v in diff[:3] if v > 0.15]; c['minus'] = [k for k, v in diff[::-1][:2] if v < -0.15]
    for p in players: p['hs'] = HS.get(p['name'])
    for c in pick: c['hs'] = HS.get(c['get']); c['hsg'] = [HS.get(g) for g in c['give']]
    out = dict(light=light, generated=dt.datetime.now().isoformat(timespec='minutes'), deadline=DEADLINE, weeks=[{k: v for k, v in w.items()} for w in WEEKS],
               days=DAYS, nights=nights, players=players, league=league, nba=nba, trades=pick, dropped=dropped,
               totals=dict(starts=[sum(n['start'] for n in nights if n['d'] in w['days']) for w in WEEKS],
                           empty=[sum(n['empty'] for n in nights if n['d'] in w['days']) for w in WEEKS],
                           sit=[sum(len(n['sit']) for n in nights if n['d'] in w['days']) for w in WEEKS]))
    json.dump(out, open(OUT, 'w'), indent=1)
    print('playoff_plan: starts', out['totals']['starts'], 'trades', len(pick))

    return 0


if __name__ == '__main__':
    sys.exit(main('--no-fetch' not in sys.argv))
