"""
Generate MLB-Player-Props.csv from today's lineups and probable starting pitchers.

For each batter in today's lineups:
  - Applies the same matchup formulas as scoreboard.component.ts
  - Uses today's probable starting pitcher and home ballpark park factors
  - Falls back to league-average pitcher stats if pitcher is unknown

Output columns: Hitters, Homer %, Hit%, xBases  (sorted by xBases desc)
"""

import os
import sys
from datetime import date

import pandas as pd
import statsapi
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from game_common import update_freshness

# PA constants by batting order position (1-9), from scoreboard.component.ts
PA_BY_POSITION = [4.65, 4.55, 4.43, 4.33, 4.24, 4.13, 4.01, 3.90, 3.77]

# League-average batter stats used when a lineup player has <100 PA this season
LG_AVG_BATTER = {
    'k_percent': 21.377,
    'bb_percent': 9.3317,
    'xba':        0.2407,
    'xslg':       0.3878,
    'xobp':       0.320657,
    'single%':    0.13425,
    'double%':    0.0409,
    'triple%':    0.00367,
    'home_run%':  0.02555,
    'xOPS':       0.7085,
    'wRops':      1.0,
    'wLops':      1.0,
}

# League-average pitcher stats used when today's starter is unknown
LG_AVG_PITCHER = {
    'xba': 0.2407,
    'xslg': 0.3878,
    'xobp': 0.320657,
    'single%': 0.13425,
    'double%': 0.0409,
    'triple%': 0.00367,
    'home_run%': 0.02555,
    'k_percent': 21.377,
    'bb_percent': 9.3317,
    'Hand': 'R',
}

# Neutral park factors (all 1.0) when home team is unknown
NEUTRAL_PARK = {
    'w1B': 1.0, 'w2B': 1.0, 'w3B': 1.0, 'wHR': 1.0,
    'wBB': 1.0, 'wSO': 1.0, 'wRest': 1.0, 'wOBP': 1.0,
}

ASSETS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), '..', 'src', 'assets')
)
OUTPUT = os.path.join(ASSETS, 'MLB-Player-Props.csv')


def _ascii(name):
    return unicodedata.normalize('NFKD', str(name)).encode('ascii', 'ignore').decode('ascii')


def _pitcher_stat(pitcher, key, default):
    val = pitcher.get(key, default)
    try:
        val = float(val)
    except (TypeError, ValueError):
        return default
    return val if val > 0 else default


def load_hitters(path):
    df = pd.read_csv(path, encoding='utf-8')
    result = {}
    float_cols = [
        'k_percent', 'bb_percent', 'xba', 'xslg', 'xobp',
        'single%', 'double%', 'triple%', 'home_run%', 'xOPS', 'wRops', 'wLops',
    ]
    for _, row in df.iterrows():
        key = _ascii(str(row['Name']).strip())
        entry = {}
        for col in float_cols:
            try:
                entry[col] = float(row[col]) if col in df.columns else 0.0
            except (TypeError, ValueError):
                entry[col] = 0.0
        result[key] = entry
    return result


def load_pitchers(path):
    df = pd.read_csv(path, encoding='utf-8')
    result = {}
    float_cols = [
        'k_percent', 'bb_percent', 'xba', 'xslg', 'xobp',
        'single%', 'double%', 'triple%', 'home_run%',
    ]
    for _, row in df.iterrows():
        key = _ascii(str(row['Name']).strip())
        entry = {'Hand': str(row.get('Hand', 'R')).strip()}
        for col in float_cols:
            try:
                entry[col] = float(row[col]) if col in df.columns else 0.0
            except (TypeError, ValueError):
                entry[col] = 0.0
        result[key] = entry
    return result


def load_ballparks(path):
    df = pd.read_csv(path, encoding='utf-8')
    result = {}
    park_cols = ['w1B', 'w2B', 'w3B', 'wHR', 'wBB', 'wSO', 'wRest', 'wOBP']
    for _, row in df.iterrows():
        key = str(row['Team']).strip()
        entry = {}
        for col in park_cols:
            try:
                entry[col] = float(row[col]) if col in df.columns else 1.0
            except (TypeError, ValueError):
                entry[col] = 1.0
        result[key] = entry
    return result


def load_lineups(path):
    """Return {team_name: [player_pos1, ..., player_pos9]} (None if slot missing)."""
    df = pd.read_csv(path, encoding='utf-8')
    result = {}
    for _, row in df.iterrows():
        team_slot = str(row['Team']).strip()
        player = str(row['Player']).strip()
        for slot in range(9, 0, -1):
            if team_slot.endswith(str(slot)):
                team = team_slot[: -len(str(slot))]
                if team not in result:
                    result[team] = [None] * 9
                result[team][slot - 1] = player
                break
    return result


def _log5(b: float, p: float, l: float) -> float:
    """Log5 combination of batter rate b, pitcher rate p, league average l."""
    if l <= 0 or l >= 1 or b <= 0 or p <= 0:
        return 0.0
    bp = (b * p) / l
    neg = ((1 - b) * (1 - p)) / (1 - l)
    return bp / (bp + neg)


def compute_props(batter, pitcher, park, batting_slot):
    pa = PA_BY_POSITION[batting_slot]
    pitcher_hand = str(pitcher.get('Hand', 'R')).strip()

    platoon   = float(batter.get('wRops', 1.0)) if pitcher_hand == 'R' else float(batter.get('wLops', 1.0))
    platoon_k = float(batter.get('wLops', 1.0)) if pitcher_hand == 'R' else float(batter.get('wRops', 1.0))

    single = _log5(float(batter['single%']),    _pitcher_stat(pitcher, 'single%',    0.13425), 0.13425) * platoon   * park['w1B']
    double = _log5(float(batter['double%']),    _pitcher_stat(pitcher, 'double%',    0.0409),  0.0409)  * platoon   * park['w2B']
    triple = _log5(float(batter['triple%']),    _pitcher_stat(pitcher, 'triple%',    0.00367), 0.00367) * platoon   * park['w3B']
    hr     = _log5(float(batter['home_run%']),  _pitcher_stat(pitcher, 'home_run%',  0.02555), 0.02555) * platoon   * park['wHR']
    xba_adj  = _log5(float(batter['xba']),  _pitcher_stat(pitcher, 'xba',  0.2407), 0.2407) * platoon * park['wRest']
    xslg_adj = (float(batter['xslg']) * (_pitcher_stat(pitcher, 'xslg', 0.3878) / 0.3878)) * platoon  # no extra park factor
    bb = _log5(float(batter['bb_percent']) / 100, _pitcher_stat(pitcher, 'bb_percent', 9.3317) / 100, 0.093317) * platoon * park['wBB']

    ab = pa * (1.0 - bb)
    hit_sum = single + double + triple + hr

    homer_pct = 1.0 - (1.0 - hr) ** pa
    hit_pct = 0.65 * (1.0 - (1.0 - xba_adj) ** ab) + 0.35 * (1.0 - (1.0 - hit_sum) ** pa)
    x_bases = (xslg_adj * ab + (single + 2 * double + 3 * triple + 4 * hr) * pa) / 2.0 - 0.19

    return homer_pct, hit_pct, x_bases


def fetch_mlb_player_props():
    today = date.today().strftime('%m/%d/%Y')
    print('[Props] Generating player props for', today)

    hitters   = load_hitters(os.path.join(ASSETS, 'MLB-Hitters.csv'))
    pitchers  = load_pitchers(os.path.join(ASSETS, 'MLB-Pitchers.csv'))
    ballparks = load_ballparks(os.path.join(ASSETS, 'MLB-Ballparks.csv'))
    lineups   = load_lineups(os.path.join(ASSETS, 'MLB-Lineups.csv'))
    print('[Props]', len(hitters), 'hitters,', len(pitchers), 'pitchers,',
          len(lineups), 'team lineups loaded.')

    schedule = statsapi.schedule(date=today, sportId=1)
    if not schedule:
        print('[Props] No games scheduled today.')
        return

    # Map each team to (opposing probable pitcher name, home team name)
    game_info = {}
    for game in schedule:
        home = game.get('home_name', '')
        away = game.get('away_name', '')
        home_pitcher = game.get('home_probable_pitcher', '')
        away_pitcher = game.get('away_probable_pitcher', '')
        # Home batters face away pitcher; away batters face home pitcher
        # Both play in the home team's park
        game_info[home] = (away_pitcher, home)
        game_info[away] = (home_pitcher, home)

    rows = []
    missing_hitters = set()
    missing_pitchers = set()

    for team, lineup in lineups.items():
        if team not in game_info:
            print('[Props]   Skipping', team, '(not in today schedule)')
            continue

        opp_pitcher_name, home_team = game_info[team]
        park = ballparks.get(home_team, NEUTRAL_PARK)

        pitcher_key = _ascii(opp_pitcher_name)
        pitcher = pitchers.get(pitcher_key)
        if pitcher is None:
            if opp_pitcher_name:
                missing_pitchers.add(opp_pitcher_name)
            pitcher = LG_AVG_PITCHER

        for slot, player_name in enumerate(lineup):
            if not player_name:
                continue
            batter_key = _ascii(player_name)
            raw_batter = hitters.get(batter_key)
            if raw_batter is None:
                missing_hitters.add(player_name)
                batter = LG_AVG_BATTER
            else:
                batter = {k: (v if v and float(v) > 0 else LG_AVG_BATTER[k]) if k in LG_AVG_BATTER else v
                          for k, v in raw_batter.items()}

            homer_pct, hit_pct, x_bases = compute_props(batter, pitcher, park, slot)
            rows.append({
                'Hitters': player_name,
                'Homer %': homer_pct,
                'Hit%': hit_pct,
                'xBases': x_bases,
            })

    if missing_hitters:
        print('[Props] Hitters not in MLB-Hitters.csv:', ', '.join(sorted(missing_hitters)))
    if missing_pitchers:
        print('[Props] Pitchers not in MLB-Pitchers.csv:', ', '.join(sorted(missing_pitchers)))

    if rows:
        df = pd.DataFrame(rows)
        df = df.sort_values('xBases', ascending=False).reset_index(drop=True)
        df.to_csv(OUTPUT, index=False)
        print('[Props] Saved', len(df), 'rows ->', OUTPUT)
        update_freshness('mlb_props', len(df))
    else:
        print('[Props] No rows generated.')


if __name__ == '__main__':
    fetch_mlb_player_props()
