# TA-1320 — League market scoring and embedded premium

Authorized November 20, 2026. The requested TE analysis must use supported
league-specific chart settings and must not charge an embedded consolidation
premium again.

Stats Guy retrieval now derives `tep=std/tep/bigtep` from the actual TE reception
bonus and fixed TE slots, and `passTd=4pt/6pt` from actual passing-TD scoring.
Normalization requires matching provider echoes. Format-specific redraft dates,
completeness and current ownership checks remain enforced. The provider has no
documented reception-format filter: the board continues to disclose a reception
market blend and does not claim exact half-PPR pricing.

Archives are separated by provider and scoring profile. Prior-board changes and
fallbacks require compatible profiles; legacy format-only blend caches cannot
silently reappear. Explicit authorized imports retain precedence and separate
provenance.

Stats Guy's published value curve embeds consolidation premium. A shared source
rule removes the additional adjustment before candidate construction and in
entered-offer fairness. Final fairness also guards the live provider mode, and
the report exposes the effective additional ratio. Other authorized providers
retain their independently configured policy; no football thresholds or expert
rankings were altered.

Six regressions cover supported tiers, request parameters, echoed settings,
cache separation, legacy/cross-provider fallback exclusion, and premium handling
in construction and final fairness. Existing premium fixtures explicitly use
an external provider so they still test that separate behavior. Full discovery
passes all 1,159 tests. Ruff, compilation, repository/distribution privacy and
clean installation pass. The tested update is installed and an installed-command
entered-offer check verifies the corrected profile and zero added premium.

Seven bounded fresh entered-offer assessments completed. Their private chart
prices, roster evidence, manifests and failure reasons remain in ignored exports.
The user-authorized second chart was manually verified and compared as printed
using the same fairness arithmetic with no extra premium. Its original article
publication time is unavailable, so that observed-price overlay was not promoted
to a freshness-approved live provider import. Charts are never averaged or
rescaled into one another.

A separate controlled lineup comparison holds the independently available QB
pickup plan constant before and after each trade, avoiding crediting the trade
for a waiver move available without it. Projected lineup points and market
acceptability remain separate; no championship or acceptance probabilities are
claimed. Incomplete opponent evidence remains disclosed. No Sleeper actions
were performed.
