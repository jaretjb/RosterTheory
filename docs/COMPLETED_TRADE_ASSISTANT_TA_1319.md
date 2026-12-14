# TA-1319 — Live charts for entered Trade offers

Authorized November 20, 2026. Entered offers must obtain supported chart prices
without requiring a prior search in the same league.

The shared entered-offer assessment called the chart resolver without supplying
its live source. A current league archive could hide the defect; without one,
the resolver reported that no source was configured. This was source wiring,
not a missing league setting. Entered evaluation and comparison now provide
the same Stats Guy Fantasy client used by target search. An explicit authorized
local import retains precedence, and comparisons reuse their resolved chart.

The existing resolver continues to enforce publication date, league format,
source provenance and league-specific archives. No chart was copied from another
league. Provider reception/TEP blend warnings remain visible. Chart prices,
selected-expert rankings and league-scored lineup impact remain separate.
No thresholds, historical calibration, partner gates or recommendation policy
changed. A standing incoming offer may require user interpretation of market
acceptability gates; that does not alter the saved machine verdict.

Two regressions verify that a first entered assessment explicitly supplies the
live source, subsequent comparisons reuse it, the requested league is passed
to validation, and an explicit import does not create a default live client.
All 1,153 tests pass under full unittest discovery. Ruff, compilation, repository and
distribution privacy, isolated installation and installed-command verification
cover the change. The requested offer was rerun with an explicit required drop;
its private roster, prices and results remain in ignored exports.

No Sleeper actions were performed.
