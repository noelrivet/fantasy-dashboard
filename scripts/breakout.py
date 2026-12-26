#!/usr/bin/env python3
"""Breakout watch: players whose role is about to grow, before the season averages show it.

Everything starts from who is missing. For each NBA team we list the rotation players who are out tonight, then ask what
every healthy teammate did in the games that looked most like tonight's lineup, with recent games counting more. That gives
expected minutes and an expected stat line, which are compared with the player's season average.

    weight of a past game = 0.5 ^ (games ago / HALF) x exp(-minutes of lineup that differ / MISMATCH)

A brand-new injury has no matching games yet, so part of the newly open minutes is handed to healthy players at the same
position. scripts/backtest_breakout.py checks all of this against what players then did.
"""
import collections, math

F = ['min', 'fgm', 'fga', 'ftm', 'fta', 'tpm', 'tpa', 'pts', 'reb', 'ast', 'st', 'blk', 'to', 'dd', 'td']
HALF = 6.0         # games until a past game counts half
MISMATCH = 40.0    # lineup minutes that differ until a past game counts about a third
FILL = 0.3         # share of newly open minutes the model hands out before anyone has actually played them
PRIOR = 0.5        # season average mixed into expected minutes, in games
RATE_PRIOR = 300.0  # same for per-minute production, in minutes
ROTATION = 15.0    # minutes a game that make someone a rotation player
OVERLAP = {('G', 'G'): 1.0, ('F', 'F'): 1.0, ('C', 'C'): 1.0, ('F', 'G'): .35, ('C', 'F'): .35, ('C', 'G'): .05}


class League:
    """Season to date, indexed by player and by team. games: boxlog.load(...)."""

    def __init__(self, games):
        self.team_games = collections.defaultdict(list)   # team -> [(date, {id: line})]
        self.logs = collections.defaultdict(list)         # id -> [(date, team, line)]
        for ds, teams in games:
            for t, rows in teams.items():
                self.team_games[t].append((ds, rows))
                for i, q in rows.items():
                    self.logs[i].append((ds, t, q))
        self.team = {i: l[-1][1] for i, l in self.logs.items()}
        self.name = {i: l[-1][2]['name'] for i, l in self.logs.items()}
        self.pos = {i: l[-1][2]['pos'][:1] or 'F' for i, l in self.logs.items()}
        # typical minutes: the last ten games he played for his current team
        self.typ = {}
        for i, l in self.logs.items():
            m = [q['min'] for _, t, q in l if t == self.team[i]][-10:]
            self.typ[i] = sum(m) / len(m)
        self.roster = collections.defaultdict(list)
        for i, t in self.team.items():
            self.roster[t].append(i)

    def season(self, i):
        l = self.logs[i]
        return {f: sum(q[f] for _, _, q in l) / len(l) for f in F}

    def recent(self, i, n):
        l = self.logs[i][-n:]
        return {f: sum(q[f] for _, _, q in l) / len(l) for f in F}

    def missed(self, i):
        """Team games in a row he has not played in."""
        n = 0
        for _, rows in reversed(self.team_games[self.team[i]]):
            if i in rows:
                break
            n += 1
        return n

    def rotation(self, t):
        return [i for i in self.roster[t] if self.typ[i] >= ROTATION and len(self.logs[i]) >= 3]


def overlap(a, b):
    return OVERLAP.get(tuple(sorted((a, b))), .35)


def project(L, t, out):
    """Expected line for every healthy player on team t when the players in `out` sit. -> {id: dict(line, min, filled)}"""
    rot, tg = L.rotation(t), L.team_games[t]
    here = {}
    for i in L.roster[t]:
        if i in out:
            continue
        w_sum, acc, new_open = 0.0, dict.fromkeys(F, 0.0), dict.fromkeys(out, 0.0)
        played = [(k, rows) for k, (ds, rows) in enumerate(reversed(tg)) if i in rows]
        # Not used by the coach lately: the games he sat out while healthy matter too, so treat a long absence as no evidence
        if not played or played[0][0] > 6:
            continue
        for n, (k, rows) in enumerate(played):
            diff = sum(L.typ[x] for x in rot if x != i and (x in out) == (x in rows))
            w = .5 ** (n / HALF) * math.exp(-diff / MISMATCH)
            w_sum += w
            for f in F:
                acc[f] += w * rows[i][f]
            for x in out:
                if x in rows:
                    new_open[x] += w
        s = L.season(i)
        mins = (acc['min'] + PRIOR * s['min']) / (w_sum + PRIOR)
        # per-minute production: the same games, pulled toward the season rate
        rate = {f: (acc[f] + RATE_PRIOR * s[f] / s['min']) / (acc['min'] + RATE_PRIOR) for f in F}
        here[i] = dict(base=mins, rate=rate, new={x: v / w_sum for x, v in new_open.items()}, evidence=w_sum)
    # hand out minutes nobody has absorbed yet (the injured player was still on the floor in the matching games)
    add = dict.fromkeys(here, 0.0)
    for x in out:
        if L.typ.get(x, 0) < ROTATION:
            continue
        want = {i: overlap(L.pos[i], L.pos[x]) * max(0.0, 36 - q['base']) * min(1.0, q['base'] / 14.0) for i, q in here.items()}
        tot = sum(want.values()) or 1.0
        for i, q in here.items():
            add[i] += FILL * L.typ[x] * q['new'].get(x, 0) * want[i] / tot
    for i, q in here.items():
        q['min'] = min(38.0, q['base'] + add[i])
        q['line'] = {f: q['rate'][f] * q['min'] for f in F}
        q['line']['min'] = q['min']
        q['filled'] = add[i]
    return here


# ---------------------------------------------------------------- chance of a big jump
JUMP_GAMES, JUMP_SHARE, JUMP_POINTS = 4, 1.4, 7.0  # over the next 4 games: 40%+ and 7+ above his season production


def production(q):
    """One number for a stat line, so a jump in any mix of categories counts."""
    return q['pts'] + 1.2 * q['reb'] + 1.5 * q['ast'] + 3 * q['st'] + 3 * q['blk'] - q['to']


def features(L, i, q, out):
    """What is known about player i before the next game. q: his entry from project(); out: ids of missing teammates."""
    logs, s, t = L.logs[i], L.season(i), L.team[i]
    l1, l3, l5 = logs[-1][2], L.recent(i, 3), L.recent(i, 5)
    y, per = production(s), lambda r: production(r) / max(8.0, r['min'])
    use = lambda r: (r['fga'] + .44 * r['fta'] + r['to']) / max(8.0, r['min'])
    efg = lambda r: (r['fgm'] + .5 * r['tpm']) / r['fga'] if r['fga'] >= 2 else .5
    started = [g['start'] for _, _, g in logs]
    vals = [production(g) for _, _, g in logs]
    best4 = max(sum(vals[k:k + 4]) / 4 for k in range(max(1, len(vals) - 3)))
    big = [g for _, _, g in logs if g['min'] >= max(24, s['min'] + 4)]
    gap = [overlap(L.pos[i], L.pos[x]) * L.typ[x] * q['new'].get(x, 0) for x in out if L.typ[x] >= ROTATION]
    return dict(
        min_season=s['min'], prod_season=y, per_min=per(s), min_gain=q['min'] - s['min'], prod_gain=production(q['line']) - y,
        min_last=l1['min'] - s['min'], min3=l3['min'] - s['min'], min5=l5['min'] - s['min'], prod3=production(l3) - y, prod5=production(l5) - y,
        use5=100 * (use(l5) - use(s)), luck5=100 * (efg(l5) - efg(s)), start_rate=sum(started) / len(started), start3=sum(started[-3:]) / min(3, len(started)),
        fresh_gap=sum(gap), biggest_gap=max(gap, default=0.0), out_min=sum(L.typ[x] for x in out), ceiling=best4 - y,
        big_role=(_mean([production(g) for g in big]) - y) * len(big) / (len(big) + 3.0), games=min(40, len(logs)),
        new_team=float(sum(1 for _, tt, _ in logs if tt == t) < min(8, len(logs))), center=float(L.pos[i] == 'C'), guard=float(L.pos[i] == 'G'))


def chance(model, x):
    """Learned chance of a big jump (scripts/train_breakout.py)."""
    v = model['intercept'] + sum(c * (x[f] - m) / d for f, c, m, d in zip(model['features'], model['coef'], model['mean'], model['scale']))
    return 1 / (1 + math.exp(-v))


# ---------------------------------------------------------------- the watch list
MIN_MINUTES = 18.0  # expected minutes to be worth a roster spot
MIN_JUMP = 3.0      # minutes above season average
MIN_CHANCE = 0.2    # or this chance of a big jump
MIN_LIFT = 1.5      # or this much more all-category value than his season average
SHOW = ['min', 'pts', 'reb', 'ast', 'st', 'blk', 'tpm']


def flagged(season, line, value):
    """The rule for getting on the list, shared with the backtest."""
    return line['min'] >= MIN_MINUTES and (line['min'] - season['min'] >= MIN_JUMP or value(line) - value(season) >= MIN_LIFT)


def parse_depth(raw):
    """ESPN depth chart -> {id: [positions, best first]}, {position: [ids in order]}"""
    pos, order = {}, {}
    for chart in raw.get('depthchart', [])[:1]:
        for k, v in (chart.get('positions') or {}).items():
            ids = [str(a['id']) for a in v.get('athletes', [])]
            order[k.upper()] = ids
            for n, i in enumerate(ids):
                pos.setdefault(i, []).append((n, k.upper()))
    return {i: [p for _, p in sorted(v)][:3] for i, v in pos.items()}, order


def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def without(L, i, x):
    """How player i did with and without teammate x, over games i played for this team."""
    t = L.team[i]
    first = next(d for d, tt, _ in L.logs[x] if tt == t)
    w, wo = [], []
    for ds, rows in L.team_games[t]:
        if i in rows and ds >= first:
            (w if x in rows else wo).append(rows[i])
    return w, wo


def credit(L, q, i, x):
    """Minutes above his season average that player i owes to teammate x being out. An absence that has lasted most of
    the season is already in the average, so it earns little."""
    w, wo = without(L, i, x)
    if len(wo) >= 2 and len(w) >= 2:
        d = (_mean([r['min'] for r in wo]) - _mean([r['min'] for r in w])) * len(w) / (len(w) + len(wo))
    else:
        d = q['new'].get(x, 0) * overlap(L.pos[i], L.pos[x]) * L.typ[x] * FILL / 2
    return d * (.5 + .5 * overlap(L.pos[i], L.pos[x]))


def _list(xs):
    return xs[0] if len(xs) == 1 else ', '.join(xs[:-1]) + ' and ' + xs[-1]


def build(games, inj, next_game, sched, value, owner, depth, today, prev=None, model=None):
    """-> dict(players=[...], out=[...]) for data/breakout.json.

    inj: {id: dict(code, comment, ret, kind)}; next_game: {team: date}; sched: {team: [dates]}; value: line -> all-category
    value; owner: (id, name) -> 'FA' | 'W (Dec 26)' | team | None; depth: {team: parse_depth(...)}; prev: last file written.
    """
    L = League(games)
    since = {p['id']: p['since'] for p in (prev or {}).get('players', [])}
    rnd = lambda q: {f: round(q[f], 1) for f in SHOW}
    players, outs = [], []
    for t in sorted(L.team_games):
        g = next_game.get(t)
        if not g:
            continue
        rot, gone, soon, day_rows = L.rotation(t), {}, [], dict(L.team_games[t])
        for i in rot:
            j, miss = inj.get(i), L.missed(i)
            if j and j['code'] == 'O' and not (j.get('ret') and j['ret'] <= g):
                gone[i] = j
            elif miss >= 3 and not j and miss <= 25:
                gone[i] = dict(code='O', comment='Not on the injury report, but he has not played in %d games.' % miss, ret=None, kind='Not playing')
            elif miss and j:
                soon.append(i)
        proj = project(L, t, set(gone))
        dpos, dorder = depth.get(t, ({}, {}))
        lift = {}
        for i, q in proj.items():
            if len(L.logs[i]) < 5:
                continue
            s = L.season(i)
            lift[i] = q['min'] - s['min']
            own = owner(i, L.name[i])
            jump = chance(model, features(L, i, q, set(gone))) if model and len(L.logs[i]) >= 6 else None
            if not flagged(s, q['line'], value) and not (q['line']['min'] >= MIN_MINUTES and (jump or 0) >= MIN_CHANCE):
                continue
            # the absence that explains most of it: teammate whose games out came with the most extra minutes, or a fresh gap
            owed = sorted(((credit(L, q, i, x), x) for x in gone), reverse=True)
            owed = [(d, x) for d, x in owed if d >= 1.0]
            key = owed[0][1] if owed else None
            # a second absence that matters about as much: the job lasts as long as either of them is out
            also = owed[1][1] if len(owed) > 1 and owed[1][0] >= .5 * owed[0][0] else None
            log = [[ds, r['min'], r['pts'], r['start'], int(bool(key) and key not in day_rows[ds])] for ds, tt, r in L.logs[i][-10:] if tt == t]
            l3 = L.recent(i, 3)
            grown = l3['min'] - s['min'] >= MIN_JUMP
            starts = sum(r['start'] for _, _, r in L.logs[i][-3:])
            before = L.logs[i][:-3]
            new_starter = starts >= 2 and before and _mean([r['start'] for _, _, r in before]) < .35
            fresh = key and L.missed(key) <= 2
            kind = 'Next up' if key and (not grown or L.missed(key) == 0) else 'Taking over' if key else 'Bigger role' if q['min'] - s['min'] >= MIN_JUMP else 'Heating up'
            why = []
            if key:
                w, wo = without(L, i, key)
                j, m = gone[key], L.missed(key)
                nm = L.name[key]
                why.append('%s (%.0f min a game) %s.' % (nm, L.typ[key], 'was just ruled out' if m == 0 else 'has missed %d game%s' % (m, '' if m == 1 else 's')))
                if len(wo) >= 2 and w:
                    why.append('In %d games without him this season: %.0f min and %.1f pts. With him: %.0f and %.1f.' % (
                        len(wo), _mean([r['min'] for r in wo]), _mean([r['pts'] for r in wo]), _mean([r['min'] for r in w]), _mean([r['pts'] for r in w])))
                else:
                    why.append('Too few games to compare with and without him, so this is a projection.')
                if also:
                    why.append('%s is out too.' % L.name[also])
            elif q['min'] - s['min'] >= MIN_JUMP:
                why.append('Minutes are up with no injury behind it: %.0f over his last 3, %.0f for the season.' % (l3['min'], s['min']))
            if new_starter:
                why.append('Started %d of the last 3 after mostly coming off the bench.' % starts)
            if key:
                nxt = [p for p, ids in dorder.items() if key in ids and i in ids and next((n for n in ids if n not in gone), None) == i]
                if nxt and not new_starter:
                    why.append("Next in line at %s on ESPN's depth chart." % nxt[0])
            l5 = L.recent(i, 5)
            shot = lambda r: r['fgm'] / r['fga'] if r['fga'] else 0
            shots = lambda r: 36 * r['fga'] / r['min'] if r['min'] else 0
            if shots(l5) >= 1.2 * shots(s) and l5['fga'] - s['fga'] >= 2:
                why.append('Shooting more: %.1f shots a game over his last 5, %.1f for the season.' % (l5['fga'], s['fga']))
            if not why:
                l5p = [(l5[f] - s[f], n) for f, n, m in (('pts', 'points', 1.5), ('reb', 'rebounds', 1), ('ast', 'assists', 1), ('st', 'steals', .4), ('blk', 'blocks', .4), ('tpm', 'threes', .5)) if l5[f] - s[f] >= m]
                why.append('Producing more over his last 5: %s a game.' % _list(['+%.1f %s' % q_ for q_ in l5p]) if l5p else 'Small gains across the board without more minutes.')
            caution = []
            ret = gone[key].get('ret') if key else None
            holder = key
            if also and ret and (gone[also].get('ret') or '9') > ret:
                holder, ret = also, gone[also].get('ret')
            left = len([d for d in sched.get(t, []) if d < ret]) if ret else None
            if left is not None and left <= 2:
                caution.append('Short window: %s could be back after %d game%s.' % (L.name[holder], left, '' if left == 1 else 's'))
            if holder != key and len([d for d in sched.get(t, []) if d < gone[key]['ret']]) <= 2:
                caution.append('%s could be back soon, which would take some minutes away.' % L.name[key])
            rivals = [L.name[x] for x in soon if x != i and overlap(L.pos[i], L.pos[x]) >= .35][:2]
            if rivals:
                caution.append('%s may return and take minutes back.' % _list(rivals))
            if shot(l5) - shot(s) >= .07 and l5['fga'] >= 5:
                caution.append('Hitting %.0f%% over his last 5 (season %.0f%%), which should cool off.' % (100 * shot(l5), 100 * shot(s)))
            if i in inj:
                if inj[i]['code'] == 'O' and not (inj[i].get('ret') and inj[i]['ret'] <= g):
                    continue
                caution.append('He is on the injury report himself (%s).' % (inj[i].get('kind') or 'questionable').lower())
            up = value(q['line']) - value(s)
            # a one-game window is worth less than a two-week one
            score = up + .5 * value(q['line'])
            score -= 0 if left is None else max(0, 3 - left)
            players.append(dict(
                id=i, player=L.name[i], team=t, pos='/'.join(dpos.get(i) or [L.pos[i]]), owner=own, kind=kind, new=bool(fresh), key=L.name[key] if key else None, holder=L.name[holder] if holder else None,
                since=since.get(i, today), season=rnd(s), last3=rnd(l3), expect=rnd(q['line']), log=log, gp=len(L.logs[i]), why=why, caution=caution,
                back=ret, window=left, days=[d for d in sched.get(t, [])], jump=None if jump is None else round(100 * jump), up=round(up, 1), score=round(score, 2)))
        for x, j in gone.items():
            got = sorted(((credit(L, proj[i], i, x), i) for i in lift if lift[i] >= 1.5), reverse=True)
            fill = [dict(player=L.name[i], owner=owner(i, L.name[i]), was=round(L.season(i)['min']), now=round(proj[i]['min'])) for d, i in got[:3] if d >= .8]
            m = L.missed(x)
            tg = L.team_games[t]
            outs.append(dict(player=L.name[x], team=t, pos='/'.join(dpos.get(x) or [L.pos[x]]), owner=owner(x, L.name[x]), min=round(L.typ[x]), missed=m,
                             first=tg[-m][0] if m else g, injury=j.get('kind') or '', back=j.get('ret'), fill=fill))
    players.sort(key=lambda p: -p['score'])
    outs.sort(key=lambda o: (o['first'], o['min']), reverse=True)
    return dict(players=players, out=outs, day=today, test=(model or {}).get('test'))
