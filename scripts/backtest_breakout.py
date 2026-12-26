#!/usr/bin/env python3
"""Checks breakout.py on this season: stand on a past day, use only earlier games, compare with each player's next games.

Who is out is taken from the next box score, standing in for that evening's injury report.
Run by hand: python3 scripts/backtest_breakout.py
"""
import sys
import boxlog, breakout as B
import decisions as D
import refresh_public as R

NEXT = 4


def rows(step=3, first='2026-11-16', last='2026-12-18'):
    games = boxlog.load()
    full = B.League(games)
    out = []
    for ds in list(R.days(first, last))[::step]:
        L = B.League([g for g in games if g[0] < ds])
        big = sorted(L.logs, key=lambda i: -L.season(i)['min'] * (len(L.logs[i]) >= 8))[:200]
        P = {i: dict(s=L.season(i)) for i in L.logs}
        zs = D.z_scale(P, big, R.CATS, R.PCT)
        z = lambda q: sum(D.z_vec(q, zs, R.PCT))
        for t in L.team_games:
            nxt = next(((d, r) for d, r in full.team_games[t] if d >= ds), None)
            if not nxt:
                continue
            gone = {i for i in L.rotation(t) if i not in nxt[1]}
            for i, q in B.project(L, t, gone).items():
                fut = [g for d, tt, g in full.logs[i] if d >= ds][:NEXT]
                if len(fut) < 3 or len(L.logs[i]) < 6:
                    continue
                act = {f: sum(g[f] for g in fut) / len(fut) for f in B.F}
                s, l5 = L.season(i), L.recent(i, 5)
                l14 = L.recent(i, 6)
                out.append(dict(ds=ds, i=i, name=L.name[i], s=s, l5=l5, old=R.forecast(s, l14, 6), new=q['line'], act=act, filled=q['filled'],
                                zs=z(s), zn=z(q['line']), za=z(act), flag=B.flagged(s, q['line'], z)))
    return out


def rmse(rs, k, f):
    return (sum((r[k][f] - r['act'][f]) ** 2 for r in rs) / len(rs)) ** .5


if __name__ == '__main__':
    rs = rows()
    print(len(rs), 'player-days')
    for lab, sel in (('everyone', rs), ('minutes expected to rise 5+', [r for r in rs if r['new']['min'] - r['s']['min'] >= 5]),
                     ('fresh injury (3+ min handed out)', [r for r in rs if r['filled'] >= 3])):
        print('\n%s (n=%d): typical miss' % (lab, len(sel)))
        for k, nm in (('s', 'season average'), ('l5', 'last 5 games'), ('old', 'current dashboard blend'), ('new', 'breakout model')):
            print('  %-26s min %.2f  pts %.2f  reb %.2f  ast %.2f' % ((nm,) + tuple(rmse(sel, k, f) for f in ('min', 'pts', 'reb', 'ast'))))
        print('  minutes: season %.1f, model %.1f, actual %.1f' % tuple(sum(r[k]['min'] for r in sel) / len(sel) for k in ('s', 'new', 'act')))

    # would-be free agents: everyone outside the best 110 that day
    fringe = []
    for ds in sorted({r['ds'] for r in rs}):
        fringe += sorted([r for r in rs if r['ds'] == ds], key=lambda r: -r['zs'])[110:]
    print('\nLikely free agents, next %d games against their season average' % NEXT)
    for lab, sel in (('on the watch list', [r for r in fringe if r['flag']]), ('not on it', [r for r in fringe if not r['flag']])):
        up = [r['act']['min'] - r['s']['min'] for r in sel]
        print('  %-18s n=%-5d minutes %+.1f  points %+.1f  3+ more minutes %.0f%%  better overall %.0f%%' % (
            lab, len(sel), sum(up) / len(up), sum(r['act']['pts'] - r['s']['pts'] for r in sel) / len(sel), 100 * sum(u >= 3 for u in up) / len(up), 100 * sum(r['za'] > r['zs'] for r in sel) / len(sel)))
