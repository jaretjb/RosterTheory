# RosterTheory Waiver Assistant design

Status: Initial design for the approved League Alpha vertical slice
Updated: September 9, 2026 (America/Los_Angeles)

Approved extraction plan: [modular architecture](MODULAR_ARCHITECTURE.md),
sections 2-4, and [migration plan](MODULAR_MIGRATION_PLAN.md). These refine the
temporary Trade-import seam below; implementation requires a separate active
milestone. Waiver decision policy and safety gates remain in force.

## Architecture

The Waiver Assistant is a separate product adapter over feature-neutral
in-season inputs and roster-delta calculations:

1. `providers` normalizes read-only Sleeper and FantasyPros responses.
2. `core` owns identities, league scoring, legal lineup optimization,
   replacement calculation, cache, and provenance.
3. A feature-neutral in-season layer will own weekly projection matrices,
   before/after single-roster impact, depth, and reusable risk calculations
   extracted from Trade with regression coverage.
4. `waiver` owns acquisition state, add/drop legality, candidate generation,
   decision gates, evidence, and presentation.
5. `trade` retains two-roster package, partner, fairness, and package-search
   policy. `draft` retains acquisition-timing and draft-room policy.

Waiver code must not import Draft policy. Direct imports from `trade` are
temporary only inside an explicitly bounded extraction milestone and may not
remain in the promoted Waiver interface.

## Data flow

WA-038 retains owned players, weekly-ranked candidates and market-ROS players
in value inputs independently of selected-board coverage. Scored performance
and rank provenance remain available for each row; absent ownership values
remain marked incomplete. A single historically qualified ROS publisher can
provide verified ranks with degraded-panel disclosures. The shared adapter's
ballot minimum is supplied by the product, retaining the existing default for
other callers. Required defense coverage uses the existing league policy and
allows a same-position bye replacement even for an elite ROS incumbent.

WA-037 extends required specialist coverage to defense. The weekly plan reserves
proved no-drop coverage openings before optional skill additions, records K/DST
availability before and after the selected claims, and retains unresolved needs
and ranked review targets in both the main result and failed-claim branches.
Exact policy requires fresh sampled
production for a rank-based coverage repair. Missing drop evidence leaves a
visible required action instead of a keep-roster conclusion.

WA-036 applies the historical quality cutoff before fetching missing
individual ballots. Waiver selects up to ten qualified contributors for
each horizon and position, then applies the same qualification and source
limits when filling missing player ballots. Reports retain the target,
available and selected counts plus each expert's historical cutoff result.

WA-035 adds `waiver.streamers` for current-week skill comparisons. The input
bundle retains selected-expert weekly ranks independently of ownership values
and keeps weekly forecasts for those ranked players. Search uses a current-week
projection matrix and the existing exact lineup optimizer. Streamer results and
exclusions are hashed and replayable. Future or ROS omissions stay visible
through retention warnings and cannot turn a weekly mention into an approved
season claim. The primary weekly plan retains its full evidence requirements.

`Sleeper GET -> normalized league/rosters/transactions -> immutable waiver
snapshot -> horizon-matched value inputs -> add/drop candidates -> exact
single-roster evaluation -> Waiver gates -> compact report + evidence`

Provider caches may be shared when request parameters and normalized semantics
are identical. Waiver exports live under `data/exports/waiver/`; configuration
lives under `config/waiver/`.

WA-032 adds a Waiver-owned planning layer after exact single-pair evidence.
`waiver.weekly` builds immutable IR preparations and bounded skill combinations,
scores actual owned-player lineups, records future vacancies/reactivation cost,
and revalidates winning sequences through the exact evaluator. Joint depth/risk
is recalculated instead of summed from singleton effects. Independent specialist
swaps use their existing policy on the changed roster. Conditional failed-claim
branches exclude the unavailable target and retain successful prerequisites.
`weekly_plan` is the primary weekly recommendation; `exact_evaluations` and the
legacy `claim_plan` retain season comparison evidence. Search schema 13 includes
planning settings, bounds, source assumptions, alternatives and deterministic
hashes. Replay records the selected objective and full planning/scenario inputs.
No shared Draft/Trade policy or new hosting/storage framework is introduced.

WA-033 adds `waiver.coverage` for confirmed QB/kicker starter vacancies.
Exact evaluations retain actual owned coverage separately from replacement
floors. A distinct coverage decision path preserves drop, freshness, downside
and contingent-upside gates; ordinary optional moves retain existing value
limits. Missing weekly incumbent kicker ranks during a bye do not require an
invented rank. Specialist comparisons can use fresh observed scoring and target
rank evidence. Failed-claim recursion includes specialists and records the
excluded player while revalidating against the changed acquisition pool.

## Initial interfaces

- `waiver refresh <league>`: data-only snapshot and completeness report.
- `waiver evaluate <league> --add PLAYER [--drop PLAYER]`: one entered
  acquisition, with automatic drop search when required.
- `waiver search <league>`: later milestone after entered evaluation passes.

All commands are read-only. No provider adapter exposes a transaction-write
method.

## Fail-closed boundaries

- Sleeper ownership must be current inside the configured waiver freshness
  window at both candidate resolution and final report construction.
- Acquisition status is `FREE_AGENT`, `WAIVERS`, `UNROSTERED`, `LOCKED`,
  `PENDING`, or `UNKNOWN`. Current non-ownership plus supported-position
  eligibility is sufficient for evaluation; exact transaction mechanism and
  pending-claim visibility are informational.
- Unknown roster capacity or reserve legality blocks automatic drop selection.
- Missing relevant ranks, projections, identity, or material-news freshness
  blocks final decision labels unless a later approved degraded mode specifies
  otherwise.
- Candidate and value-input hashes are included in deterministic evidence.
- Ownership inputs preserve their actual long-term horizon. Search protects a
  candidate from ownership-floor pruning when a same-position legal drop is
  strictly dominated by fresh weekly rank, ROS consensus, and remaining
  league-scored projection while both ownership values still use the same
  non-ROS horizon. The exact evaluator rechecks the proof and all ordinary
  safety gates before producing an affirmative label.

## Current extraction seams

The existing Trade implementation already contains the target algorithms but
mixes them with Trade orchestration. The reusable seams are the weekly
projection matrix, lineup scoring, bounded secondary add/drop choice, depth
above waivers, team impact, and risk profile. They will be extracted in small
steps while existing Trade tests pin behavior.
