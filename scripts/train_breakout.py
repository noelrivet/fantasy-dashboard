#!/usr/bin/env python3
"""Learns what came before big stat jumps, from past seasons' box scores, and writes state/breakout_model.json.

Run by hand (needs numpy and scikit-learn):
    python3 scripts/train_breakout.py fetch /tmp/hist     # last two seasons, about a minute
    python3 scripts/train_breakout.py train /tmp/hist     # train on them, test on this season
The hourly refresh only reads the small model file and needs no packages.
"""
import concurrent.futures as cf, json, os, sys
import boxlog, breakout as B, refresh_public as R

SEASONS = {'2025': ('2024-10-22', '2025-04-13'), '2026': ('2025-10-21', '2026-04-12')}


def fetch(folder):
    fx = R.Fetcher()

    def job(a):
        path, ds = a
        if not os.path.exists(path):
            g = boxlog.fetch_day(fx, ds, R.SITE, R.stat_line, R.ESPN2YAHOO, R.et_date)
            if g is not None:
                json.dump(g, open(path, 'w'))
    for s, (a, b) in SEASONS.items():
        os.makedirs(os.path.join(folder, s), exist_ok=True)
        with cf.ThreadPoolExecutor(8) as pool:
            list(pool.map(job, [(os.path.join(folder, s, d + '.json'), d) for d in R.days(a, b)]))


def day_rows(args):
    games, dates = args
    full, out = B.League(games), []
    for ds in dates:
        L = B.League([g for g in games if g[0] < ds])
        for t in list(L.team_games):
            nxt = next(((d, r) for d, r in full.team_games[t] if d >= ds), None)
            if not nxt or len(L.team_games[t]) < 8:
                continue
            gone = {i for i in L.rotation(t) if i not in nxt[1]}
            for i, q in B.project(L, t, gone).items():
                fut = [g for d, _, g in full.logs[i] if d >= ds][:B.JUMP_GAMES]
                if len(L.logs[i]) < 6 or len(fut) < B.JUMP_GAMES or i not in nxt[1]:
                    continue
                y, act = B.production(L.season(i)), sum(B.production(g) for g in fut) / len(fut)
                out.append(dict(ds=ds, i=i, name=L.name[i], x=B.features(L, i, q, gone), y=y, act=act, jump=int(act >= B.JUMP_SHARE * y and act - y >= B.JUMP_POINTS)))
    return out


def rows(folder, step=2):
    games = boxlog.load(folder=folder)
    dates = sorted({g[0] for g in games})[20::step]
    with cf.ProcessPoolExecutor(4) as pool:
        return [r for part in pool.map(day_rows, [(games, dates[k::4]) for k in range(4)]) for r in part]


def fringe(rs, best=110):
    """Would-be free agents with a real role: outside the best 110 that day, 18+ minutes expected."""
    out = []
    for ds in sorted({r['ds'] for r in rs}):
        out += sorted([r for r in rs if r['ds'] == ds], key=lambda r: -r['y'])[best:]
    return [r for r in out if r['x']['min_season'] + r['x']['min_gain'] >= B.MIN_MINUTES]


def train(folder):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    past = [rows(os.path.join(folder, s), 3) for s in SEASONS]
    names = list(past[0][0]['x'])
    X = lambda rs: np.array([[r['x'][f] for f in names] for r in rs])

    def fit(rs):
        x, y = X(rs), np.array([r['jump'] for r in rs])
        mu, sd = x.mean(0), x.std(0) + 1e-9
        m = LogisticRegression(C=.1, max_iter=2000).fit((x - mu) / sd, y)
        return dict(features=names, mean=mu.round(4).tolist(), scale=sd.round(4).tolist(), coef=m.coef_[0].round(4).tolist(), intercept=round(float(m.intercept_[0]), 4))

    def score(model, rs, label):
        fr = fringe(rs)
        hit = lambda sel: round(100 * sum(r['jump'] for r in sel) / max(1, len(sel)))
        hi = [r for r in fr if B.chance(model, r['x']) >= .3]
        res = dict(n=len(fr), base=hit(fr), n30=len(hi), hit30=hit(hi))
        print(label, res)
        for a, b in ((0, .05), (.05, .1), (.1, .2), (.2, .3), (.3, .5), (.5, 1)):
            sel = [r for r in fr if a <= B.chance(model, r['x']) < b]
            print('   said %2.0f-%2.0f%%: happened %3d%% of %d' % (100 * a, 100 * b, hit(sel), len(sel)))
        return res
    score(fit(past[0]), past[1], 'learn 2024-25, test 2025-26')
    model = fit(past[0] + past[1])
    model['test'] = score(model, rows(boxlog.BOX, 2), 'learn both, test this season')
    print('\nWhat came before big jumps (both past seasons, would-be free agents)')
    fr = fringe(past[0]) + fringe(past[1])
    for lab, f in (('everyone', lambda x: True), ('expected minutes up 6+', lambda x: x['min_gain'] >= 6), ('new starter (last 3, rarely before)', lambda x: x['start3'] == 1 and x['start_rate'] < .35),
                   ('60+ rotation minutes out', lambda x: x['out_min'] >= 60), ('production hot over last 5 (+5), minutes flat', lambda x: x['prod5'] >= 5 and abs(x['min5']) < 2),
                   ('expected minutes up 6+ and 60+ minutes out', lambda x: x['min_gain'] >= 6 and x['out_min'] >= 60), ('hot shooting over last 5 only', lambda x: x['luck5'] >= 10 and x['min5'] < 2)):
        sel = [r for r in fr if f(r['x'])]
        print('  %-46s %3.0f%% of %d' % (lab, 100 * sum(r['jump'] for r in sel) / len(sel), len(sel)))
    json.dump(model, open(os.path.join(boxlog.ROOT, 'state', 'breakout_model.json'), 'w'), indent=1)


if __name__ == '__main__':
    dict(fetch=fetch, train=train)[sys.argv[1]](sys.argv[2])
