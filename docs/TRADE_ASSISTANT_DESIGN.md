# RosterTheory Trade Assistant design

Status: Approved baseline; timed finder and roster-plausibility revisions added October 8, 2026
Created: September 4, 2026 (America/Los_Angeles)  
Authority: `docs/TRADE_ASSISTANT_REQUIREMENTS.md`  
Scope: Design only; this document does not authorize implementation

Loading rule: do not load this document by default. Read it only for Trade
Assistant architecture, data flow, interfaces, implementation, design review,
or task-list creation. Startup, status, requirements-only, Draft Assistant,
test, and unrelated work must not load it.

Planned delivery tasks and their section-level context references are in
`docs/TRADE_ASSISTANT_TASKS.md`.

The implemented TA-1315 contract in sections 11-15 supersedes the former
target-first package search and its lane/shape evaluation budgets for fresh
searches. See the [finder guide](TRADE_FINDER.md) and
[implementation record](COMPLETED_TRADE_ASSISTANT_TA_1315.md). Saved legacy
searches retain their replay path. Football decision policy remains separate
from execution controls.

Approved shared-boundary revision: [modular architecture](MODULAR_ARCHITECTURE.md).
It maps the extraction of responsibilities described in sections 2-5 and adds
migration gates alongside sections 15-16. It does not replace Trade policy or
authorize implementation without a separate active milestone.

## 1. Design outcome

The Trade Assistant will be a separate, read-only product surface built on a
small shared football-analysis core. It will not be a mode inside the draft
watcher and will not import draft acquisition policy.

The first release will:

- refresh one Sleeper redraft league into a reproducible analysis snapshot;
- build independent, horizon-matched selected-expert and market-consensus value
  boards, using weekly proxy data only until ROS publishes;
- assign a common league-scored projection curve to each board's own player
  order;
- evaluate the user's and partner's legal weekly lineups before and after a
  package, including any required add or drop;
- report expected points, usable depth, market fairness, and risk separately;
- discover buy-low, sell-high, consolidation, and need-fit targets from
  selected/market gaps, optional supported trade-market prices, leakage-safe
  recent-performance context, and exact roster utility;
- construct baseline roster upgrades independently of target labels, rotating
  exact evaluation across opponents and all nine one-to-three-player shapes; and
- emit a clearly labeled terminal report plus a local evidence bundle.

The design adopts the proposed requirements defaults: balanced expected points
is primary, conservative diversification and playoff emphasis are visible
sensitivities, entered-package evaluation is validated before automated
search, and the MVP is player-only 2026 redraft.

## 2. System shape

```text
 Sleeper API             FantasyPros API        audited local configuration
      |                         |                            |
      +------------ provider retrieval and cache -----------+
                                |
                       normalized snapshot
                 identity + league + schedule + provenance
                                |
             +------------------+------------------+
             |                                     |
       shared football core                  Trade Assistant
   scoring / lineup / replacement       value boards / risk / packages
             |                                     |
             +------------------+------------------+
                                |
                   trade application service
                                |
                 CLI report + JSON/CSV evidence

 Draft Assistant ----------------------------------------------
 stays operationally separate; it may consume proven shared primitives later
```

Dependency direction is one way: `trade` may depend on `core` and `providers`;
`core` and `providers` may not depend on `trade` or draft policy. The Draft
Assistant will not be moved wholesale during trade work. Shared extraction is
additive and regression-tested so the September 7 League Beta path remains stable.

## 3. Package boundaries

The target source layout is:

```text
src/roster_theory/
  core/
    models.py
    identity.py
    provenance.py
    scoring.py
    lineup.py
    replacement.py
  providers/
    base.py
    sleeper.py
    fantasypros.py
    cache.py
  trade/
    models.py
    snapshot.py
    experts.py
    value_boards.py
    weekly_value.py
    risk.py
    evaluator.py
    search.py
    report.py
    service.py
  cli.py
```

The filenames are design targets, not permission for a broad refactor.

| Boundary | Owns | Must not own |
| --- | --- | --- |
| `core.models` | normalized immutable football entities | provider payloads or feature scores |
| `core.identity` | explicit ID joins and ambiguity reports | fuzzy silent matches |
| `core.provenance` | capture times, horizons, hashes, warnings | network retrieval |
| `core.scoring` | Sleeper-stat scoring rules | draft rank or trade policy |
| `core.lineup` | legal maximum-weight lineup assignment | roster acquisition decisions |
| `core.replacement` | current free-agent and waiver floors | ADP or next-pick survival |
| `providers` | read-only retrieval, retry, rate limit, raw cache | recommendation logic |
| `trade.value_boards` | active-horizon aggregation and rank-slot value curves | weekly lineup selection |
| `trade.weekly_value` | week-aware team marginal value | market acceptance claims |
| `trade.risk` | transparent scenarios and correlation evidence | hidden composite penalty |
| `trade.evaluator` | apply and score one package symmetrically | league-wide enumeration |
| `trade.search` | prune, enumerate, and rank candidate packages | provider calls |
| `trade.report` | terminal/JSON/CSV presentation | football calculations |
| `trade.service` | orchestration and completeness gates | low-level parsing |

The existing top-level `sleeper.py`, `fantasypros.py`, `rankings.py`, and
simulation helpers remain compatibility surfaces initially. New provider
adapters may wrap their tested clients. A shared primitive is extracted only
when trade needs it, its feature-neutral contract is clear, and the existing
draft tests continue to pass.

## 4. Core data contracts

Use frozen, slotted dataclasses at calculation boundaries and plain JSON-safe
dictionaries only at provider and serialization edges.

### 4.1 Provenance

`DataStamp` contains:

- `source`, `endpoint`, and optional provider dataset name;
- `captured_at`, `season`, `week`, and `horizon_start`/`horizon_end`;
- scoring label and normalized scoring hash when applicable;
- request-parameter hash, payload hash, and cache status;
- freshness limit, freshness result, and licensing/export restriction; and
- warnings describing unavailable provider timestamps or partial coverage.

`AnalysisManifest` contains an analysis ID, league/user identity, current NFL
week, evaluation horizon, configuration hash, deterministic scenario seed,
all `DataStamp` records, coverage checks, warnings, and input file hashes. The
analysis ID is a SHA-256 hash of normalized inputs plus configuration, not a
random identifier.

### 4.2 Football entities

- `Player`: canonical internal ID, Sleeper ID, FantasyPros ID, name, NFL team,
  eligible positions, active/injury fields, and identity confidence.
- `LeagueRules`: league/season identity, team count, roster slots, scoring,
  reserve/IR/taxi rules exposed by Sleeper, transaction/trade settings, and
  playoff/championship weeks.
- `FantasyTeam`: roster ID, owner ID, display name, player IDs, starter IDs,
  reserve/IR IDs, and standing fields.
- `FantasyWeek`: NFL week, fantasy matchup ID/opponent where known, playoff
  weight, bye/game availability, and source status.
- `Projection`: player, kind (`ROS` or `WEEKLY`), week/horizon, raw stat line,
  league-scored points, source consensus, and coverage status.
- `RankObservation`: player, board source, expert ID, position/overall rank,
  tier, scoring, horizon, updated time, and contributor metadata.

### 4.3 Valuation and trade entities

- `ValueBoard`: board ID (`selected_raw`, `selected_final`, or `market`),
  ordered rank records, aligned positional curve, overall-rank curve,
  replacement baseline, completeness, and provenance.
- `PlayerValue`: raw projection, raw projection rank, positional aligned
  points, overall reconciled points, common-baseline VORP, tier, rank
  disagreement, weekly team use, and warnings for each view.
- `TradeMarketBoard`: optional weekly cross-position exchange prices, source
  week, scoring/format variant, prior-week change, completeness, freshness,
  identity resolution, and provenance. `ECR-PROXY` is a distinct mode, not a
  fabricated instance of this board.
- `PerformanceResidual`: player, completed week, pregame expectation capture,
  actual league-compatible result, point/rank residual, availability state,
  inclusion decision, and provenance.
- `TradeTarget`: opportunity kind (`BUY_LOW`, `SELL_HIGH`, `CONSOLIDATE`, or
  `NEED_FIT`), player/owner, intrinsic and market evidence, recent-performance
  context, roster fit/disposability, package availability, and warnings.
- `TradeAsset`: tagged union beginning with `PlayerAsset`; future asset tags do
  not enter the MVP evaluator.
- `TradePackage`: exactly two roster IDs, assets moving each direction, and
  explicit or automatically proposed secondary adds/drops.
- `TeamImpact`: weekly starter points, weighted horizon points, usable-depth
  value, replacement exposure, best/worst week, playoff delta, and risk profile
  before/after/delta.
- `TradeEvaluation`: legality, value sent/received under each board, an
  intrinsic user outcome (`WIN`, `NEUTRAL`, or `LOSS`), an independent market-
  fairness result (`FAIR`, `USER_UNDERPAY`, `USER_OVERPAY`, `ECR-PROXY`, or
  `UNAVAILABLE`), both `TeamImpact` results, recommendation label, reversal
  conditions, warnings, and manifest reference.

Every calculation uses canonical internal player IDs. User-entered names are
resolved to a unique Sleeper rostered player before evaluation; ambiguous or
unmatched names stop the analysis.

## 5. Provider design

### 5.1 Provider protocols

`providers.base` defines small `typing.Protocol` interfaces rather than one
large client:

- `LeagueStateSource`: league, users, rosters, NFL state, matchups, and
  transactions;
- `PlayerDirectorySource`: canonical player metadata and external IDs;
- `RankingSource`: consensus, individual expert ranks, and expert metadata;
- `ProjectionSource`: ROS and weekly stat projections;
- `AvailabilitySource`: injury and news records; and
- `PlayerPointsSource`: historical weekly fantasy points for validation and
  correlation research.

Protocols make recorded fixtures first-class and let a future assistant reuse
only the sources it needs. Provider-native fields remain in raw cache files;
the rest of the application consumes normalized models.

### 5.2 Sleeper adapter

The adapter extends the tested read-only client with these documented calls:

| Need | Endpoint |
| --- | --- |
| current NFL week | `GET /state/nfl` |
| rules and scoring | `GET /league/{league_id}` |
| ownership/starters | `GET /league/{league_id}/rosters` |
| owner/team names | `GET /league/{league_id}/users` |
| league schedule/results | `GET /league/{league_id}/matchups/{week}` |
| prior moves/trades | `GET /league/{league_id}/transactions/{week}` |
| playoff evidence | winners/losers bracket endpoints when relevant |
| player identity | `GET /players/nfl` |
| optional popularity | trending add/drop endpoints |

League, users, rosters, and NFL state are fetched together at the start of
every recommendation. The full player directory is reused for at most 24
hours. Matchups and transactions are fetched only for the weeks required by
the analysis. Trending data is optional context and never fills a rank.

The normalizer must not assume that every future matchup endpoint is populated
or that every league setting uses the same key. It records missing future
opponents and derives the evaluation horizon from verified league settings.
If championship week, trade deadline, or future pairings cannot be verified,
the affected output is labeled or stopped according to the completeness gate.

### 5.3 FantasyPros adapter

The existing HOF client supplies the base URL, authentication, error handling,
and secret boundary. It gains explicit methods for news, injuries, compare
players, player points, and parameterized ROS/weekly datasets only after an
authenticated schema probe verifies the 2026 responses.

The probe records shapes and counts without exporting bulk licensed rows. It
must establish:

- exact `ROS` parameters for consensus and individual rankings;
- whether overall and positional ROS ranks share one selectable expert set;
- contributor IDs, update times, tiers, and rank-spread fields;
- exact weekly and ROS projection parameters and stat coverage;
- injury/news timestamps and practice fields;
- player-points week-range and scoring behavior;
- external Sleeper IDs or other reliable cross-reference fields; and
- actual key limits and which historical seasons are available to the personal
  HOF license.

Phase 13 adds a separate capability decision for weekly redraft trade values:
verify a documented API/export and its use terms, format variants, publication
week, stable player IDs, value/change fields, and coverage. The FantasyPros
public API catalog alone is not evidence that article tables are an endpoint.
A separately documented provider is eligible when its terms authorize the use
and the same contract is verified. If no supported machine-readable source is
available, retain a provenance-checked local import boundary and `ECR-PROXY`;
never probe guessed paths, scrape article HTML, or reverse-engineer an
unpublished formula.

The design deliberately does not guess parameters that the public overview
does not specify. A failed probe disables that capability and activates the
requirements-defined degraded mode; it does not trigger scraping.

### 5.4 Call budget and caching

Before retrieval, the service builds a call plan showing required calls,
fresh-cache hits, optional calls, and remaining daily budget. FantasyPros calls
remain paced at one per second and capped by the project limit. Equivalent
requests are deduplicated by normalized endpoint and parameter hash.

Default freshness limits are configurable and shown in every report:

| Dataset | Default maximum age | Behavior when stale |
| --- | ---: | --- |
| Sleeper league/users/rosters/NFL state | current run only | recommendation stops |
| Sleeper player directory | 24 hours | refresh before analysis |
| Sleeper matchup/transaction week | current run for current week; immutable after final | stop or clearly historical |
| FantasyPros ROS dataset capture | 24 hours | refresh the dataset before analysis |
| FantasyPros ROS contributor ballot by position | 14 days | exclude the stale ballot; later material news invalidates it immediately |
| FantasyPros weekly projections/ranks | current game week; 12-hour dataset capture | week-level recommendation stops |
| supported trade-market provider/import | current provider calculation for the NFL week | disable chart-specific pricing/fairness; retain labeled `ECR-PROXY` |
| injuries and news | 2 hours | prominent warning; injured-player automation stops |
| historical player points | immutable by completed week | reuse verified cache |

When a source provides no trustworthy update time, freshness is measured from
capture time and the limitation is shown.

## 6. Snapshot and completeness pipeline

One analysis uses one immutable `TradeSnapshot`; it never reads changing cache
files midway through scoring.

1. Fetch and normalize current Sleeper league, users, rosters, NFL state, and
   player identities.
2. Resolve the user's roster from configured user ID, never from roster number
   copied from another season.
3. Derive the remaining fantasy horizon and obtain required matchup, schedule,
   bye, transaction, and playoff evidence.
4. Load fresh, horizon-matched market ECR and selected-expert observations,
   remaining weekly projections (plus direct ROS projections when available),
   and availability data.
5. Reconcile every rostered skill player and every player admitted to the
   tradeable/free-agent universe.
6. Freeze normalized inputs and create the manifest.
7. Run completeness gates before constructing values or packages.

Automated evaluation requires:

- exact league, scoring, roster-slot, user-roster, season, and current-week
  identity;
- 100% identity coverage for rostered skill players and proposed assets;
- complete ownership with no player on multiple active rosters;
- contiguous rank/projection coverage through each position's required curve;
- fresh complete market ECR and either a complete selected board or explicit
  `ECR-ONLY` mode;
- weekly projections for every likely starter in every evaluated week;
- a verified common replacement/free-agent baseline; and
- no unresolved injury/news conflict for a proposed player.

Opportunity search has the stricter requirement of complete coverage for all
players it may enumerate. A manually entered package may proceed with a smaller
complete universe only if every omitted capability is labeled and the weekly
and replacement calculations remain valid.

## 7. In-season expert and market boards

### 7.1 Selected in-season expert aggregation

Weekly in-season expert-accuracy history is stored separately from preseason
history under a trade-scoped configuration path. Selection uses normalized
annual field finishes, recency, coverage, current availability, freshness, and
contributor concentration limits. Exact years, weights, pool size, and any
anchor are outputs of the later expert-selection study, not copied constants.

During Week 1, both ownership boards deliberately reuse the
final approved Draft ranking evidence and are labeled
`EARLY_SEASON_DRAFT_ANCHOR`. This imports no ADP, acquisition timing, roster
construction, survival, or watcher policy into Trade. A provider response that
silently falls back to Draft remains invalid because this stage is selected by
RosterTheory, not inferred from response contents.

Beginning in Week 2, both selected and market ownership boards switch together to
`ROS` only when genuine ROS ranks pass coverage and freshness gates; selected
aggregation then uses only chosen in-season experts who actually contributed
ROS ranks and reweights their approved weights. If that gate fails during Week
2, retain the labeled Draft anchor for review. From Week 3 onward, stop before
any Draft-anchor extension unless it is explicitly approved.

ROS eligibility is evaluated per expert and position from the contributor's
own revision timestamp, with a 14-day hard cutoff. The consensus response or
cache timestamp cannot make an old ballot fresh. Injury, suspension,
transaction, or depth-chart news newer than a ballot invalidates that ballot
for affected players until the expert updates it or the conflict is manually
resolved and recorded.

When both horizons exist, retain two first-class views before any blend:

- `LONG_TERM`: the stage-appropriate Draft anchor during Week 1, then fresh
  ROS rank order aligned to the remaining-season point distribution; and
- `CURRENT_SIGNAL`: current-week expert and projection evidence used for
  health, role, and near-term lineup value after bye and matchup effects are
  identified.

A later `BLENDED` view must be calibrated by rolling-origin backtests. Each
forecast may use only ranks, projections, news, and statuses available at its
historical cutoff. Position-specific and freshness-dependent weights compete
against ROS-only, weekly-only, and projection-only controls; no fixed blend is
accepted merely because it looks reasonable on the current roster.

The first retrospective study substitutes the final Draft rank for unavailable
point-in-time historical ROS rank and labels every result `DRAFT_PROXY`. For
each season, position, and forecast week it compares Draft-only, weekly-only,
and a documented grid of Draft/weekly weights on a common rank-slot point
scale. It evaluates Weeks 1-3 separately and continues far enough into the
season to estimate Draft-signal decay. Raw weekly blends and bye/matchup-aware
weekly residual blends are separate candidates. The study uses rolling-origin
season holdouts, never random player-row splits, and publishes sample counts,
uncertainty, rank-slot point error, positional ordering error, and marginal
lineup-value error. Its output can calibrate the early Draft anchor but cannot
claim to validate a true ROS/weekly blend.

For each player retain:

- every contributing rank and expert weight;
- coverage and omitted-expert reasons;
- pre-shrink weighted rank (`selected_raw`);
- any approved ECR shrinkage and final selected rank (`selected_final`); and
- market ECR untouched by that shrinkage.

The opportunity report shows both pre-shrink and final gaps so shrinkage cannot
erase the signal invisibly.

### 7.2 Common rank-slot projection curve

Let `Q[p]` be the descending league-scored remaining-horizon consensus values
for position `p`, using direct ROS projections when available or the verified
sum of weekly projections otherwise. Let `r_b(x)` be player `x`'s positional
rank on board `b`, where `b` is selected or market. Then:

```text
aligned_points(b, x) = Q[position(x)][r_b(x)]
```

The projection distribution is constructed once per position and horizon.
Each board receives its own identity assignment. If the raw projection source's
RB10 is John Doe at 150 points, both boards use 150 as the RB10 slot value, but
the selected board may assign it to Joe Smith while market ECR assigns it to a
different RB10.

Coverage is fixed before sorting. Missing rows never collapse the array and
shift later rank slots. The curve includes at least the FantasyPros ROS
accuracy pools (QB25, RB50, WR60, TE20) and expands as needed to cover every
rostered player, proposed asset, and plausible waiver replacement. If either
board lacks a contiguous rank through the required position cutoff, automated
search stops.

### 7.3 Common replacement scale and cross-position value

Selected-versus-market gaps require a common numerical zero. For each
position, calculate one waiver baseline from the current unrostered player pool
using league-scored raw weekly/ROS consensus evidence and the league's legal
starter/flex demand. Apply that same numeric baseline to both aligned boards:

```text
board_vorp(b, x) = aligned_points(b, x) - common_replacement[position(x)]
```

The actual replacement-player identity and weekly add candidate remain visible
and may differ by week; they do not change the common comparison zero.

For each board independently, fit the existing pool-adjacent-violators monotone
overall-rank-to-VORP curve from positional aligned values. Apply that board's
overall ROS ranks, then re-enforce its positional order. The trade module may
reuse the proven algorithm after extracting it from draft-specific `Player`
fields; it must recalibrate the in-season fit range and any blend weight.

The primary valuation-gap fields are:

```text
rank_gap       = market_rank - selected_rank
value_gap      = market_vorp - selected_vorp
tier_gap       = market_tier - selected_tier
```

Positive `value_gap` means the market values the player more highly and is a
possible sell-high signal. Negative `value_gap` is a possible buy-low signal.
Reports state the sign convention. No gap alone becomes a recommendation.

### 7.4 Optional trade-market price board

A verified weekly trade-value source is normalized independently from selected
and market-consensus rank boards. The adapter selects only a source variant
compatible with the league's 1QB/superflex and reception/TE-premium shape.
Unsupported custom-scoring differences remain explicit because team value is
still calculated from exact Sleeper scoring.

Chart values are cross-position market-price evidence. They are not projected
points and are never subtracted directly from VORP. For target discovery, fit a
monotone percentile/tier mapping between the current complete trade-market
board and each rank-implied board, retaining the raw chart value and change.
With percentiles oriented so larger means more valuable, the primary finder
signal is `market_price_percentile - intrinsic_percentile`: positive is a
possible sell-high and negative is a possible buy-low. The Section 7.3 market-
ECR gap is corroboration or the explicit `ECR-PROXY`, not a third decision
axis.
For package fairness, use raw chart units only within one compatible source
edition and include the required add/drop and any calibrated consolidation
premium. A partial or stale chart disables those claims rather than shifting
players or filling missing prices.

The fairness result retains both raw package sums and a premium-adjusted,
normalized gap. Its sign is always from the user's perspective: positive means
the user receives more market price (`USER_UNDERPAY`), negative means the user
sends more (`USER_OVERPAY`), and only a calibrated interval is `FAIR`. The
interval and any structure premium are printed rather than hidden in a grade.

The board is a search and pricing input, not a prerequisite for exact football
analysis. `trade search` uses it to identify price gaps, construct packages,
and enforce a fairness band before spending exact-evaluation budget.
`trade evaluate` remains able to calculate the intrinsic outcome with no chart;
it adds the independent fairness result only when a fresh compatible board is
present or labels the fallback explicitly.

## 8. Weekly lineup and team value

### 8.1 Legal lineup optimizer

Extract the feature-neutral eligibility and optimal-lineup behavior currently
embedded in `simulation.py` into `core.lineup`. The implementation uses a
deterministic maximum-weight slot assignment supporting dedicated positions,
FLEX, WR/RB flex, receiver flex, and superflex. It returns selected player IDs,
slot assignments, unused players, score, and ties resolved by stable canonical
ID.

The optimizer accepts a `player -> points` mapping, so the same contract works
for weekly projections, ROS sensitivities, absences, waivers, and future
start/sit analysis. It contains no draft roster caps, rounds, ADP, or VONA.

### 8.2 Week-aware marginal value

For each team and remaining week:

1. score raw weekly stat projections under the exact Sleeper rules;
2. remove verified bye/inactive players and mark uncertain availability;
3. optimize the legal lineup;
4. repeat after the complete trade plus associated add/drop; and
5. retain lineup entrants, displaced starters, bench coverage, and delta.

The primary expected-points result is the equally weighted sum of weekly
optimal-lineup deltas. A playoff sensitivity applies explicit extra weights to
the verified playoff weeks. ROS rank-implied value constrains ownership value
and provides a model sensitivity; it does not overwrite known week-specific
matchup effects.

Usable depth is measured only when a reserve replaces a starter above the
current waiver alternative in explicit absence scenarios. There is no flat
bench bonus and no copied draft reserve weight.

### 8.3 Add/drop consequence

Apply all traded assets simultaneously. If a team finishes above its legal
active-roster count, enumerate legal drops and choose the one that maximizes
that team's post-trade weekly value; report the choice and next-best
alternative. If a team gains an open slot, propose the best eligible free-agent
add under the same calculation. The user may override either player.

IR/reserve eligibility is validated from Sleeper state when available. If the
API does not expose enough rule detail to prove legality, the evaluator reports
`MANUAL LEGALITY CHECK` rather than guessing.

### 8.4 Recent performance and target discovery

For each completed week, pair the immutable actual outcome with only the
projection or weekly rank captured before that game. Build position-aware point
and rank residuals, exclude bye/inactive and unsupported partial-game cases,
and shrink short windows toward zero. Current ROS ranks remain authoritative;
residuals are never fed back into expert order or future projections.

Target discovery is deterministic and precedes package enumeration:

1. `BUY_LOW`: selected remaining-horizon value exceeds the comparable market
   price after audited percentile/tier alignment, compatible recent residuals
   are negative when available, and the player improves a real user lineup or
   depth need.
2. `SELL_HIGH`: trade-market price exceeds selected remaining-horizon value
   after the same alignment, compatible recent residuals are positive when
   available, and the user's exact marginal cost is contained by usable depth.
3. `CONSOLIDATE`: one opponent asset materially upgrades the user's starters,
   while a pair of user assets is expendable and addresses at least two partner
   lineup/depth uses after the required drop.
4. `NEED_FIT`: the existing bilateral need/surplus path remains available when
   neither performance nor pricing supplies a valid signal.

Every target retains evidence components rather than a hidden blended score.
Targets without a passing package remain visible as `WATCH`; they are not
called obtainable.

## 9. Risk and correlation design

Risk is a vector, not a trade tax. `RiskProfile` retains:

- central weekly lineup points;
- modeled lower/upper outcomes when distribution coverage passes;
- absence-scenario lineup loss and recoverable depth;
- bye and playoff coverage;
- player-specific rank/projection disagreement;
- NFL-team starter counts and point-share concentration; and
- pairwise/offense-wide covariance evidence and confidence.

Historical weekly player points form position-pair and same-offense priors.
Current player-pair observations are used only when enough overlapping active
weeks exist and are shrunk toward those priors. The shrinkage strength, sample
count, seasons, scoring transformation, and confidence are explicit. An
unavailable or unlicensed historical dataset produces a broad scenario range,
not a fabricated correlation.

Every package is evaluated under at least:

- central weekly projections;
- independent single- and multi-starter absence sensitivities;
- an offense-wide downside multiplier applied to all starters on one NFL
  offense; and
- an offense-wide upside multiplier.

Scenario multipliers are configuration with evidence, not hidden constants.
Until calibrated outcome distributions pass backtests, reports use
`DOWNSIDE SCENARIO`, `CENTRAL`, and `UPSIDE SCENARIO`, not probabilistic P10 or
P90 labels. A later fixed-seed or hash-keyed sampler may add quantiles while
preserving identical results from identical snapshots.

For the Bengals case, the report shows Chase, Brown, and Higgins individually,
their combined expected starter share, relevant pair types, ordinary absence
coverage, offense-wide downside, and offense-upside benefit. Reducing the count
is favorable only if the acquired package clears the expected-value and team-
value gates for the chosen risk posture.

## 10. Package evaluation

`TradeEvaluator.evaluate(snapshot, package, options)` is a pure calculation:

1. validate ownership, uniqueness, supported asset types, and roster IDs;
2. apply the full exchange and resolve explicit or proposed adds/drops;
3. validate both post-trade rosters;
4. calculate sent/received selected, market-consensus, and raw values;
5. calculate both teams' weekly lineups and usable-depth deltas;
6. calculate both risk profiles and scenario deltas;
7. derive the intrinsic `WIN/NEUTRAL/LOSS` outcome from those exact team
   effects;
8. when available, compare optional trade-market package prices and derive the
   separate `FAIR/USER_UNDERPAY/USER_OVERPAY` result;
9. identify best/worst weeks and reversal conditions;
10. for unequal packages, calculate consolidation premium, roster-slot value,
   incoming-player use, and both secondary moves; and
11. derive a transparent recommendation label without collapsing the axes.

Labels do not come from one opaque grade:

| Label | Design rule |
| --- | --- |
| `ACCEPTABLE` | user intrinsic/team value is positive across required selected/reconciled views, no hard downside gate fails, and partner exact-roster impact is at least near-neutral or solves a documented need; chart fairness is reported separately |
| `TARGET` | an `ACCEPTABLE` search result also lies inside the calibrated market-price bargaining band and exploits a material intrinsic-versus-market gap or documented roster need |
| `COUNTER` | the concept helps but value, depth, risk, legality, or partner incentive misses a documented boundary that an adjacent package can address |
| `DECLINE` | user value is negative across required views, a hard completeness/legality gate fails, or downside is unacceptable under the selected posture |

Numerical boundaries are versioned configuration and require fixture and
historical calibration. The report prints the boundary values and the exact
failed/passed gates. It never estimates acceptance probability.

Reversal conditions are generated from actual sensitivity results, such as
“acceptable only if Player A is active by Week 3,” “market fairness disappears
without the proposed waiver add,” or “the conservative posture prefers the
alternative package because offense-wide downside falls.”

## 11. League-wide search

The TA-1317 v2 execution profile defaults to 30 seconds for either scope.
After construction it screens chart fairness and impossible equal-count value
losses, then checks joint lineup use for a bounded, diverse pool. A global
shortlist mixes promising opponents and shapes before exact evaluation; full
replacement, depth, risk and incoming-use checks apply only at final drill-down.
Replacement alternatives are first ranked without risk/depth work, then bounded
final move sets receive every existing gate. JSON/CSV retain screening counts,
deferred work and stage timings. Explicit v1 profiles retain the legacy search
described below for replay; old saved results are not relabeled as v2.
Entered evaluation and comparison use the shared final offer assessment with
the supported live chart provider, fresh cached fallback or explicitly imported
chart evidence and league finder policy. A first entered offer must not depend
on a prior search populating its league's archive. An explicit local import
takes precedence over the default live source. Comparisons reuse one resolved
chart, and archive validation remains specific to the requested league format.
TA-1320 derives Stats Guy `tep` and `passTd` tiers from actual league scoring,
checks provider echoes and fingerprints them with the redraft/QB format.
Archives are namespaced by provider/profile; blended legacy boards cannot be
used as compatible fallbacks. Reception scoring remains a documented market
blend. Stats Guy's embedded premium disables extra app premium in both candidate
construction and final pricing; raw source values are retained unchanged.
Chart provider/date/format and raw prices remain separate from intrinsic value;
missing chart/policy preserves intrinsic analysis without final offer approval.

Fresh `trade search` constructs baseline roster upgrades independently of
target-card labels and display caps. Its exact evaluator retains the user's
intrinsic-value, risk, depth, legality, partner and market gates. No execution
setting changes the chosen expert weights or those football thresholds.

1. Resolve league or single-opponent scope before diagnosis and discovery.
   `--opponent` accepts a roster ID or an exact, case-sensitive, unambiguous
   displayed team name. Reject self, unknown and ambiguous choices with valid
   alternatives. Retain the full snapshot, value boards and free-agent universe.
2. Diagnose the scoped teams and produce auditable `BUY_LOW`, `SELL_HIGH`,
   `CONSOLIDATE` and `NEED_FIT` target evidence. Ordinary upgrades do not require
   either asset to appear on a target card.
3. Construct all nine player-only shapes with one to three assets on each
   side. League mode uses full eligible rosters for one-for-one trades and the
   configured player pools for larger shapes. Opponent mode uses both full
   eligible rosters. Report price and roster exclusions explicitly.
4. Index bundles by price and prune pairs outside the existing broad fairness
   band before exact lineup work. Protect both teams' viable dedicated-starter
   coverage before assumed waiver additions. Restore the Trade rule allowing
   one reserve at a position with one eligible starter slot; reject an
   exchange that increases its count beyond that capacity. Respect superflex
   and multi-QB slot eligibility. Required drops may resolve excess depth;
   the final roster must verify the actual drop. Jointly estimate all exchanged
   quarterbacks against the same lineup slots instead of adding individual improvements.
   Order each opponent/shape queue by fair
   estimated mutual gains, then user/partner gains and chart distance.
5. Rotate queues across opponents and shapes. Evaluate unique packages with
   the existing exact evaluator, including bounded add/drop consequences.
   The run-local cache shares a completed decision across duplicate packages
   and repairs, bound to the same snapshot, boards, projections, scoring,
   horizon and policy.
6. For a counteroffer idea, check at most three one-edit repairs that add,
   remove or substitute one asset. Keep one to three players per side; apply
   the same evaluator, deadline and explicit caps. Do not expand repairs
   recursively. Primary evaluations receive a round before repair work.
7. Return up to ten supported ideas with strict verdicts and failed checks:
   `RECOMMENDED` passes exact and search gates; `NEGOTIATION_CANDIDATE` improves
   both lineups and fails only the strict opponent consensus-value floor;
   `COUNTEROFFER_IDEA` is a complete, legal strict `COUNTER` with positive user
   lineup gain above the existing minimum, all user value/risk/depth gates
   passed, and a partner outcome within the existing lineup/depth policy.
   Every incoming asset on both teams must supply conditional lineup or
   above-waiver depth use under the existing asset-use thresholds. Check final
   roster coverage and redundancy after required moves; apply all checks to
   repairs. Missing, illegal, declined, user-loss, implausible partner,
   ECR-proxy and prior-week chart cases
   remain diagnostics and do not fill the ranked list.

Idea ordering is lexicographic: result tier, descending user lineup gain,
descending partner lineup gain, lower downside, smaller chart-price distance,
fewer assets and stable IDs. League presentation chooses an opponent
representative before filling remaining slots. This ordering preserves strict
verdicts; it does not claim ten passing offers or a probability of acceptance.

Two- and three-for-one consolidation apply the existing premium once to the
sole received asset. Show the starter upgrade, every open-slot add and forced
drop, and each outgoing asset's use in the partner's final roster. Three-for-one
therefore audits two adds, two drops and all three partner additions.

The optional, separately versioned `execution_profile` defaults to 120 seconds
for league search, 300 seconds for opponent search, ten ideas and three repairs
per counter. Older league policies load those defaults. `--time-budget-seconds`
overrides the budget; `--max-results` accepts 1-10. `--max-exact` caps attempts
per opponent/shape for one-for-one and two-for-one; `--max-large-exact` caps
each other shape, including three-for-one. Repairs count against their resulting
shape's cap. The old uniform/lane budgets remain for legacy replay, and do not
govern fresh finder searches.

The cooperative deadline covers discovery, construction, evaluation and
repairs. Input/provider preparation is timed separately. Checkpoints can make
elapsed time exceed the budget; an interrupted package is never published as
evaluated. Per-opponent/shape coverage records price pruning, constructed
eligibility, attempted and completed work, errors, unevaluated packages,
unfinished construction, explicit caps and pool limits. `EXHAUSTED` requires
completed construction and completed evaluations or explicit errors for all
eligible packages in that domain. It does not claim full-roster coverage when
configured pools or secondary-move bounds apply.

Fresh results record `trade-finder-roster-v1`, per-opponent/shape roster-pruning
counts and reason totals, bounded rejection samples, and completed package
checks with marginal incoming-use evidence. An exact football verdict remains
unchanged when search-only roster checks exclude the package. A pruned repair
has explicit failures without an invented exact verdict or hash. JSON and CSV
preserve this evidence. Sampling never substitutes for complete count totals.

The [finder guide](TRADE_FINDER.md) contains the configuration schema and CLI
examples. [TA-1316](COMPLETED_TRADE_ASSISTANT_TA_1316.md) records these corrections;
[TA-1315](COMPLETED_TRADE_ASSISTANT_TA_1315.md) records the original timed finder.

## 12. CLI and report design

All commands live under a visible `trade` namespace:

```text
python -m roster_theory trade refresh league_alpha
python -m roster_theory trade diagnose league_alpha
python -m roster_theory trade gaps league_alpha
python -m roster_theory trade targets league_alpha
python -m roster_theory trade evaluate league_alpha --send PLAYER --receive PLAYER
python -m roster_theory trade search league_alpha
python -m roster_theory trade search league_alpha --opponent 3
python -m roster_theory trade search league_alpha --opponent "Team name" --time-budget-seconds 180
python -m roster_theory trade compare league_alpha --packages FILE
```

`PLAYER` accepts a Sleeper ID or an exact unique name and prints the resolved
identity before calculation. Repeated `--send`/`--receive` flags form packages;
`--drop`, `--add`, `--horizon`, `--risk-posture`, `--playoff-weight`,
`--snapshot`, `--json`, and `--save-evidence` provide explicit overrides.

`refresh` retrieves and validates data but makes no recommendation. Analysis
commands refresh current Sleeper ownership even when reusable FantasyPros data
is cached. `--snapshot` is the explicit reproducibility/offline mode and is
labeled non-current.

The compact terminal report begins:

```text
TRADE ASSISTANT — League Alpha — Half-PPR — Weeks 1-17
Data: Sleeper current | WEEKLY-PROXY ranks 4h | weekly projections 2h | injuries 18m
```

`trade targets` stops after discovery and can show `WATCH` cards without a
passing offer. Fresh `trade search` retains target evidence but leads with its
ranked ideas, both lineup gains, strict verdicts, specific failed checks,
required moves and completed repairs. Scope, execution time, termination,
coverage and concise evidence warnings accompany the list. Full JSON preserves
target cards, exact gates, weekly/depth/risk effects, value-board evidence,
reversal conditions and exclusions.

JSON is the canonical full result. JSON and CSV preserve selected ideas,
repairs, scope, execution settings, coverage and timing alongside existing
decision evidence. Terminal output never collapses rank, projected points,
team value and risk into one unlabeled score. Missing `trade_target` setup is
identified as missing search configuration independently of selected expert
weights; the existing machine failure status remains `uncalibrated`.

## 13. Evidence storage

All personal/reproducible artifacts remain ignored:

```text
data/cache/trade/sleeper/{league_key}/...
data/cache/trade/fantasypros/{season}/...
data/exports/trade/{league_key}/{analysis_id}/manifest.json
data/exports/trade/{league_key}/{analysis_id}/normalized_inputs.json
data/exports/trade/{league_key}/{analysis_id}/report.json
data/exports/trade/{league_key}/{analysis_id}/player_values.csv
data/exports/trade/{league_key}/{analysis_id}/weekly_impacts.csv
```

Writes use a temporary sibling file followed by atomic replacement. The
manifest is written last and identifies every completed artifact. Exports keep
only the normalized rows needed for personal reproduction, never the API key
or an unnecessary licensed bulk payload.

New timed `finder_search` manifests verify the recorded targets and completed
package results and replay them without rerunning a wall clock. Legacy target
and optimizer manifests retain their original replay path. Offline replay is
explicitly non-current and non-actionable. Deadline-limited runs preserve their
recorded scope, settings, coverage and termination instead of implying that a
later rerun must complete the same candidates.

## 14. Error and degraded-mode behavior

Errors are typed and converted to concise user-facing stop reasons:

- `SourceUnavailable`: Sleeper current state cannot be fetched; stop.
- `StaleData`: required data exceeds its freshness gate; stop or refresh.
- `IdentityIncomplete`: any affected player is unmatched/ambiguous; stop.
- `CoverageIncomplete`: a required rank/projection curve has a gap; automated
  search stops. Roster-level exclusions are individually reported in search
  coverage rather than silently discarded.
- `UnsupportedScoring`: Sleeper scoring contains an unimplemented stat; stop.
- `RosterIllegal`: the package cannot produce legal rosters; decline without
  scoring it.
- `ScheduleIncomplete`: report only verified weeks and do not call the result
  full ROS.
- `ProviderCapabilityMissing`: use only a requirements-approved degraded mode.

`WEEKLY-PROXY` retains separate selected and market boards but labels their
ranking horizon as current-week evidence rather than ROS ownership opinion.
`ECR-ONLY` retains market ranks, raw/weekly projections, lineup analysis, and
risk scenarios, but it disables selected-versus-market opportunity claims.
Rank-only mode may show a value sensitivity but may not claim projected weekly
points. Current ownership is never allowed to degrade to a stale recommendation.

`ECR-PROXY` is the normal trade-market degraded mode when no supported current
chart exists. It permits target and package analysis using the two existing
rank boards, but disables chart-price, chart-change, and consolidation-premium
claims. Fresh ranked finder ideas exclude ECR-proxy and prior-week chart cases;
their analysis remains diagnostic. Missing compatible actual-versus-pregame
evidence suppresses the performance label only; it does not suppress an
otherwise supported intrinsic target. Partial performance samples remain
visible and cannot clear a gate.

## 15. Verification strategy

Unit tests use recorded, minimized fixtures and never call live providers.
Required test groups are:

- provider response normalization and provenance;
- player identity exact match, external-ID match, ambiguity, and failure;
- Sleeper scoring aliases and unsupported-stat detection;
- flexible-lineup optimality and stable tie behavior;
- current free-agent replacement and multi-player add/drop consequences;
- in-season expert weighting, active-horizon coverage, shrinkage audit, and
  concentration cap;
- independent selected/market rank-slot transfers, including the RB10
  John Doe/Joe Smith fixture;
- monotone overall-rank curves and positional-order preservation;
- valuation-gap sign and tier direction;
- supported trade-market normalization, variant selection, freshness,
  no-direct-VORP-subtraction, and `ECR-PROXY` fallback;
- leakage-safe actual-versus-pregame joins, availability exclusions, small-
  sample shrinkage, and missing-performance behavior;
- weekly team marginal value and package symmetry;
- correlation shrinkage and offense-wide scenarios;
- candidate pruning without loss of controlled optimal packages;
- baseline generation without target labels, all nine shapes, opponent scope,
  queue rotation, explicit caps and cooperative deadline interruption;
- idea tiers with unchanged strict gates, sole-gate negotiation qualification,
  bounded one-edit repairs and exclusion of unsupported pricing from ideas;
- two- and three-for-one premium, adds, drops and incoming-use accounting;
- exact solver/cache equivalence, stable ties and complete unused-player lists;
- decision labels and reversal explanations;
- freshness, incomplete coverage, and `ECR-ONLY` behavior; and
- deterministic evidence reproduction from an identical manifest.

Golden integration fixtures cover:

1. the current League Alpha roster with three Bengals starters;
2. a fair diversification trade that improves or preserves expected value;
3. a discounted diversification offer where keeping the stack wins;
4. a selected-expert buy-low against market ECR;
5. a market-favored sell-high that also solves the partner's need; and
6. a 2-for-1 whose required drop reverses the apparent result.

Phase 13 adds golden cases for an underperforming player whose selected ROS
value remains strong, an overperforming expendable user asset, a valid
two-for-one in which both partner additions start, a rejected nominally fair
two-for-one whose second asset is unusable, and diagnostic `ECR-PROXY` analysis
with disabled chart-specific claims. TA-1315 additionally verifies baseline
upgrades absent from target cards, three-player shapes, repair accounting,
deadline coverage and hash-verified recorded replay. Legacy optimizer fixtures
continue to cover the former lane/shape budget behavior.

The entire existing Draft Assistant suite remains a regression gate after each
shared extraction. Live authenticated probes are manual integration checks
that record only schemas, counts, parameters, and coverage; they are not unit
tests and must respect the request budget.

## 16. Design gates and deferred choices

This design deliberately leaves empirical values out of code until evidence is
available. On September 21 the user approved explicit, unvalidated starting
assumptions for read-only Trade Finder review; they are versioned provisional
policies, not empirical values or a recommendation-ready claim. TA-1310 retains
the rolling-origin promotion gate. Before implementation can be called
recommendation-ready, separate
studies must settle:

- available historical weekly in-season accuracy years and the selected-expert
  formula;
- point-in-time ROS rank history or a prospective snapshot corpus sufficient
  to validate dual-mode reconciliation and any blend without look-ahead;
- exact FantasyPros 2026 ROS/weekly schemas and call budget;
- the source and completeness of future NFL schedule, bye, and playoff-week
  data;
- common waiver-baseline depth by position;
- rank-reconciliation and ECR-shrinkage weights;
- risk priors, correlation shrinkage, and scenario multipliers; and
- numerical label and partner-near-neutral boundaries.

These are calibration inputs, not reasons to couple the Trade Assistant to the
draft model. `docs/TRADE_ASSISTANT_TASKS.md` maps them into independently
testable slices, beginning with provider/schema and package-evaluation
foundations and enabling automated search only after the exact evaluator
passes its golden fixtures.

## 17. Sources informing the design

- [Sleeper API documentation](https://docs.sleeper.com/) — the official
  read-only league, roster, matchup, transaction, player, NFL-state, and
  trending contracts and player-directory caching guidance.
- [FantasyPros API overview](https://www.fantasypros.com/api-data/) — the
  official rankings, projections, expert, injury, news, and player-points
  capabilities and personal HOF access boundary.
- [FantasyPros ROS accuracy methodology](https://www.fantasypros.com/about/faq/football-rest-of-season-accuracy-methodology/)
  — separate ROS evaluation, rank-slot point methodology, player-pool depths,
  and earlier-horizon weighting.
