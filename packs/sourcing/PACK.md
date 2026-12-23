# sourcing

Offline BOM and procurement checks: completeness, rolled-up unit/run cost, lead times and
lifecycle, MOQ idle capital, vendor process rules, single-manufacturer risk, and currency
conversion. Seven tier-0 gates, pure Python stdlib (**zero tools or packages required**,
**no network calls**). Run before requesting a quote, and again against the quote that
comes back.

## Gates

| Gate | Tier | Basis | Settles (limit source) |
|---|---|---|---|
| `bom.complete` | 0 | model-only | Every line has vendor, part number, readable qty, and usable price (`0` bad lines) |
| `bom.cost` | 0 | model-only | Rolled-up cost incl. MOQ, order minimums, amortised charges (`budget_per_unit` / `budget_total`) |
| `bom.availability` | 0 | model-only | Longest effective lead time (weeks) and dead/unknown ship dates (`lead_time_budget_weeks`) |
| `bom.moq` | 0 | model-only | Idle capital across BOM (`moq_idle_limit_fraction` default `0.10`, or `moq_excess_total_limit`) + per-line excess |
| `bom.process_rules` | 0 | sourced | Design and line attributes inside project-supplied vendor capability rules (`0` violations) |
| `bom.single_source` | 0 | model-only | Unrecorded single-*manufacturer* lines (`single_source_limit`, default `0`) |
| `bom.currency` | 0 | model-only | Every price convertible to base `currency` via `fx_rates` (`0` unconvertible lines) |

**Prerequisites (`needs`):** `bom.complete` guards `bom.cost` and `bom.moq`.
`bom.availability`, `bom.process_rules`, `bom.single_source`, and `bom.currency` run
independently so an unpriced line never hides an EOL part or currency error.

**Site view:** `bom` table (row id = line `ref`, document order, never fills blanks with
0; `bom.availability` and `bom.single_source` emit row locators, capped at 12).

## What this pack CANNOT settle

- **Whether a price is real or current.** Checks arithmetic on your document; stale or
  wrong-quantity quotes pass.
- **Live distributor stock.** Reads the snapshot you own; re-record before spending.
- **Unstated vendor rules.** `bom.process_rules` checks only rules *the project supplies*.
- **Technical part fit.** Electrical, mechanical, thermal, footprint, or firmware fit
  belong to other packs.
- **Cash flow, FX risk over time, tariffs, export control, or RoHS/REACH compliance.**
- **Assembly labour or yield** unless entered as BOM lines or one-time `charges`.
- **True manufacturer when omitted.** Counts distinct `manufacturer` where given; lines
  without `manufacturer` fall back to counting suppliers (disclosed in verdict).
- **Whether an MOQ overbuy was avoidable** (e.g. broken reels from another vendor).
- **Post-arrival schedule.** `bom.availability` is when the last *part* lands — assembly,
  test, rework, and transit are extra weeks.
- **A reversed exchange rate.** `fx_rates` is trusted; an inverted rate silently
  understates foreign lines.
- **A formal vendor quote.**

## BOM document, units, projection keys, and claim tags

Point your projection at a BOM via `bom_path` (relative to project root) or an inline
`bom` dict in `ctx.params` (or `ctx.extra`). Only `lines` is required; missing keys
**skip and name the key** (`unit_price: null` means unknown, never `0`). CSV is accepted
for `lines` only (`sources` semicolon-separated; no `design` or `process_rules`).

```json
{
  "schema": "nopekit.bom/1", "currency": "USD", "build_quantity": 250,
  "budget_per_unit": 52.0, "lead_time_budget_weeks": 16,
  "moq_ratio_limit": 3.0, "moq_excess_limit": 50.0,
  "moq_idle_limit_fraction": 0.10, "single_source_limit": 0,
  "design": { "surface_finish": "ENIG", "contact_type": "pressed" },
  "process_rules": [{ "id": "...", "scope": "design|line", "when": {},
                      "require": { "attr": { "in": [] } }, "note": "vendor rule" }],
  "order_minimums": { "Meridian Labelworks": 75.0 },
  "charges": [{ "id": "test-fixture", "amount": 1200.0, "description": "one time" }],
  "fx_rates": { "EUR": 1.09 },
  "lines": [{
    "ref": "U2", "description": "sensing element", "qty_per_unit": 1, "spares_fraction": 0.02,
    "vendor": "Ardent Supply", "vendor_pn": "AS-SEN-2200",
    "manufacturer": "Calder Sensing", "mpn": "CS-2200-B", "manufacturers": ["Calder Sensing"],
    "unit_price": 9.10, "price_currency": "USD", "moq": 250, "order_multiple": 25,
    "stock": null, "lead_time_weeks": 14, "lifecycle": "active|nrnd|allocation|eol|unknown",
    "sources": ["Ardent Supply"], "alternate_qualified": false,
    "single_source_accepted": true, "acceptance_note": "why risk is carried",
    "attributes": { "process": "cnc-milling", "tolerance_mm": 0.15 }
  }]
}
```

**Units & conventions:**
- **`fx_rates[CODE]`** = units of document `currency` per **1 unit of `CODE`** (USD doc
  with EUR lines writes `{"EUR": 1.09}`, never `0.926`).
- **Time:** **weeks** everywhere (convert days / ARO on the way in). Effective lead time
  is `0` weeks if `stock` covers the full build need.
- **Quantity:** pieces (`qty_per_unit` may be fractional; buys lift to `moq` and round up
  to `order_multiple`).
- **Threshold precedence:** BOM document → model projection (`build_quantity`,
  `budget_per_unit`, `budget_total`, `lead_time_budget_weeks`, `moq_ratio_limit`,
  `moq_excess_limit`, `moq_idle_limit_fraction`, `moq_excess_total_limit`,
  `single_source_limit`) → pack default.

| Claim tags | Bound gates |
|---|---|
| `sourcing`, `procurement`, `bom`, `supply-chain` | `bom.complete` (broad validity guard) |
| `cost` / `build-cost`, `budget`, `unit-cost` | `bom.cost` (`cost` also binds `bom.complete` and `bom.currency`) |
| `availability` / `lead-time`, `ship-date`, `stock` | `bom.availability` (`availability` also binds `bom.complete`) |
| `moq`, `minimum-order`, `overbuy`, `inventory` | `bom.moq` |
| `process-rules`, `vendor-capability`, `manufacturability`, `dfm` | `bom.process_rules` |
| `single-source`, `supply-risk`, `second-source`, `supply-chain-risk` | `bom.single_source` |
| `currency`, `fx`, `price-currency` | `bom.currency` |

## Where to look next

- `references/guide.md` — secondary failure rules, sealed controls, `bom` table & locator
  semantics, currency edge cases, roll-up arithmetic, and common failure modes.
- `selftest/example_bom.json` / `selftest/baseline.json` — complete passing BOM file and
  annotated baseline projection.
- `references/quote_checklist.md` — reading a vendor quote and spotting exclusions.
- `references/lead_time_reality.md` — what lead times mean and how to schedule against them.
- `references/stock_volatility.md` — reserving the riskiest, highest-qualification-cost parts first.
- `sourcing.md` / `lenses.md` — condensed procurement constraints and 5 supply-chain review lenses.
