# Phase 1 — Research Engine (Gold pilot)
Two phases only. Phase 1 covers research; Phase 2 covers PDF and production integration.

Official source registry:
- AMFI historical NAV: https://www.amfiindia.com/net-asset-value/nav-download (max 90 days per export).
- AMC identity and NAV: https://www.hdfcfund.com/nav-and-idcw (ETF 113049, Direct Growth FoF 119132).
- Gold INR benchmark: https://www.gold.org/goldhub/data/gold-prices (confirm daily reference, units and usage rights; monthly averages cannot substitute for daily close).
- HDFC ETF 100:1 unit reset, record date 2021-02-19: see SPLIT_NOTICE in msk_asset_research.py. Never adjust a source twice.
- Tax reference: AMFI TaxRegimeForMutualFunds, FY26-27 broad resident scenario. Review legal rules/cess/surcharge and per-lot dates before an after-tax report.
- FoF subscription availability: current AMC SID/addendum, including fresh SIP registration; cannot infer from NAV publication.

Source collection is still manual: collect original AMFI 90-day batches and separate AMC history, and two comparable daily gold benchmark exports; convert to canonical CSV retaining original artifacts and identity/units. The secondary source must not just mirror the same raw feed. The module hashes provided text and matches 121 near-month-end dates across six datasets. 0.05% tolerance is a pilot ceiling, not proof of independently sourced prices; review any differences and preserve originals. It does not download or authenticate files. No monthly interpolation, no silent split repair. No real data acceptance yet. Offline tests use only synthetic fixtures.

Phase 1 acceptance remains blocked until 363 matched actual observations (121 each), independent original-source review, current scheme eligibility, verified costs and tax treatment and exact-head CI pass. Phase 2 will reuse central data cache, PDF layout, release gate and private delivery, and measure 30–60 second target. No production change, paid provider or automatic publishing.
