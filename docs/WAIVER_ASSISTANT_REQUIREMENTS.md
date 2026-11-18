# RosterTheory Waiver Assistant requirements

Status: Approved initial baseline on September 9, 2026 (America/Los_Angeles)
Initial league: `league_alpha`
Scope: Read-only waiver decision support; this document does not authorize a
Sleeper roster transaction

Approved cross-feature redesign: [supported scope and requirements](MODULAR_REQUIREMENTS.md),
section 6. The initial slice in sections 7-8 is historical scope; it does not
remove subsequently delivered specialist and conditional-plan behavior recorded
in [current Waiver status](../.codex/context/status/WAIVER.md). The approved plan
preserves existing safety gates and does not activate new implementation.

## 1. Purpose

The Waiver Assistant helps the user decide whether adding an available player
and, when necessary, dropping one current player improves the exact roster
under the league's current rules. Player names are runtime inputs or search
results, never policy anchors or development requirements.

The assistant evaluates a waiver move as one roster transformation, not as a
two-manager trade. It must distinguish immediate starting value, longer-term
ownership value, usable depth, and the opportunity cost of the drop.

## 2. Product boundary and safety

- Commands, reports, configuration, evidence, and tests use a `waiver`
  namespace.
- The assistant never submits a claim, adds or drops a player, changes a
  lineup, or sends a message through Sleeper.
- Draft ADP, VONA, pick survival, room pace, and draft-slot policy do not
  determine waiver value.
- Trade partner benefit, fairness, acceptance, and bilateral package policy do
  not apply to waivers.
- Provider, identity, league scoring, weekly lineup, replacement, in-season
  valuation, risk, cache, and provenance capabilities may be shared when their
  semantics are feature-neutral.
- League Alpha evidence and policy may not be transferred to League Beta without a
  separate league-specific validation.

## 3. Initial workflows

### 3.1 Evaluate a named acquisition

The user can name an available player and optionally name a drop. The assistant
must refresh Sleeper, resolve the player exactly, confirm current ownership and
acquisition state, determine whether an open roster slot exists, and evaluate
the requested or best legal drop.

When no drop is supplied and the roster is full, the assistant must evaluate
every legal droppable skill player or a documented complete equivalent. It must
show the selected drop, the next-best alternatives, and any player excluded by
roster-lock, reserve, or unsupported-legality uncertainty.

### 3.2 Search waivers

After entered acquisition evaluation is validated, the assistant may search
the complete eligible unrostered pool. Candidate pruning may reduce expensive
exact evaluation only when the bound is deterministic, visible, and tested not
to hide controlled best moves.

### 3.3 Compare alternatives

The user can compare multiple add/drop pairs from the same immutable input
snapshot. The comparison must not refresh inputs between candidates.

### 3.4 Exact weekly roster plan (WA-032)

The normal search reports ordered weekly moves, starting with legal IR
placements that create no-drop openings. Compare complete bounded combinations
and show actual owned-player coverage and points independently of assumed
replacement floors. Keep no action, close alternatives, successful prerequisites
and failed-claim repair branches. Recompute changed-roster evidence and joint
depth/risk before recommending a sequence. Preserve source/scenario distinctions;
IR eligibility does not establish a recovery date, and reactivation cost remains
explicit. `--objective ros` retains the season-oriented single-pair view.

## 4. Data requirements

Sleeper is authoritative for league rules, roster membership, reserve state,
waiver priority and budget fields, transaction state, and current player
ownership. Current non-ownership plus supported-position eligibility is
sufficient for candidate evaluation; exact free-agent versus waivers
classification is informational. The snapshot must preserve:

- league waiver-related settings and roster limits;
- each roster's waiver position, budget used, players, starters, and reserves;
- transaction type, status, creation and update times, adds, drops, waiver bid,
  and failure metadata when supplied;
- the capture time and a freshness gate suitable for an actionable waiver
  decision; and
- unmatched, ambiguous, locked, pending, partial, or unavailable state.

Competing pending claims do not block candidate evaluation. If their visibility
is unavailable, the assistant must not predict claim success.

FantasyPros may supply horizon-matched rankings, weekly and remaining-horizon
projections, injuries, and news under the existing budget and freshness rules.
Waiver Wire rankings, if the provider capability passes, remain a separately
labeled acquisition signal. They may not be silently blended into long-term
ownership value.

Weekly and ROS Waiver rank signals select contributors independently by
horizon and position from five completed seasons of weekly accuracy. Weight
the historical years newest to oldest 30/26/21/15/8, adjust for missing-year
coverage, and limit source concentration. Preserve the calculated expert
weights when combining individual ballots. Declare weekly accuracy as a proxy
for ROS. Retain market consensus separately; missing selected-player ballots
must not silently receive ECR ranks. Reconcile advertised contributors with
usable individual ballots and preserve history, freshness, identity,
publication, missing-player and exclusion evidence. Partial historical
populations remain disclosed; a clipped public leaderboard must not define
the full competition field size.

Select up to ten contributors per horizon and position. Qualify historical
accuracy separately from the seat limit. Require at least two observed
seasons and a recency-weighted average overall finish of 20th or better,
using the observed years within the five-season window. Apply the same
cutoff to per-player reserves. Use fewer contributors when necessary and
report target, available and selected counts. Weekly ranks require two usable
player ballots. A sole qualified ROS publisher may supply individual ranks in
an explicitly degraded panel, with agreement and cross-expert dispersion
unavailable. Zero verified ROS ballots leave the selected rank unavailable.
Retain independent weekly, market ROS, projection and performance inputs for
owned players and candidates even when their selected value board is absent.
Mark unavailable ownership values explicitly and preserve drop-safety gates.

Available-evidence completeness is scoped to the actual comparison. Select the
next qualified published contributors when preferred experts are unavailable;
for missing player ballots, use the next qualified available contributors for
that player, preserving historical weights and source concentration. Record the
actual contributors. A position/horizon shortage or an injured/unranked player's
omission must not discard unrelated panels or players. Do not invent a rank,
recovery date, or observed zero. QB streamer baselines use usable weekly
forecasts independently of ownership ranks and other weeks' omissions. Keep
all exclusions auditable; an entirely unknown weekly pool remains a specific
limitation rather than a complete forecast.

## 5. Evaluation requirements

Current-week skill streamer mentions use a dedicated comparison independent of
ROS ranking and future forecast coverage. Require a current-week selected-expert
rank, a usable league-scored forecast, fresh news and current non-ownership.
Compare the add and each proved legal skill drop against the actual owned
current-week lineup, including flex and superflex eligibility. Mention a player
only when the player starts and improves that lineup without sacrificing fixed
starter coverage. Preserve current-week forecast limitations, the drop's weekly
points and available ROS rank, retention/contingency protection and future
coverage uncertainty. Keep these singleton mentions available in weekly-plan
reports and separate from approved season acquisitions and combined claims.

For every add/drop alternative, calculate and preserve:

- selected-expert long-term ownership-value delta;
- market-consensus ownership-value delta;
- raw league-scored projection delta;
- remaining-week optimal-lineup delta and the weeks the added player starts;
- current-week lineup effect;
- usable depth and replacement exposure;
- bye and playoff coverage;
- player availability, injury, role, and material-news warnings; and
- offense concentration and the existing supported risk scenarios.

Weekly planning uses a separately versioned, league-scoped execution/materiality
policy. Default controlled settings compare at most two skill acquisitions,
six legal drops per branch, sixteen candidate targets, twelve retained prefixes,
and six hundred roster comparisons. Forecast differences within one current-week
point are close calls; a three-point remaining-horizon difference is material.
Each additional move requires coverage repair, material weekly improvement or
material remaining-lineup benefit. Within close weekly outcomes prefer expert
ROS ownership, usable depth, and fewer unnecessary moves. These settings are
controlled defaults, not outcome-calibrated football accuracy. Optional private
policies belong to exactly one league; bounds and omissions remain in evidence.

Every additional one-QB holding receives meaningful-start and incremental
insurance assessment against already-owned QBs. A marginal current start is
not exempt. A third QB's insurance compares with the existing backup. Outgoing
QB coverage over the next three decision weeks cannot assume a future streamer
will be acquired. Current fixed-position coverage cannot be exchanged for an
unrelated higher-scoring flex player. Injury retention distinguishes the exact
replacement cutoff from players above it and preserves conservative protection
when drop consequences are uncertain.

Weekly coverage plans may accept documented ranking or small season tradeoffs;
identity, roster/drop legality, news freshness, projection/value coverage,
protected contingent upside and recomputed risk/depth remain mandatory. A
missing selected ballot is never silently supplied by ECR. Explain WATCH
alternatives, actual future vacancies, source disagreements and the chosen
expert weights/publication dates. Availability scenario files must bind league,
season, week, known player, source/authority, observed time and expiry; they only
alter the current-week counterfactual and retain a platform-status fallback.

When the shared long-term value board is explicitly identified as a common
non-ROS horizon, it must not silently overrule complete fresher evidence. A
same-position add may satisfy the stale ownership gates only when it strictly
beats the legal drop in current-week rank and ROS consensus and has a
non-negative league-scored remaining projection delta. Every other evidence,
activity, legality, lineup, depth, concentration, and downside gate still
applies. Current ROS ownership values are never bypassed by this exception.

The strongest reason the recommendation could be wrong must be visible. A
bench stash must not be called worthless merely because it has no immediate
starter delta, and a highly ranked acquisition must not hide the value of the
player that must be dropped.

Available-stat forecasts admitted by the provider's core-stat checks may support
affirmative Waiver decisions. Omitted ancillary categories, such as two-point
conversions, remain disclosed estimates and do not automatically force WATCH.
Missing main position statistics, invalid values, unsupported rules, and absent
forecasts remain subject to the existing completeness checks. All ordinary
value, roster, and freshness gates still apply; missing fields are not recorded
as observed zeros. This is Waiver decision policy, not a provider-support claim.

Same-position defense swaps prioritize complete, league-scored current-week
projections. Current-week expert ranks are the fallback when those projections
are unavailable. Season totals are a secondary, sample-adjusted signal under
each league's private weights. Future-week forecasts remain visible but do not
veto an otherwise approved current-week defense upgrade. Known inferior
current-week projections cannot be overridden by fallback ranks or old totals.
The target-admission cap remains separate from the incumbent rank comparison:
defense ranks through the full 32-team population retain their differences.
Kicker, skill-player, and cross-position roster policy remain separate.

Required QB, kicker and defense coverage has a separate decision path. A confirmed
vacancy is compared with the actual owned lineup; an assumed waiver acquisition
is not an owned starter. Preserve ROS and replacement-floor disagreements as
separate tradeoffs. A QB coverage exception requires a non-starting, below
starting-quality drop and no additional near-term coverage gap, plus ordinary
evidence, depth, downside and contingent-upside safeguards. Only that move's ROS
cost is exempted; unrelated optional acquisitions retain their normal limits.
An unavailable kicker's missing weekly rank must not prevent a bye replacement
using a usable target rank, fresh league-scored production and explicit forecast
limitations. Never invent an incumbent rank or complete point forecast. Rank
these specialist replacements using the league's existing position-specific
production weight. Defenses use the 32-team rank population and the existing
top-16 target-admission limit. A defense's ROS rank alone cannot veto a required
bye replacement. Retain current-week and future tradeoffs separately. An open
roster spot can cover the bye without a drop and takes precedence over optional
skill depth.
Report K/DST owned-starter coverage separately from offensive coverage. Any
unresolved required specialist slot must lead the result with replacement
targets for review or an explicit evidence gap; it cannot report keep roster.
Failed-claim branches exclude the failed target from both acquisitions and
replacement baselines while retaining successful prerequisites; this includes
specialists. Optional depth and healthy starter upgrades retain ordinary policy.

## 6. Decision language

The initial decision labels are:

- `ADD NOW`: a currently free agent passes the approved value and safety gates;
- `CLAIM`: a player currently on waivers passes those gates;
- `ACQUIRE`: an eligible unrostered player passes those gates when the exact
  transaction mechanism is unknown or pending;
- `WATCH`: the move is plausible but a required evidence, legality, or value
  gate is too uncertain for an affirmative recommendation; and
- `PASS`: the best legal roster transformation does not pass the documented
  value gates.

Exact thresholds belong in a versioned Waiver policy and require controlled
fixtures plus a hand audit before promotion. Until then, implementation may
report deltas without applying a final label.

FAAB bid amounts, waiver-priority opportunity cost, and claim-success
probabilities require separate calibration. The first release may report the
known budget/priority context but must not invent those outputs.

## 7. Initial scope and deferred scope

The first vertical slice supports one QB/RB/WR/TE addition plus zero or one
drop in League Alpha. Kicker and defense waiver streaming require their own weekly
matchup policy and are explicitly deferred. Multi-claim contingency queues,
automatic FAAB bids, dynasty, keepers, auction values, and transaction writes
are also deferred.

## 8. Acceptance criteria

1. The snapshot reconstructs all 10 League Alpha rosters and the user's roster with
   complete supported-player identity coverage.
2. It preserves and reports the league and user waiver state without a Sleeper
   write.
3. A named unrostered player resolves exactly; an owned, ambiguous, stale, or
   newly unavailable player stops visibly.
4. An open slot produces a no-drop evaluation; a full roster produces exactly
   one legal drop for the initial one-player acquisition.
5. Every reported candidate uses the same snapshot and value inputs.
6. Before/after weekly lineup, depth, long-term value, risk, and drop cost stay
   separate and reproduce from saved evidence.
7. Controlled fixtures cover an immediate starter upgrade, a bench-only
   insurance gain, and a case where the required drop makes the move negative.
8. Missing projections, ranks, injury/news freshness, waiver state, reserve
   legality, or supported-player coverage cannot produce an unqualified
   affirmative label.
9. Draft and Trade recommendations and evidence contracts remain unchanged.
10. The repository-root unit suite passes and no Sleeper write surface exists.
