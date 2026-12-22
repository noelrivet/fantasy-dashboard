#!/usr/bin/env python3
"""Checks the projection settings in refresh_public.py against this season's real game logs (ESPN).

Prints (1) how well different recent-form weights predict the next week and the next five weeks, and (2) the weekly
spread of every category, for DISP / PCT_SPREAD, plus how strongly categories move together, for decisions.SHARED.
Not part of the hourly refresh. Run it every month or so: python3 scripts/backtest.py [season start, default 2026-10-01]
"""
import collections, concurrent.futures as cf, datetime as dt, json, math, os, random, sys

import refresh_public as R

F = R.F
day = dt.date.fromisoformat
week = dt.timedelta(7)
avg = R.average


def load_logs(start):
    players = [p for p in json.load(open(os.path.join(R.ROOT, 'state', 'league.json')))['players'] if p.get('espn')]
    fx = R.Fetcher()

    def job(p):
        try:
            return p['name'], p['team'], R.fetch_games(fx, p['espn'])
        except Exception as e:  # noqa: BLE001
            print('no log for', p['name'], e)
            return p['name'], p['team'], []
    with cf.ThreadPoolExecutor(8) as pool:
        return {n: (t, [(day(d), g) for d, g in gs if d >= start and g['min'] > 0]) for n, t, gs in pool.map(job, players)}


def split(g, c):
    return [s for d, s in g if d < c], [s for d, s in g if c - 2 * week <= d < c]


def form_test(logs, cuts, horizon):
    rows = []
    for _, g in logs.values():
        for c in cuts:
            past, rec = split(g, c)
            fut = [s for d, s in g if c <= d < c + dt.timedelta(horizon)]
            if len(past) >= 5 and len(fut) >= (2 if horizon < 20 else 6):
                rows.append((avg(past), avg(rec) if rec else None, len(rec), avg(fut), len(fut)))
    fields = [f for f in F if f not in ('fga', 'fta', 'tpa', 'dd', 'td')]
    flat = lambda w: (lambda s, r, k: {f: (1 - w(k)) * s[f] + w(k) * r[f] for f in F} if r else s)
    ways = [('in use', R.forecast), ('50/50 blend', flat(lambda k: .5 if k >= 2 else 0))]
    ways += [('flat K = %d' % K, flat(lambda k, K=K: k / (k + K))) for K in (6, 10, 20, 30)] + [('last 14 days', flat(lambda k: 1))]
    groups = [('everyone', rows)] + [(lab, [q for q in rows if q[1] and q[2] >= 4 and ok(q[1]['min'] - q[0]['min'])]) for lab, ok in
                                     (('minutes up 3+', lambda x: x >= 3), ('steady', lambda x: abs(x) < 3), ('minutes down 3+', lambda x: x <= -3))]

    def err(way, rs):
        t = collections.Counter()
        for s, r, k, a, n in rs:
            p = way(s, r, k)
            for f in fields:
                t[f] += n * (p[f] - a[f]) ** 2
        return t
    print('\nForecasting the next %d days, error vs season average = 1' % horizon)
    print('  %-14s' % '' + ''.join('%22s' % ('%s (%d)' % (g, len(rs))) for g, rs in groups))
    for lab, way in ways:
        out = []
        for _, rs in groups:
            t, base = err(way, rs), err(lambda s, r, k: s, rs)
            out.append(sum(t[f] / base[f] for f in fields) / len(fields))
        print('  %-14s' % lab + ''.join('%22.3f' % x for x in out))


def spread_test(logs, cuts, teams=400):
    rng = random.Random(1)
    played = collections.defaultdict(set)
    for t, g in logs.values():
        played[t].update(d for d, _ in g)
    cats = [k for _, k in R.CATS if k not in R.PCT]
    sq, tot, pz, miss = collections.Counter(), collections.Counter(), collections.defaultdict(list), []
    for c in cuts:
        pr = {}
        for n, (t, g) in logs.items():
            past, rec = split(g, c)
            before = [d for d in played[t] if d < c]
            # healthy going in: he played in his team's last game
            if len(past) < 5 or not rec or max(d for d, _ in g if d < c) < max(before):
                continue
            p = R.forecast(avg(past), avg(rec), len(rec))
            k = sum(1 for d in played[t] if c <= d < c + week)
            pr[n] = ({f: k * p[f] for f in F}, {f: sum(q[f] for d, q in g if c <= d < c + week) for f in F})
        if len(pr) < 26:
            continue
        names = sorted(pr)
        for _ in range(teams):
            pick = rng.sample(names, 26)
            (pa, pb), (qa, qb) = [[{f: sum(pr[n][i][f] for n in side) for f in F} for side in (pick[:13], pick[13:])] for i in (0, 1)]
            e = {f: (qa[f] - qb[f]) - (pa[f] - pb[f]) for f in cats}
            miss.append(e)
            for f in cats:
                sq[f] += e[f] ** 2
                tot[f] += pa[f] + pb[f]
            for k, (m, a) in R.PCT.items():
                u, v = pa[m] / pa[a], pb[m] / pb[a]
                pz[k].append(((qa[m] / qa[a] - qb[m] / qb[a]) - (u - v)) ** 2 / (u * (1 - u) / pa[a] + v * (1 - v) / pb[a]))
    print('\nWeekly spread (measured / in use)')
    for f in cats:
        print('  %-4s %.2f / %.2f' % (f, sq[f] / tot[f], R.DISP[f]))
    for k, v in pz.items():
        print('  %-4s %.2f / %.2f' % (k, math.sqrt(sum(v) / len(v)), R.PCT_SPREAD))
    C = {(f, g): sum(e[f] * e[g] for e in miss) / math.sqrt(sq[f] * sq[g]) for f in cats for g in cats}
    load = dict.fromkeys(cats, .6)
    for _ in range(200):
        for f in cats:
            load[f] = sum(C[f, g] * load[g] for g in cats if g != f) / sum(load[g] ** 2 for g in cats if g != f)
    print('\nShared good-week factor:', {f: round(v, 2) for f, v in load.items()}, '(turnovers count against you, so flip the sign)')


def main():
    logs = load_logs(sys.argv[1] if len(sys.argv) > 1 else '2026-10-01')
    alld = [d for _, g in logs.values() for d, _ in g]
    cuts, c = [], min(alld) + dt.timedelta(24)
    while c + week <= max(alld) + dt.timedelta(1):
        cuts.append(c)
        c += week
    print('%d players, %s to %s, %d test weeks' % (len(logs), min(alld), max(alld), len(cuts)))
    form_test(logs, cuts, 7)
    form_test(logs, cuts, 35)
    spread_test(logs, cuts)


if __name__ == '__main__':
    main()
