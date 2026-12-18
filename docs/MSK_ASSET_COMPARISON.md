# MSK Asset Comparison — phase 1 (draft, private only)

Scope: Physical Gold (INR benchmark; no ornaments), Gold ETF (NAV), Gold FoF (Direct Growth NAV). Distinct from Fund Comparison. Reuse central source verification, research reasoning, and ReportLab/PDF infrastructure in subsequent focused PRs; equity-specific PDF gate cannot approve this report unchanged.

## Phase 1
Pure Python common-date monthly analytics: 121 observations for 120 monthly SIP purchases, 1/3/5/10 year CAGR, lump-sum, SIP XIRR, monthly sampled drawdown, explicit transaction cost scenarios. Source URLs are required evidence pointers, NOT proof of reconciliation. Synthetic test fixtures never count as live data. No imputation or partial months. No network calls, new dependencies, DB writes, bot UI or production deployment.

## Phase 2
Acquire real monthly INR physical benchmark and AMC/AMFI NAV, document identities, independently reconcile values and dates. Verify same completed common session, fund inception, splits/unit changes, regular/direct and distribution treatment. Record immutable evidence hash, retrieval times, price basis, official scheme subscription status and independent checks. Reject missing history rather than extrapolate. A same-host-independent source may need a reviewed policy exception; do not fabricate a second source. ETF exchange execution differs from NAV; physical fractional benchmark is not actual bar purchases. Capture verified costs, storage and tax rules dated by purchase/redemption; no double-counted TER. Live evidence required before acceptance.

## Phase 3
Expert Advisory independently reviews risk, real performance, costs, liquidity, access and taxes; Strategy Builder compares the objective (FoF convenience for monthly long-term SIP if eligible, ETF for suitable demat users, physical direct ownership). No preference can override contrary evidence or eligibility. FoF subscriptions must be checked for chosen scheme and channel, including fresh SIP. Compare identical contribution dates and budgets; label upfront capital and monthly contributions as separate alternatives, never count them twice. Distinguish gross benchmark, NAV performance, modeled execution and after-tax scenarios. Strategy score must be supported, not hardcoded.

## Phase 4
MSK PDF reuse: two departments, common-date historical tables, historical wealth chart, risks, costs, tax, strategy, sources, date, disclaimer and exit plan. New category-specific structural gate plus independent data gate, separate from equity gate. Keep private until exact-head CI, real-data proof, visual QA and approved deployment. Target 9.5/10 quality and 30–60 seconds warmed-cache generation (not yet measured); no paid services. Reuse cached verified series with invalidation and bounded refresh; do not publish stale/incomplete data to meet latency target.

Test locally: python -m unittest discover -s tests -p test_msk_asset_comparison.py -v
