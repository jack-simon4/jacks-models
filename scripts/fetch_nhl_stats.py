"""
Fetch NHL team and goalie stats from the NHL web API.
Uses api-web.nhle.com/v1/club-stats/{abbrev}/now (one call per team).

Outputs:
  src/assets/NHL-Stats.csv   — Team,ShotsF,PP,ShotsA,S%
  src/assets/NHL-Goalies.csv — Player,GAA,Sv%,Team
"""

import csv
import os
import time
import requests

ASSETS         = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))
STATS_OUTPUT   = os.path.join(ASSETS, 'NHL-Stats.csv')
GOALIES_OUTPUT = os.path.join(ASSETS, 'NHL-Goalies.csv')

BASE_URL = 'https://api-web.nhle.com/v1'

# League-average PP opportunities per team per game (used to estimate PP%)
LG_PP_OPP_PER_GAME = 3.4

ABBREV_TO_NAME = {
    'ANA': 'Anaheim Ducks',
    'BOS': 'Boston Bruins',
    'BUF': 'Buffalo Sabres',
    'CGY': 'Calgary Flames',
    'CAR': 'Carolina Hurricanes',
    'CHI': 'Chicago Blackhawks',
    'COL': 'Colorado Avalanche',
    'CBJ': 'Columbus Blue Jackets',
    'DAL': 'Dallas Stars',
    'DET': 'Detroit Red Wings',
    'EDM': 'Edmonton Oilers',
    'FLA': 'Florida Panthers',
    'LAK': 'Los Angeles Kings',
    'MIN': 'Minnesota Wild',
    'MTL': 'Montréal Canadiens',
    'NSH': 'Nashville Predators',
    'NJD': 'New Jersey Devils',
    'NYI': 'New York Islanders',
    'NYR': 'New York Rangers',
    'OTT': 'Ottawa Senators',
    'PHI': 'Philadelphia Flyers',
    'PIT': 'Pittsburgh Penguins',
    'SJS': 'San Jose Sharks',
    'SEA': 'Seattle Kraken',
    'STL': 'St. Louis Blues',
    'TBL': 'Tampa Bay Lightning',
    'TOR': 'Toronto Maple Leafs',
    'UTA': 'Utah Mammoth',
    'VAN': 'Vancouver Canucks',
    'VGK': 'Vegas Golden Knights',
    'WSH': 'Washington Capitals',
    'WPG': 'Winnipeg Jets',
}


def _str_name(val) -> str:
    if isinstance(val, dict):
        return val.get('default', '')
    return str(val or '')


def fetch_club_stats(abbrev: str) -> dict | None:
    url = f'{BASE_URL}/club-stats/{abbrev}/now'
    try:
        resp = requests.get(url, timeout=15)
        if resp.status_code != 200:
            print(f'[NHL Stats] {abbrev}: HTTP {resp.status_code}')
            return None
        return resp.json()
    except Exception as exc:
        print(f'[NHL Stats] {abbrev} error: {exc}')
        return None


def process_team(abbrev: str, data: dict) -> tuple:
    """Returns (team_row_or_None, [goalie_rows])."""
    team_name = ABBREV_TO_NAME.get(abbrev, abbrev)
    skaters   = data.get('skaters', [])
    goalies   = data.get('goalies', [])

    if not skaters:
        return None, []

    total_shots = sum(float(s.get('shots', 0) or 0) for s in skaters)
    total_goals = sum(float(s.get('goals', 0) or 0) for s in skaters)
    total_ppg   = sum(float(s.get('powerPlayGoals', 0) or 0) for s in skaters)
    max_gp      = max((int(s.get('gamesPlayed', 0) or 0) for s in skaters), default=0)

    if max_gp == 0 or total_shots == 0:
        return None, []

    shots_f = round(total_shots / max_gp, 2)
    s_pct   = round(total_goals / total_shots * 100, 2)
    pp_pct  = round(total_ppg / (max_gp * LG_PP_OPP_PER_GAME) * 100, 2)

    # Shots against: sum goalie shotsAgainst / sum gamesStarted
    shots_a = 28.0
    if goalies:
        total_sa = sum(float(g.get('shotsAgainst', 0) or 0) for g in goalies)
        total_gs = sum(int(g.get('gamesStarted', 0) or 0) for g in goalies)
        if total_gs > 0:
            shots_a = round(total_sa / total_gs, 2)

    team_row = {
        'Team':   team_name,
        'ShotsF': shots_f,
        'PP':     pp_pct,
        'ShotsA': shots_a,
        'S%':     s_pct,
    }

    goalie_rows = []
    for g in goalies:
        name = f'{_str_name(g.get("firstName"))} {_str_name(g.get("lastName"))}'.strip()
        if not name:
            continue
        gaa = round(float(g.get('goalsAgainstAverage', 0) or 0), 3)
        sv  = g.get('savePercentage')
        if sv is None:
            sa  = float(g.get('shotsAgainst', 0) or 0)
            saves = float(g.get('saves', 0) or 0)
            sv = round(saves / sa, 4) if sa > 0 else 0.900
        else:
            sv = round(float(sv), 4)
            if sv > 1:
                sv = round(sv / 100, 4)
        gs = int(g.get('gamesStarted', 0) or 0)
        if gs < 1 or sv >= 1.0 or (gaa == 0 and sv == 0):
            continue
        goalie_rows.append({'Player': name, 'GAA': gaa, 'Sv%': sv, 'Team': team_name})

    return team_row, goalie_rows


def main():
    team_rows:   list = []
    goalie_rows: list = []

    for abbrev in sorted(ABBREV_TO_NAME.keys()):
        data = fetch_club_stats(abbrev)
        if data is None:
            continue
        t_row, g_rows = process_team(abbrev, data)
        if t_row:
            team_rows.append(t_row)
        goalie_rows.extend(g_rows)
        time.sleep(0.1)

    team_rows.sort(key=lambda r: r['Team'])
    with open(STATS_OUTPUT, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['Team', 'ShotsF', 'PP', 'ShotsA', 'S%'])
        writer.writeheader()
        writer.writerows(team_rows)
    print(f'[NHL Stats] Wrote {len(team_rows)} teams -> {STATS_OUTPUT}')

    goalie_rows.sort(key=lambda r: r['Player'])
    with open(GOALIES_OUTPUT, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['Player', 'GAA', 'Sv%', 'Team'])
        writer.writeheader()
        writer.writerows(goalie_rows)
    print(f'[NHL Stats] Wrote {len(goalie_rows)} goalies -> {GOALIES_OUTPUT}')


if __name__ == '__main__':
    main()
