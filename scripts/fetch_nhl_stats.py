"""
Fetch NHL team and goalie stats from the NHL web API.
Uses api-web.nhle.com/v1/club-stats/{abbrev}/now (one call per team).

Outputs:
  src/assets/NHL-Stats.csv   — Team,ShotsF,PP,ShotsA,S%
  src/assets/NHL-Goalies.csv — Player,GAA,Sv%,Team,GS
"""

import csv
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from game_common import NHL_ABBREV_TO_NAME, check_row_regression, make_session, update_freshness

ASSETS         = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))
STATS_OUTPUT   = os.path.join(ASSETS, 'NHL-Stats.csv')
GOALIES_OUTPUT = os.path.join(ASSETS, 'NHL-Goalies.csv')

BASE_URL = 'https://api-web.nhle.com/v1'

LG_PP_OPP_PER_GAME = 3.4

ABBREV_TO_NAME = NHL_ABBREV_TO_NAME


def _str_name(val) -> str:
    if isinstance(val, dict):
        return val.get('default', '')
    return str(val or '')


def load_existing_stats() -> dict:
    """Return {team_name: row_dict} from the existing NHL-Stats.csv, or {} if absent."""
    result: dict = {}
    if not os.path.exists(STATS_OUTPUT):
        return result
    with open(STATS_OUTPUT, encoding='utf-8') as f:
        for row in csv.DictReader(f):
            result[row.get('Team', '').strip()] = row
    return result


def load_existing_goalies() -> list:
    """Return list of row dicts from the existing NHL-Goalies.csv, or [] if absent."""
    result: list = []
    if not os.path.exists(GOALIES_OUTPUT):
        return result
    with open(GOALIES_OUTPUT, encoding='utf-8') as f:
        result = list(csv.DictReader(f))
    return result


def fetch_club_stats(session, abbrev: str) -> 'dict | None':
    """Fetch one team via the shared session (retries 429 automatically)."""
    url = f'{BASE_URL}/club-stats/{abbrev}/now'
    try:
        resp = session.get(url, timeout=15)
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
            sa    = float(g.get('shotsAgainst', 0) or 0)
            saves = float(g.get('saves', 0) or 0)
            sv = round(saves / sa, 4) if sa > 0 else 0.900
        else:
            sv = round(float(sv), 4)
            if sv > 1:
                sv = round(sv / 100, 4)
        gs = int(g.get('gamesStarted', 0) or 0)
        if gs < 1 or sv >= 1.0 or (gaa == 0 and sv == 0):
            continue
        goalie_rows.append({'Player': name, 'GAA': gaa, 'Sv%': sv, 'Team': team_name, 'GS': gs})

    return team_row, goalie_rows


def build_nhl_data(session, existing_stats: dict, existing_goalies: list) -> tuple:
    """Fetch all 32 teams; fall back to existing CSV rows for any that fail.

    Returns (team_rows, goalie_rows, failed_abbrevs).
    """
    team_rows:      list = []
    goalie_rows:    list = []
    failed_abbrevs: list = []

    for abbrev in sorted(ABBREV_TO_NAME.keys()):
        data = fetch_club_stats(session, abbrev)
        if data is None:
            failed_abbrevs.append(abbrev)
            # Merge existing rows so a partial outage doesn't blank the team
            team_name = ABBREV_TO_NAME.get(abbrev, abbrev)
            old = existing_stats.get(team_name)
            if old:
                try:
                    team_rows.append({
                        'Team':   team_name,
                        'ShotsF': float(old['ShotsF']),
                        'PP':     float(old['PP']),
                        'ShotsA': float(old['ShotsA']),
                        'S%':     float(old['S%']),
                    })
                except (ValueError, KeyError):
                    pass
            for row in existing_goalies:
                if row.get('Team', '').strip() == team_name:
                    try:
                        goalie_rows.append({
                            'Player': row['Player'].strip(),
                            'GAA':    float(row['GAA']),
                            'Sv%':    float(row['Sv%']),
                            'Team':   team_name,
                            'GS':     int(row.get('GS', 0) or 0),
                        })
                    except (ValueError, KeyError):
                        pass
            continue

        t_row, g_rows = process_team(abbrev, data)
        if t_row:
            team_rows.append(t_row)
        goalie_rows.extend(g_rows)
        time.sleep(0.1)

    return team_rows, goalie_rows, failed_abbrevs


def main():
    session          = make_session()
    existing_stats   = load_existing_stats()
    existing_goalies = load_existing_goalies()

    team_rows, goalie_rows, failed_abbrevs = build_nhl_data(session, existing_stats, existing_goalies)
    failed_count = len(failed_abbrevs)

    if failed_abbrevs:
        print(f'::warning:: [NHL Stats] {failed_count} team(s) failed after retries: {failed_abbrevs}')
    nhl_status = 'partial' if failed_count > 0 else 'ok'

    team_rows.sort(key=lambda r: r['Team'])
    if not check_row_regression('nhl_stats', len(team_rows)):
        update_freshness('nhl_stats', len(team_rows), status='stale_kept')
        print('::warning:: [NHL Stats] Row-count regression on team stats — keeping existing CSV.')
        sys.exit(0)
    with open(STATS_OUTPUT, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['Team', 'ShotsF', 'PP', 'ShotsA', 'S%'])
        writer.writeheader()
        writer.writerows(team_rows)
    print(f'[NHL Stats] Wrote {len(team_rows)} teams -> {STATS_OUTPUT}')
    update_freshness('nhl_stats', len(team_rows), status=nhl_status)

    # Sort goalies by most games started, tiebreak by lower GAA
    goalie_rows.sort(key=lambda r: (-r['GS'], r['GAA']))
    if not check_row_regression('nhl_goalies', len(goalie_rows)):
        update_freshness('nhl_goalies', len(goalie_rows), status='stale_kept')
        print('::warning:: [NHL Stats] Row-count regression on goalies — keeping existing CSV.')
        sys.exit(0)
    with open(GOALIES_OUTPUT, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['Player', 'GAA', 'Sv%', 'Team', 'GS'])
        writer.writeheader()
        writer.writerows(goalie_rows)
    print(f'[NHL Stats] Wrote {len(goalie_rows)} goalies -> {GOALIES_OUTPUT}')
    update_freshness('nhl_goalies', len(goalie_rows), status=nhl_status)

    if failed_count > 3:
        print(f'[NHL Stats] ERROR: {failed_count} teams failed after retries — exiting non-zero.')
        sys.exit(1)


if __name__ == '__main__':
    main()
