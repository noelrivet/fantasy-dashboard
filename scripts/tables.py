#!/usr/bin/env python3
"""Builds the pickup, roster and trade-target tables from the hourly model, so they never lag behind the rosters.

Every ranking and note is derived from this season's game logs and the values in decisions.py. Called by refresh_public.py;
the schedule and injury fields are filled in afterwards by its patch step.
"""
import itertools

LABEL = {'min': 'MIN', 'fgm': 'FGM', 'fg': 'FG%', 'ftm': 'FTM', 'ft': 'FT%', 'tpm': '3PM', 'tp': '3P%', 'pts': 'PTS', 'reb': 'REB', 'ast': 'AST',
         'st': 'STL', 'blk': 'BLK', 'to': 'TO', 'dd': 'DD', 'td': 'TD'}
CARRY = ('headshot', 'injury_flag', 'injury_summary', 'gp_2025_26', 'gp_2024_25', 'multi_year')


def words(items):
    items = list(items)
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1] if items else ''


class Tables:
    def __init__(self, P, M, SEA, me, keys, z_line, old_rows, rostered, team_games):
        self.P, self.M, self.SEA, self.me, self.keys, self.z_line = P, M, SEA, me, keys, z_line
        self.old, self.rostered, self.team_games = {r['player']: r for r in old_rows}, rostered, team_games
        need = SEA.by_cat(me)
        self.need = [1.3 if p < .45 else 0.7 if p > .65 else 1.0 for p in need]
        self.form, self.season = {}, {}
        for n, p in P.items():
            g = p.get('gl') or {}
            self.season[n] = z_line(g.get('season') or p['s'])
            self.form[n] = z_line(g['l14']) if g.get('l14') and g.get('gp14', 0) >= 3 else None
        order = sorted(P, key=lambda n: -sum(self.season[n]))
        self.season_rank = {n: i + 1 for i, n in enumerate(order)}
        hot = sorted([n for n in P if self.form[n]], key=lambda n: -sum(self.form[n]))
        self.form_rank = {n: i + 1 for i, n in enumerate(hot)}

    def fit(self, z):
        return round(sum(a * b for a, b in zip(self.need, z)), 1)

    def trend(self, n):
        return round(sum(self.form[n]) - sum(self.season[n]), 1) if self.form[n] else None

    def base(self, n):
        p, g, o = self.P[n], self.P[n].get('gl') or {}, self.old.get(n, {})
        s, r = g.get('season') or p['s'], g.get('l14')
        pc = lambda q, a, b: round(q[a] / q[b], 3) if q and q[b] else None
        num = lambda q, f: round(q[f], 1) if q else None
        row = dict(player=n, nba=p['team'], early_exit='', days_since_missed=None, games_next7=0)
        row.update({k: o.get(k) for k in CARRY})
        row['headshot'] = row['headshot'] or ('https://a.espncdn.com/i/headshots/nba/players/full/%s.png' % p['espn'] if p.get('espn') else '')
        row['injury_flag'] = row['injury_flag'] or 'Healthy'
        row['injury_summary'] = p.get('comment') or 'Not on the ESPN injury report.'
        row['games_missed'] = max(0, self.team_games[p['team']] - g['gp']) if g.get('gp') and g['gp'] <= self.team_games.get(p['team'], 0) and self.team_games.get(p['team']) else None
        row.update(fit_season=self.fit(self.season[n]), fit_l14=self.fit(self.form[n]) if self.form[n] else None, trend=self.trend(n),
                   pts_season=num(s, 'pts'), pts_l14=num(r, 'pts'), fgp_season=pc(s, 'fgm', 'fga'), fgp_l14=pc(r, 'fgm', 'fga'))
        return row, s, r

    def strong(self, n, sign=1, k=4, floor=0.4):
        zs = sorted(zip(self.P[n]['zc'], self.keys), key=lambda q: -sign * q[0])
        return [LABEL[c] for v, c in zs if sign * v > floor][:k]

    def form_note(self, n):
        g = self.P[n].get('gl') or {}
        s, r = g.get('season'), g.get('l14')
        if not s or not r or g.get('gp14', 0) < 3:
            return 'Too few recent games to judge form.'
        out = []
        dm = r['min'] - s['min']
        if abs(dm) >= 3:
            out.append('Minutes %s to %.0f a game (season %.0f).' % ('up' if dm > 0 else 'down', r['min'], s['min']))
        dp = r['pts'] - s['pts']
        if abs(dp) >= 2.5:
            out.append('Scoring %.1f over 2 weeks (season %.1f).' % (r['pts'], s['pts']))
        a, b = (q['fgm'] / q['fga'] if q['fga'] else 0 for q in (r, s))
        if abs(a - b) >= 0.05:
            out.append('Shooting %.0f%% lately vs %.0f%% for the season%s.' % (100 * a, 100 * b, ', which tends to cool off' if a > b else ', which tends to recover'))
        return ' '.join(out) or 'Steady: %.0f minutes and %.1f points a game.' % (r['min'], r['pts'])

    def pickups(self, totals, status, today_open, count=15):
        """totals: {player: (gain, drop, this week, next week, later)}"""
        P, rows = self.P, []
        for i, n in enumerate(sorted(totals, key=lambda n: -totals[n][0])[:count]):
            tot, y, now_, nxt, later = totals[n]
            row, s, r = self.base(n)
            w, out = P[n]['owner'].startswith('W'), P[n]['inj'] == 'O'
            verdict = 'Stash' if out else ('Claim' if w else 'Add now') if tot >= 0.5 or (tot >= 0.3 and n in today_open) else 'Speculative' if later >= 0.3 else 'Watch'
            kind = 'Worth keeping: most of the gain is after next week.' if later >= 0.3 else 'Short-term streamer: no better than the waiver wire after next week.'
            r_ = r or s
            row.update(rank=i + 1, add_rank=i + 1, pos=P[n]['pos'], availability='Waivers ' + P[n]['owner'][2:].replace('(', '(clears ') if w else 'Free agent',
                       injury='', rostered=self.rostered.get(n, ''), fit_score=self.fit(P[n]['zc']), min_season=round(s['min'], 1), min_l14=round(r_['min'], 1),
                       reb_l14=round(r_['reb'], 1), ast_l14=round(r_['ast'], 1), stl_l14=round(r_['st'], 1), blk_l14=round(r_['blk'], 1), tpm_l14=round(r_['tpm'], 1),
                       tpp_l14=round(r_['tpm'] / r_['tpa'], 3) if r_['tpa'] else None, helps=', '.join(self.strong(n)), hurts=', '.join(self.strong(n, -1, 3, 0.6)),
                       verdict=verdict, total_gain=round(tot, 2), drop_player=y, fit_gain=round(P[n]['z'] - P[y]['z'], 1), gain_this=round(now_, 2), gain_next=round(nxt, 2),
                       gain_later=round(later, 2), note=status[n] + ' ' + kind + ' ' + self.form_note(n))
            rows.append(row)
        return rows

    def roster(self, cost, crunch, back):
        """back: {player: label} for those expected back soon."""
        P, rows, cut = self.P, [], [c['drop'] for c in crunch]
        for n in sorted((n for n in P if P[n]['owner'] == self.me), key=lambda n: -P[n]['z']):
            row, s, r = self.base(n)
            t, gp = row['trend'], (P[n].get('gl') or {}).get('gp', 0)
            status = 'Out' if P[n]['inj'] == 'O' else 'Too few games' if gp < 10 else 'Hot' if (t or 0) >= 2.5 else 'Cold' if (t or 0) <= -2.5 else 'Steady'
            note = []
            if n in back:
                note.append('Expected back around %s.' % back[n])
            if n in cut:
                note.append('No. %d to go when you need a roster spot.' % (cut.index(n) + 1))
            elif P[n]['guard'] == 1 and P[n]['z'] < self.SEA.repl_z:
                note.append('You tagged him to keep, but he rates below the best free agents right now.')
            st, wk = self.strong(n, k=3), self.strong(n, -1, 2, 0.6)
            if st:
                note.append('Helps %s%s.' % (words(st), ', hurts ' + words(wk) if wk else ''))
            elif wk:
                note.append('Hurts %s without a clear strength.' % words(wk))
            row.update(status=status, note=' '.join(note + ([self.form_note(n)] if P[n]['inj'] != 'O' else [])), games_left_week=0, games_next_week=0)
            rows.append(row)
        return rows

    def trades(self, later, screen=90, count=10):
        """1-for-1 and 2-for-1 offers that raise your typical week without lowering the other team's."""
        P, SEA, me = self.P, self.SEA, self.me
        ok = lambda n: P[n]['inj'] != 'O' or P[n].get('ret')
        vor = lambda n: max(0.0, P[n]['z'] - SEA.repl_z) * SEA.share[n]
        mine = [n for n in SEA.teams[me] if P[n]['guard'] < 2 and ok(n) and vor(n) > 0]
        sends = [(a,) for a in mine] + list(itertools.combinations(mine, 2))
        cands = []
        for t, r in SEA.teams.items():
            if t == me:
                continue
            for g in r:
                if not ok(g) or (P[g].get('gl') or {}).get('gp', 0) < 10:
                    continue
                for S in sends:
                    give = sum(vor(x) for x in S)
                    # they must at least break even on overall value, or nobody accepts
                    if -0.5 <= give - vor(g) <= 4 and vor(g) > max(vor(x) for x in S) - 1.5:
                        cands.append((sum(w * (a - sum(P[x]['zc'][i] for x in S) / len(S)) for i, (w, a) in enumerate(zip(self.need, P[g]['zc']))), t, g, S))
        cands.sort(key=lambda c: -c[0])
        by_t, short = {}, []
        for c in cands:
            by_t[c[1]] = by_t.get(c[1], 0) + 1
            if by_t[c[1]] <= max(8, screen // max(1, len(SEA.teams) - 1)):
                short.append(c)
        m0, base, found = SEA.exp(me), {}, []
        for _, t, g, S in short:
            base.setdefault(t, SEA.exp(t))
            mg = SEA.exp(me, [n for n in SEA.teams[me] if n not in S] + [g]) - m0
            if mg < 0.05:
                continue
            tg = SEA.exp(t, [n for n in SEA.teams[t] if n != g] + list(S)) - base[t]
            if tg >= -0.02:
                found.append((mg, tg, t, g, S))
        found.sort(key=lambda c: -c[0])
        rows, used, sent = [], set(), {}
        for mg, tg, t, g, S in found:
            if g in used or any(sent.get(x, 0) >= 3 for x in S):
                continue
            used.add(g)
            for x in S:
                sent[x] = sent.get(x, 0) + 1
            row, s, r = self.base(g)
            r_ = r or s
            row.update(pos=P[g]['pos'], owner=t, rostered=self.rostered.get(g, ''), season_rank=self.season_rank[g], l14_rank=self.form_rank.get(g, self.season_rank[g]),
                       min_season=round(s['min'], 1), min_l14=round(r_['min'], 1), tpm_season=round(s['tpm'], 1), tpm_l14=round(r_['tpm'], 1), ast_l14=round(r_['ast'], 1),
                       blk_l14=round(r_['blk'], 1), helps=', '.join(self.strong(g)), tier='Buy low' if (row['trend'] or 0) <= -1 else 'Fair deal', offer=' + '.join(S),
                       my_gain=round(mg * later, 1), their_gain=round(tg * later, 1),
                       note='Worth about %+.1f category wins to you over the rest of the season and %+.1f to them. %s' % (mg * later, tg * later, self.form_note(g)))
            rows.append(row)
            if len(rows) == count:
                break
        return rows
