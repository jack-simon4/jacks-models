import { Component, OnDestroy, OnInit } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Meta, Title } from '@angular/platform-browser';
import { forkJoin, of, Subscription } from 'rxjs';
import { catchError, map } from 'rxjs/operators';
import { environment } from '../../environments/environment';
import { GameStatsService } from '../shared/game-stats.service';

interface UnifiedPick {
  rank: number;
  sport: string;
  league?: string;
  matchup: string;
  homeTeam: string;
  awayTeam: string;
  pick: string;
  winProb: number;
  confidence: string;
  predictedScore: string;
  odds?: string;
  gameTime?: string;
  spreadEdge?: number;   // model margin minus Vegas margin; + = model likes home more
  vegasSpread?: number;  // Vegas home-team line (+ = home favored)
  atsPick?: string;      // team the model implies as ATS bet (derived from spreadEdge sign)
}

@Component({
  selector: 'app-home',
  templateUrl: './home.component.html',
  styleUrls: ['./home.component.css']
})
export class HomeComponent implements OnInit, OnDestroy {

  topPicks: UnifiedPick[] = [];
  topPicksLoading = true;

  nflProps: { rank: number; name: string; team: string; opponent: string; position: string; projYards: number; projTDs: number; projRec?: number; statLabel: string; matchup: string }[] = [];
  private allNflProps: typeof this.nflProps = [];
  nflPositionFilter: 'ALL' | 'QB' | 'RB' | 'WR' | 'TE' = 'ALL';

  homeStats: { sport: string; mlPct: number | null; atsPct: number | null; atsTot: number; games: number }[] = [
    { sport: 'NFL',   mlPct: null, atsPct: null, atsTot: 0, games: 0 },
    { sport: 'NBA',   mlPct: null, atsPct: null, atsTot: 0, games: 0 },
    { sport: 'NCAAM', mlPct: null, atsPct: null, atsTot: 0, games: 0 },
  ];

  private subs = new Subscription();

  constructor(private http: HttpClient, private titleService: Title, private metaService: Meta, private gameStats: GameStatsService) {}

  ngOnInit() {
    this.titleService.setTitle("Jack's Models | Free Sports Prediction Models");
    this.metaService.updateTag({ name: 'description', content: "Free stat-driven sports predictions for NFL, NBA, MLB, NHL, NCAAF, NCAAM and Soccer. Run any matchup instantly." });
    this.loadAllPicks();
    this.loadNFLProps();
    this.subs.add(this.gameStats.games$.subscribe(games => {
      const completed = games.filter(g =>
        g.actualHomeScore    != null && g.actualAwayScore    != null &&
        g.predictedHomeScore != null && g.predictedAwayScore != null
      );
      this.homeStats = this.homeStats.map(s => {
        const sg = completed.filter(g => g.sport === s.sport);
        if (sg.length === 0) return { ...s, mlPct: null, atsPct: null, atsTot: 0, games: 0 };
        const mlWins    = sg.filter(g => this.gameStats.mlCorrect(g)).length;
        const atsWins   = sg.filter(g => this.gameStats.atsResult(g) === 'win').length;
        const atsLosses = sg.filter(g => this.gameStats.atsResult(g) === 'loss').length;
        const atsPushes = sg.filter(g => this.gameStats.atsResult(g) === 'push').length;
        const atsDec    = atsWins + atsLosses;
        return {
          sport:   s.sport,
          mlPct:   Math.round(mlWins / sg.length * 100),
          atsPct:  atsDec > 0 ? Math.round(atsWins / atsDec * 100) : null,
          atsTot:  atsWins + atsLosses + atsPushes,
          games:   sg.length,
        };
      });
    }));
  }

  ngOnDestroy(): void { this.subs.unsubscribe(); }

  private atsPick(homeTeam: string, awayTeam: string, spreadEdge: number | undefined): string | undefined {
    if (spreadEdge == null) return undefined;
    return spreadEdge > 0 ? homeTeam : awayTeam;
  }

  /** Returns the spread as shown from the ATS pick team's perspective, e.g. "+14.5" or "-5.5". */
  spreadForAtsPick(pick: UnifiedPick): string {
    if (pick.vegasSpread == null) return '';
    const team = pick.atsPick ?? pick.pick;
    const isHome = team === pick.homeTeam;
    // vegasSpread positive = home favored (ESPN convention, used by all pick scripts)
    const teamSpread = isHome ? -pick.vegasSpread : pick.vegasSpread;
    const sign = teamSpread >= 0 ? '+' : '';
    return `${sign}${teamSpread.toFixed(1)}`;
  }

  private normalizeMlb(p: any): UnifiedPick {
    return {
      rank: 0,
      sport: 'MLB',
      homeTeam: p.homeTeam ?? '',
      awayTeam: p.awayTeam ?? '',
      matchup: p.matchup ?? `${p.awayTeam} @ ${p.homeTeam}`,
      pick: p.pick,
      winProb: p.winProb ?? 0,
      confidence: p.confidence ?? '',
      predictedScore: p.predictedScore ?? '',
      odds: p.odds,
      gameTime: p.gameTime,
    };
  }

  private normalizeFootball(p: any, sport: 'NFL' | 'NCAAF'): UnifiedPick | null {
    if (!p.confidence) return null;
    const aSc = p.predictedAwayScore ?? p.awayPredicted ?? 0;
    const hSc = p.predictedHomeScore ?? p.homePredicted ?? 0;
    const aAbbr = (p.awayTeam ?? '').slice(0, 4).toUpperCase();
    const hAbbr = (p.homeTeam ?? '').slice(0, 4).toUpperCase();
    return {
      rank: 0,
      sport,
      homeTeam: p.homeTeam ?? '',
      awayTeam: p.awayTeam ?? '',
      matchup: `${p.awayTeam} @ ${p.homeTeam}`,
      pick: p.pick,
      winProb: p.winProb ?? 0,
      confidence: p.confidence,
      predictedScore: `${aAbbr} ${aSc} – ${hAbbr} ${hSc}`,
      gameTime: p.gameTime,
      spreadEdge: p.spreadEdge,
      vegasSpread: p.vegasSpread,
      atsPick: this.atsPick(p.homeTeam, p.awayTeam, p.spreadEdge),
    };
  }

  private normalizeNBA(p: any): UnifiedPick | null {
    if (!p.confidence) return null;
    const aSc = Math.round(p.predictedAwayScore ?? 0);
    const hSc = Math.round(p.predictedHomeScore ?? 0);
    return {
      rank: 0,
      sport: 'NBA',
      homeTeam: p.homeTeam ?? '',
      awayTeam: p.awayTeam ?? '',
      matchup: `${p.awayTeam} @ ${p.homeTeam}`,
      pick: p.pick,
      winProb: p.winProb ?? 0,
      confidence: p.confidence,
      predictedScore: `${aSc} – ${hSc}`,
      gameTime: p.gameTime,
      spreadEdge: p.spreadEdge,
      vegasSpread: p.vegasSpread,
      atsPick: this.atsPick(p.homeTeam, p.awayTeam, p.spreadEdge),
    };
  }

  private normalizeNCAAM(p: any): UnifiedPick | null {
    if (!p.confidence) return null;
    return {
      rank: 0,
      sport: 'NCAAM',
      homeTeam: p.homeTeam ?? '',
      awayTeam: p.awayTeam ?? '',
      matchup: `${p.awayTeam} @ ${p.homeTeam}`,
      pick: p.pick,
      winProb: p.winProb ?? 0,
      confidence: p.confidence,
      predictedScore: `${p.awayTeam.slice(0,6)} ${p.predictedAwayScore} – ${p.homeTeam.slice(0,6)} ${p.predictedHomeScore}`,
      gameTime: p.gameTime,
      spreadEdge: p.spreadEdge,
      vegasSpread: p.vegasSpread,
      atsPick: this.atsPick(p.homeTeam, p.awayTeam, p.spreadEdge),
    };
  }

  private normalizeNHL(p: any): UnifiedPick | null {
    if (!p.confidence) return null;
    const aSc = (p.predictedAwayScore ?? 0) as number;
    const hSc = (p.predictedHomeScore ?? 0) as number;
    return {
      rank: 0,
      sport: 'NHL',
      homeTeam: p.homeTeam ?? '',
      awayTeam: p.awayTeam ?? '',
      matchup: `${p.awayTeam} @ ${p.homeTeam}`,
      pick: p.pick,
      winProb: p.winProb ?? 0,
      confidence: p.confidence,
      predictedScore: `${aSc.toFixed(1)} – ${hSc.toFixed(1)}`,
      gameTime: p.gameTime,
    };
  }

  private normalizeSoccer(g: any): UnifiedPick | null {
    const wp = g.homeWinProb ?? 0.5;
    const edge = Math.abs(wp - 0.5);
    if (edge < 0.05) return null;

    let confidence = '';
    if      (edge >= 0.18) confidence = 'Elite';
    else if (edge >= 0.10) confidence = 'Strong';
    else if (edge >= 0.05) confidence = 'Lean';

    const pickIsHome = wp >= 0.5;
    const pick       = pickIsHome ? g.homeTeam : g.awayTeam;
    const pickWp     = pickIsHome ? wp : 1 - wp;
    const hPred      = (g.predictedHomeScore ?? 0) as number;
    const aPred      = (g.predictedAwayScore ?? 0) as number;
    const aAbbr      = (g.awayTeam ?? '').slice(0, 4).toUpperCase();
    const hAbbr      = (g.homeTeam ?? '').slice(0, 4).toUpperCase();

    return {
      rank: 0,
      sport: 'Soccer',
      league: g.league,
      homeTeam: g.homeTeam ?? '',
      awayTeam: g.awayTeam ?? '',
      matchup: `${g.awayTeam} @ ${g.homeTeam}`,
      pick,
      winProb: Math.round(pickWp * 1000) / 1000,
      confidence,
      predictedScore: `${aAbbr} ${aPred.toFixed(1)} – ${hAbbr} ${hPred.toFixed(1)}`,
      gameTime: g.gameTime,
    };
  }

  private loadAllPicks() {
    const now = new Date();
    // Today's date in ET (en-CA locale returns YYYY-MM-DD)
    const todayET = now.toLocaleDateString('en-CA', { timeZone: 'America/New_York' });

    // Returns the ET calendar date of a UTC game-time string as YYYY-MM-DD
    const etDate = (iso: string) =>
      new Date(iso).toLocaleDateString('en-CA', { timeZone: 'America/New_York' });

    // A game is "today" in ET and hasn't started yet
    const isTodayUnstarted = (gameTime: string | undefined) => {
      if (!gameTime) return false;
      return etDate(gameTime) === todayET && new Date(gameTime) >= now;
    };

    const mlb$ = this.http.get<any[]>(environment.topPicksUrl).pipe(
      map(picks => (picks ?? [])
        .filter(p => p.confidence)
        .map(p => this.normalizeMlb(p))),
      catchError(() => of([] as UnifiedPick[]))
    );

    const ncaam$ = this.http.get<any[]>('assets/ncaam-picks.json').pipe(
      map(picks => (picks ?? [])
        .filter(p => isTodayUnstarted(p.gameTime))
        .map(p => this.normalizeNCAAM(p))
        .filter((p): p is UnifiedPick => p !== null)),
      catchError(() => of([] as UnifiedPick[]))
    );

    const nba$ = this.http.get<any[]>('assets/nba-picks.json').pipe(
      map(picks => (picks ?? [])
        .filter(p => isTodayUnstarted(p.gameTime))
        .map(p => this.normalizeNBA(p))
        .filter((p): p is UnifiedPick => p !== null)),
      catchError(() => of([] as UnifiedPick[]))
    );

    const nhl$ = this.http.get<any[]>('assets/nhl-picks.json').pipe(
      map(picks => (picks ?? [])
        .filter(p => isTodayUnstarted(p.gameTime))
        .map(p => this.normalizeNHL(p))
        .filter((p): p is UnifiedPick => p !== null)),
      catchError(() => of([] as UnifiedPick[]))
    );

    const nfl$ = this.http.get<any[]>('assets/nfl-picks.json').pipe(
      map(picks => (picks ?? [])
        .filter(p => isTodayUnstarted(p.gameTime))
        .map(p => this.normalizeFootball(p, 'NFL'))
        .filter((p): p is UnifiedPick => p !== null)),
      catchError(() => of([] as UnifiedPick[]))
    );

    const ncaaf$ = this.http.get<any[]>('assets/ncaaf-picks.json').pipe(
      map(picks => (picks ?? [])
        .filter(p => isTodayUnstarted(p.gameTime))
        .map(p => this.normalizeFootball(p, 'NCAAF'))
        .filter((p): p is UnifiedPick => p !== null)),
      catchError(() => of([] as UnifiedPick[]))
    );

    const soccer$ = this.http.get<any>('assets/soccer-today.json').pipe(
      map(data => ((data?.upcoming ?? []) as any[])
        .filter((g: any) => g.gameDate === todayET)
        .map((g: any) => this.normalizeSoccer(g))
        .filter((p): p is UnifiedPick => p !== null)),
      catchError(() => of([] as UnifiedPick[]))
    );

    forkJoin([mlb$, nfl$, ncaaf$, soccer$, nhl$, nba$, ncaam$]).subscribe(([mlb, nfl, ncaaf, soccer, nhl, nba, ncaam]) => {
      const all = [...mlb, ...nfl, ...ncaaf, ...soccer, ...nhl, ...nba, ...ncaam]
        .filter(p => p.spreadEdge != null)
        // Exclude extreme spreads (>25 pts) — model isn't calibrated for such mismatches
        .filter(p => p.vegasSpread == null || Math.abs(p.vegasSpread) <= 25);
      all.sort((a, b) => Math.abs(b.spreadEdge!) - Math.abs(a.spreadEdge!));
      this.topPicks = all.slice(0, 5).map((p, i) => ({ ...p, rank: i + 1 }));
      this.topPicksLoading = false;
    });
  }

  private loadNFLProps() {
    this.http.get<any[]>('assets/nfl-player-props.json').subscribe({
      next: (props) => {
        this.allNflProps = (props ?? []).map((p, i) => ({
          rank:      i + 1,
          name:      p.name,
          team:      p.team,
          opponent:  p.opponent,
          position:  p.position,
          projYards: p.projYards,
          projTDs:   p.projTDs,
          projRec:   p.projRec ?? undefined,
          statLabel: p.statLabel,
          matchup:   p.matchup,
        }));
        this.applyNflPositionFilter();
      },
      error: () => {}
    });
  }

  setNflPositionFilter(pos: typeof this.nflPositionFilter) {
    this.nflPositionFilter = pos;
    this.applyNflPositionFilter();
  }

  private applyNflPositionFilter() {
    const filtered = this.nflPositionFilter === 'ALL'
      ? this.allNflProps
      : this.allNflProps.filter(p => p.position === this.nflPositionFilter);
    this.nflProps = filtered.slice(0, 5).map((p, i) => ({ ...p, rank: i + 1 }));
  }
}
