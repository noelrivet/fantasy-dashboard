#!/usr/bin/env python3
"""Decision support for the dashboard: what each move is worth beyond this week.

Used by refresh_public.py. Everything is measured in one unit, expected category wins, so a one-night streamer,
a season-long pickup and a forced drop can be compared directly:

    total = change this week + change next week + weeks left after that x change in a typical week

"Typical week" (Season) puts every team's healthy top roster on the NBA schedule we know (next week plus the three
fantasy playoff weeks) and scores it against each rival. A roster slot is never worth less than a replacement-level
free agent, so dropping a player who is no better than the waiver wire costs nothing and dropping a good one does.
"""
import bisect, datetime as dt, math, random

PLAYOFF_WEEKS = [('2027-03-15', '2027-03-21'), ('2027-03-22', '2027-03-28'), ('2027-03-29', '2027-04-04')]
# How strongly each category moves with a team's overall week (games played, minutes). Counting categories rise and fall
# together, which makes single-week results streakier than 15 independent coin flips.
# Loadings measured by scripts/backtest.py.
SHARED = {'min': .9, 'fgm': .9, 'ftm': .6, 'tpm': .65, 'pts': .9, 'reb': .7, 'ast': .65, 'st': .45, 'blk': .3, 'to': -.55, 'dd': .4, 'td': .2}


def z_scale(P, pool, cats, pct):
    """Mean and spread of every category over the rostered players (percentages weighted by attempts)."""
    out = []
    for _, k in cats:
        lg = None
        if k in pct:
            m, a = pct[k]
            lg = sum(P[n]['s'][m] for n in pool) / max(1e-9, sum(P[n]['s'][a] for n in pool))
            vals = [P[n]['s'][m] - lg * P[n]['s'][a] for n in pool]
        else:
            vals = [P[n]['s'][k] for n in pool]
        mu = sum(vals) / len(vals)
        sd = (sum((v - mu) ** 2 for v in vals) / len(vals)) ** 0.5 or 1
        out.append((k, lg, mu, sd))
    return out


def z_vec(q, scale, pct):
    out = []
    for k, lg, mu, sd in scale:
        v = q[pct[k][0]] - lg * q[pct[k][1]] if k in pct else q[k]
        out.append((-1 if k == 'to' else 1) * (v - mu) / sd)
    return out


class Season:
    """Typical-week strength of every team, and what a roster change does to it."""

    def __init__(self, P, S, elig, seat, ev, fields, teams, free, known_days, playoff_sched, last_day, today, size, slots=10):
        self.P, self.seat, self.ev, self.F = P, seat, ev, fields
        self.size, self.slots = size, slots
        self.sched = {d: set(S.get(d, {})) for d in known_days}
        self.po_days = [[d for d in sorted(playoff_sched) if a <= d <= b] for a, b in PLAYOFF_WEEKS]
        for d, t in playoff_sched.items():
            self.sched[d] = set(t)
        self.weeks = ([list(known_days)] if known_days else []) + [w for w in self.po_days if w]
        self.days = [d for w in self.weeks for d in w]
        end = dt.date.fromisoformat(last_day)
        span = max(1, (end - dt.date.fromisoformat(today)).days)
        self.share = {}
        for n, p in P.items():
            if p['inj'] != 'O':
                self.share[n] = 1.0
            elif p.get('ret'):
                self.share[n] = max(0.0, min(1.0, (end - dt.date.fromisoformat(p['ret'])).days / span))
            else:
                self.share[n] = 0.0
        self.E = {n: elig(p['pos']) for n, p in P.items()}
        # replacement level: the average of the best ten healthy free agents, not the single best one
        pool = sorted([n for n in free if P[n]['inj'] != 'O'], key=lambda n: -P[n]['z'])[:10]
        self.repl = {f: sum(P[n]['s'][f] for n in pool) / len(pool) for f in fields} if pool else None
        self.repl_z = sum(P[n]['z'] for n in pool) / len(pool) if pool else -99
        self.cache, self.ecache = {}, {}
        self.teams = {t: [n for n, p in P.items() if p['owner'] == t] for t in teams}
        self.base = {t: self.week(self.best(r)) for t, r in self.teams.items()}

    def best(self, roster):
        """The `size` players worth keeping, long-term injuries last."""
        worth = lambda n: self.share[n] * (self.P[n]['z'] - self.repl_z)
        keep = sorted([n for n in roster if worth(n) > 0], key=lambda n: -worth(n))[:self.size]
        return keep

    def totals(self, keep, days):
        spare = self.size - len(keep)
        order = sorted(keep, key=lambda n: -self.P[n]['z'])
        starts, fill = dict.fromkeys(order, 0), 0.0
        for d in days:
            on = self.sched[d]
            up = [n for n in order if self.P[n]['team'] in on]
            used = self.seat([self.E[n] for n in up])
            for i in used:
                starts[up[i]] += 1
            # empty roster spots hold replacement-level free agents, who play as often as everyone else
            fill += min(self.slots - len(used), spare * len(on) / 30.0)
        parts = [(self.P[n]['s'], c * self.share[n]) for n, c in starts.items() if c]
        if self.repl and fill:
            parts.append((self.repl, fill))
        return {f: sum(q[f] * c for q, c in parts) for f in self.F}

    def week(self, keep):
        key = tuple(sorted(keep))
        if key not in self.cache:
            n = max(1, len(self.weeks))
            self.cache[key] = {f: v / n for f, v in self.totals(keep, self.days).items()}
        return self.cache[key]

    def p(self, a, b, zero):
        return [r['p'] for r in self.ev(a, b, zero, zero)]

    def exp(self, team, roster=None):
        """Average categories won in a typical week against each other team. A fringe player only counts if he beats
        streaming his spot, so swapping one fringe player for another is worth about nothing."""
        keep = self.best(self.teams[team] if roster is None else roster)
        top = self._exp(team, keep)
        for _ in range(3):
            tries = [[m for m in keep if m != n] for n in keep[-6:]]
            nxt = max(tries, key=lambda k: self._exp(team, k), default=keep)
            if self._exp(team, nxt) <= top:
                break
            keep, top = nxt, self._exp(team, nxt)
        return top

    def _exp(self, team, keep):
        key = (team, tuple(sorted(keep)))
        if key not in self.ecache:
            zero = dict.fromkeys(self.F, 0.0)
            us = self.week(keep)
            rivals = [t for t in self.teams if t != team]
            self.ecache[key] = sum(sum(self.p(us, self.base[t], zero)) for t in rivals) / max(1, len(rivals))
        return self.ecache[key]

    def by_cat(self, team):
        zero = dict.fromkeys(self.F, 0.0)
        rivals = [t for t in self.teams if t != team]
        cols = [self.p(self.base[team], self.base[t], zero) for t in rivals]
        return [sum(c[i] for c in cols) / len(cols) for i in range(len(cols[0]))]


# ---------------------------------------------------------------- simulation
def _inv(p):
    """Normal quantile by bisection on erf (only called a few thousand times)."""
    p = min(1 - 1e-6, max(1e-6, p))
    lo, hi = -6.0, 6.0
    for _ in range(40):
        mid = (lo + hi) / 2
        if 0.5 * (1 + math.erf(mid / 2 ** 0.5)) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def win_dist(ps, keys):
    """Distribution of categories won (0..15) from per-category chances, with a shared good-week/bad-week factor."""
    nodes = [(-2.0, .054), (-1.5, .130), (-1.0, .242), (-0.5, .352), (0.0, .399), (0.5, .352), (1.0, .242), (1.5, .130), (2.0, .054)]
    tw = sum(w for _, w in nodes)
    a = [_inv(p) for p in ps]
    out = [0.0] * (len(ps) + 1)
    for z, w in nodes:
        d = [1.0]
        for x, k in zip(a, keys):
            lam = SHARED.get(k, 0.0)
            q = 0.5 * (1 + math.erf((x + lam * z) / math.sqrt(1 - lam * lam) / 2 ** 0.5))
            nd = [0.0] * (len(d) + 1)
            for i, v in enumerate(d):
                nd[i] += v * (1 - q)
                nd[i + 1] += v * q
            d = nd
        for i, v in enumerate(d):
            out[i] += v * w / tw
    return out


def simulate(teams, me, now_pairs, next_pairs, typical, playoff, later, spots, n=20000, seed=7):
    """Season and bracket simulation.

    teams: [[name, w, l, t], ...]; *_pairs: [(a, b, dist)] with dist = P(a wins k categories); typical[(a, b)] and
    playoff[round][(a, b)] likewise. Top two seeds get a bye when six teams qualify. Ties go to the higher seed.
    """
    rng = random.Random(seed)

    def cum(d):
        s, out = 0.0, []
        for v in d:
            s += v
            out.append(s)
        return out
    C = {k: cum(v) for k, v in typical.items()}
    CP = [{k: cum(v) for k, v in r.items()} for r in playoff]
    draw = lambda c: min(len(c) - 1, bisect.bisect_left(c, rng.random() * c[-1]))
    N1, N2 = [(a, b, cum(d)) for a, b, d in now_pairs], [(a, b, cum(d)) for a, b, d in next_pairs]
    names = [t[0] for t in teams]
    made, bye, title, seeds = ({t: 0 for t in names} for _ in range(4))
    ncat = len(next(iter(typical.values()))) - 1
    for _ in range(n):
        W = {t: w + 0.5 * tt for t, w, l, tt in teams}
        for a, b, c in N1 + N2:
            k = draw(c)
            W[a] += k
            W[b] += ncat - k
        for _ in range(later):
            ts = names[:]
            rng.shuffle(ts)
            for a, b in zip(ts[::2], ts[1::2]):
                k = draw(C[a, b])
                W[a] += k
                W[b] += ncat - k
        order = sorted(names, key=lambda t: -W[t] - rng.random() * 1e-3)
        for i, t in enumerate(order):
            seeds[t] += i + 1
            made[t] += i < spots
        rank = {t: i for i, t in enumerate(order)}

        def play(a, b, rnd):
            if rank[a] > rank[b]:
                a, b = b, a
            return a if 2 * draw(CP[rnd][a, b]) >= ncat else b
        s = order[:spots]
        if spots == 6:
            bye[s[0]] += 1
            bye[s[1]] += 1
            field = sorted([s[0], s[1], play(s[2], s[5], 0), play(s[3], s[4], 0)], key=rank.get)
        elif spots == 4:
            field = s
        else:
            continue
        f1, f2 = play(field[0], field[3], 1), play(field[1], field[2], 1)
        title[play(f1, f2, 2)] += 1
    pc = lambda d: {t: 100.0 * v / n for t, v in d.items()}
    return dict(made=pc(made), bye=pc(bye), title=pc(title), finish={t: v / n for t, v in seeds.items()})
