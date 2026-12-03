# Player matchup and injury context

## What the model now attaches to each prop line

The pre-game player context is split into separate, inspectable signals:

1. **Opponent production allowed by position group** — the target player's current ESPN roster position is grouped into Guard, Forward or Center. Historical opponent box scores are grouped by team-game and position. At least five complete team games are required. The displayed value is production allowed to that group, not a claim that the opponent is weak against every player at that position.
2. **Direct defender matchup** — when the current-season SportsDataverse `nba_stats_game_matchups` release contains a historical pairing for this exact offensive player against a defender on the upcoming opponent, the highest-minute pairing is shown as a historical direct matchup.
3. **Likely defenders** — if no direct pairing exists, the app lists the opponent defenders who historically spent the most matchup minutes against players in the same broad role group (Guard, Forward or Center). This is a candidate list, not a projected starting lineup or guaranteed assignment. Candidates are limited to defenders who historically guarded at least three current teammates from the same broad role group for a combined 60+ matchup minutes. The source is game-level: the offensive and defensive team IDs are retained for each actual game, so historical trade assignments are attributed to the team that played that game.
4. **Confirmed teammate absences** — only current ESPN statuses explicitly marked Out/Inactive are eligible. The player must also have a historical OUT-versus-active split from official-report-derived SportsDataverse injury data. Questionable, Doubtful, Day-To-Day, unknown, and missing report entries do not receive an absence adjustment.
5. **Recent form and venue split** — the L5 average versus L10, average L10 minutes, and home/away averages from the recent sample are displayed separately; home/away splits are descriptive and are not given a numeric multiplier.
6. **Rest and schedule density** — days since the player's and both teams' previous games, back-to-back flags, and games in the prior seven days are displayed as context only; no unsupported fatigue coefficient is applied.
7. **Adjusted reference** — starts from the player's L10 mean, applies a shrunk and capped position-defense adjustment (maximum ±8%), then a shrunk historical confirmed-absence delta (capped to ±15% of the baseline). It is displayed beside the original L10 mean and offered line, with a directional Over/Under reference and an indication of whether that direction agrees with the board's existing selected side. This contextual alignment does not alter the current ranking.

## Why these factors are treated differently

- **Pace is adjusted modestly** because the [NBA Stats FAQ](https://www.nba.com/stats/help/faq) explicitly notes that faster/slower pace inflates/deflates per-game player and team totals. The reference correction is shrunk by sample size and capped at ±4%.
- **Rest and back-to-back status are shown, not converted into a fixed player-stat multiplier.** Research on NBA schedule congestion reports associations with team performance and shooting efficacy, but that does not justify applying one universal individual points/rebounds/assists penalty to every player and role. See [Esteves et al., European Journal of Sport Science](https://doi.org/10.1080/17461391.2020.1736179).
- **Teammate absence effects use the player's own recent split** where the historical sample exists. Both OUT and ACTIVE sample sizes contribute to shrinkage; target-player minutes and production per minute are shown separately so the user can see whether the observed change is mostly opportunity or rate.

## Important limits

- The reference estimate is **not a calibrated probability**, a betting recommendation, or a replacement for the market. The existing ranking and pick-history settlement logic are not changed by this feature.
- Direct NBA matchup tracking is historical season-to-date data. It does not reveal the coach's intended assignment for tonight. For that reason, direct defender history is shown as context but is not converted into a numerical projection adjustment.
- Position groups are coarse. A modern NBA defense switches, doubles, zones up and changes assignments by lineup, screen coverage and game situation.
- Position-based allowed production can be distorted by lineup composition, pace, minutes, opponent quality, injuries and small samples. It is displayed with its sample size and is not treated as an isolated causal effect.
- Historical OUT/ACTIVE splits are observational. The same games can differ in pace, opponents, game script and other absences. Shrinkage reduces small-sample influence but cannot remove confounding.
- Missing fields stay unavailable. No missing player position, injury designation, defender assignment or stat is imputed as a favorable value.
- If the SportsDataverse matchup release is temporarily unavailable, the board still builds. Position and injury context can still appear where the underlying sources support them; only direct/likely defender context is unavailable.

## Data sources and definitions

- [SportsDataverse game-level matchup dataset](https://hoopr.sportsdataverse.org/reference/load_nba_stats_game_matchups.html), built from official NBA `BoxScoreMatchupsV3` captures: offensive/defensive player and team IDs, matchup minutes, points, assists, turnovers, blocks and shooting.
- [NBA.com Stats glossary](https://www.nba.com/stats/help/glossary): defensive matchup percentage, defended field-goal percentage, player points difference, rebound chances and other tracking definitions.
- [ESPN public NBA endpoints](https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard): current roster positions, current injury report and official event box scores.
- [SportsDataverse NBA datasets](https://github.com/sportsdataverse/sportsdataverse-data): current-season player game logs and historical official-report-derived injury designations.

## Validation policy

The engine requires a normalized full-name crosswalk between ESPN props and NBA Stats player IDs, exact game-level team IDs for defender attribution, exact team resolution for the opponent, pre-game game-log cutoffs for position context, and explicit Out/Inactive status for injury adjustments. The test suite covers game-level aggregation, current-opponent filtering, trade-safe team attribution, direct defender joins, shrinkage, and exclusion of Questionable statuses.

The next step before using the adjusted reference as a probability model is historical walk-forward backtesting with archived pre-game inputs, calibration (Brier score/log loss), and comparison against a no-context baseline. Until then, the reference is explanatory context only.


### Direct defender data source and freshness

The direct/likely-defender layer now reads the current-season `game_matchups_{season_end}.parquet` release from SportsDataverse's `nba_stats_game_matchups` dataset. The dataset is built from official NBA `BoxScoreMatchupsV3` captures and contains one offensive-player/defender pair per game, including both teams, matchup time, points, assists, turnovers, blocks and shooting. The app aggregates only regular-season rows and caches the result for six hours.

This replaces live requests to `stats.nba.com` from GitHub Actions, where NBA Stats frequently rejects or times out data-center traffic. Per-game team IDs also avoid assigning historical matchups to a player's current team after a trade. Player identity is crosswalked by normalized full name because ESPN roster IDs and NBA Stats person IDs are different namespaces.

Source documentation: https://hoopr.sportsdataverse.org/reference/load_nba_stats_game_matchups.html
Dataset release: https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nba_stats_game_matchups

A defender shown in the card is a historical observed matchup, not a forecast of the defender who will guard the player next game. Current likely defenders are inferred only from repeated matchup history against multiple current teammates and remain labelled as candidates.


### Why direct defender history is not a projection multiplier

The NBA's matchup tracking reports who actually defended whom and the outcomes while that pairing was on court; it does not identify the next game's intended assignment. A recent 2026 preprint on role similarity and teammate minutes found a small within-game association with minutes allocation, but did not find a statistically detectable reduction in retrospective minute-forecast error from that similarity feature. The app therefore keeps defender history descriptive and does not add a made-up universal points/assists/rebounds multiplier. The adjusted reference uses only the independently measured position-defense, pace and confirmed-absence adjustments described above.

Research: [Who Fills the Gap? Role Similarity and Teammates' Minutes When NBA Players Are Ruled Out](https://arxiv.org/abs/2611.34688).


### Matchup history quality controls (December 2026)

- Direct offensive-player/defender pairs now retain the latest observed game date, joined by the official NBA game ID to the season game-log feed. The UI shows up to three observed defenders, ordered by most recent appearance (then total matchup minutes), rather than presenting one season-total leader as if it were the current assignment.
- Missing provider statistics remain null. A missing points/assists/turnovers/blocks/shooting value is never silently converted to zero; aggregate fields that contain incomplete source observations are withheld instead of being presented as complete totals.
- Historical candidate defenders are derived from actual BoxScoreMatchupsV3 pairs involving current teammates in the target player's broad role group. The defender's roster position is displayed when available, but a missing defender-position label does not discard an otherwise valid observed pairing. Candidates remain explicitly labelled as historical usage, not a confirmed next-game assignment.
- Candidate totals aggregate matchup minutes across several current teammates. The UI therefore reports the number of teammates represented and does not mislabel combined multi-player totals as one player's points allowed or games.
- The direct and candidate layers remain descriptive context. They do not change the L10-based reference projection or the TOP PICK ranking.
- Current target-player props with explicit Out, Out For Season, Inactive, Injured Reserve or Suspended designations are removed from new pick candidates. Questionable, Doubtful and Day-To-Day are not treated as confirmed absences.
- Historical same-day injury reports are used only when their report timestamp is earlier than the exact game tip-off timestamp in the NBA Stats schedules dataset; reports after tip-off are excluded to avoid leakage.


### Per-minute normalization and matchup stat rates

The position-defense comparison now normalizes opponent production to 36 player-minutes for the exact roster position. For each completed team game, the engine sums the market statistic across all opposing players listed at that position, divides by their combined minutes, and scales to 36 minutes. This avoids treating a position's raw team-game total as if it were directly comparable when the opponent used that position for very different amounts of playing time. The UI labels the measure as per 36 minutes; it is not a prediction of the target player's minutes.

Direct defender cards report per-game averages of the offensive player's points, assists, turnovers, blocks and made threes accrued only while the observed defender/player pairing was active, alongside total matchup minutes, number of games, cumulative matchup FG%, and the most recent observation date. These are pairing-level descriptive stats, not the player's full-game averages and not a causal estimate of defensive impact.


### Versioned snapshots and walk-forward validation

The current per-36 position-defense definition is matchup-context schema version 2. Earlier archived version-1 snapshots retain their original per-game position values and are not mixed into version-2 position-defense direction groups. Direct matchup, pace, injury and rest comparisons may still use earlier snapshots where those fields have the same meaning.

Every build recalculates `site/data/matchup_backtest.json` from the full pick archive after settlement. Only archived pre-game snapshots and final WIN/LOSS results are used; pending, push and void picks are excluded from hit-rate/ROI calculations. The report separates settled picks with context from older settled picks without it, reports Wilson 95% hit-rate intervals and unit ROI at captured odds, and counts distinct event/player/market clusters to make correlated picks visible. Fewer than 30 distinct clusters is labelled insufficient sample. The report is descriptive and never changes the pick ranking.


### Teammate-based defender candidates

Direct historical pairings are removed when current-team evidence conflicts with the opponent. If no current-team evidence exists, a direct pairing remains historical-only and the UI explicitly marks the current team as unverified. Likely-defender candidates require verified current-team membership, at least two recent appearances and an average of at least 10 minutes across their last ten games for that team, so a former or inactive player is not presented as a likely current assignment.

The candidate list is now independent of whether the featured player already has direct historical pairings. It uses only other current teammates in the same broad role group, matched to the opponent by official team IDs. The featured player's own direct pairings are excluded from this candidate evidence, and defenders already shown in the direct list are not repeated. At least three identified current teammates and 45 combined matchup minutes are required. The threshold is intentionally a candidate-screening rule only; these candidates are never used as a numeric projection multiplier. The diagnostics expose how many offers had role history and how many met the threshold, so an empty candidate list can be distinguished from missing provider data.
