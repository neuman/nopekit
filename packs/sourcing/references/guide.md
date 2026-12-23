# sourcing — reference guide

Deep reference for the `sourcing` pack: gate edge cases, sealed controls, prerequisites,
the `bom` site view and locator rules, currency/arithmetic details, and common failure
modes.

## Gate details, controls, and prerequisites

### Secondary failure conditions

Three gates fail on more than their headline number, and say so in the verdict:
- `bom.cost` also fails when an `order_minimums` key names a vendor no line buys from
  (names match ignoring case and space, so a mismatch means a misspelled vendor whose
  real minimum was silently dropped, or an unplaced order).
- `bom.moq` also fails when a single line past `moq_ratio_limit` idles more than
  `moq_excess_limit`.
- `bom.availability` fails on any unknown ship date or dead lifecycle whether or not a
  budget exists, and SKIPs the lead-vs-budget comparison when `lead_time_budget_weeks` is
  absent rather than passing an unbounded schedule.

`bom.complete` binds to the whole domain (`sourcing`, `procurement`, `bom`, `cost`,
`availability`, `supply-chain`) on purpose: it is this pack's validity gate. Every other
number below it is arithmetic on the document, so when the document has holes, the other
verdicts are fiction and should fall with it. The other gates bind narrowly, so a
lead-time problem never reads as a cost problem.

### Sealed controls and known-good channel

| Gate | Known-bad fixture (`selftest/bad_boms.py`) |
|---|---|
| `bom.complete` | one line's price cell blanked |
| `bom.cost` | one line re-quoted to 10 budgets |
| `bom.availability` | one line marked `eol` |
| `bom.moq` | one MOQ raised past the build |
| `bom.process_rules` | one attribute outside the vendor's set |
| `bom.single_source` | the second source disappears |
| `bom.currency` | one line re-quoted in a currency with no rate |

Each fixture changes exactly ONE commercially meaningful thing, in the direction that
gate cares about, on a copy of the pack's own `selftest/baseline.json` — never on the
host project's BOM. No fixture hardcodes a magnitude either; each reads the limit it has
to beat out of the baseline the gate reads it from. Run them with
`nopekit gate selftest sourcing`.

Each gate also declares its **known-good** control, `selftest/good_boms.py:baseline_bom`:
the baseline BOM, unchanged, handed through `ctx.extra["bom"]` — the channel every
fixture above uses. The baseline alone reaches the gates through `params["bom"]`, and a
pair that reaches a gate through two channels shows nothing (`channels differ`): a gate
that read `extra` and `params` differently could pass one and fail the other.

### Prerequisites rationale

`bom.complete` is the prerequisite (`needs`) of `bom.cost` and `bom.moq`: an unpriced or
unorderable line, a price in a currency the document cannot convert, or a quantity,
spares fraction, MOQ or order multiple that cannot be read makes their arithmetic over
the BOM a work of fiction. Below it failing they are not run, and a claim tagged only
`build-cost` or `moq` reads Skipped, `prerequisite failed: bom.complete`.

`bom.availability`, `bom.process_rules` and `bom.single_source` have no prerequisite. A
ship date, a capability rule and a source count do not depend on another line's price,
and `bom.complete` fails on any unpriced line: with the edge, one blank price cell hid a
real end-of-life fail behind a skip that named the wrong root, until the unrelated price
was filled in. `bom.availability` refuses the one input it shares with the guard itself —
a line whose quantity cannot be read is never covered by stock. `bom.currency` has no
prerequisite either: its own control fails `bom.complete` (one line not orderable), which
would pre-empt it.

## Site view (`bom`) and locators

| View | Kind | Payload | Addressed by |
|---|---|---|---|
| `bom` | `table` | every line with purchase quantity, unit and extended cost, effective lead time, lifecycle, source count and a risk phrase; the run roll-up in `meta.totals` | **row id = the line's `ref`** |

**The row id is `bomlib.ref(line, i)`** — the string a buyer types on a purchase order,
which is also what every locator in this pack targets (`SITE_VIEW_ID` lives beside `ref`
in `bomlib.py` so the gates and view cannot drift).

Three things the table does not do:
- **It does not price anything the gates did not.** The roll-up is `bomlib.rollup`, the
  same function `bom.cost` reports, so the per-unit number on the page matches the
  verdict.
- **It does not fill a blank.** An unpriced line's extended cost is `null`, never `0`.
  `meta.totals.unpriced_lines` names them and notes that totals are understated.
- **It does not sort.** Document order, because that is the order the buyer maintains the
  file in.

`meta.totals` carries per-order minimum shortfalls and amortised one-time charges, so a
reader who sums the Extended column can see where the difference went.

### What each gate pins

| Gate | Locator | Rationale |
|---|---|---|
| `bom.availability` | EOL lines first, then lines with no ship date, then (only when schedule is blown) the single line setting longest lead | Every other line ships sooner; moving them changes nothing |
| `bom.single_source` | **unrecorded** single-source lines only | Lines with a qualified alternate or written acceptance are settled decisions |
| `bom.cost`, `bom.moq`, `bom.currency`, `bom.complete`, `bom.process_rules` | none yet | Offending lines are named in `detail` and evidence files |

At most twelve pins per verdict (counts in `measured` and `detail` are always the real
ones). A BOM line has no geometry and no `position`.

## Units, currency, and the arithmetic

- **Missing base `currency`:** Allowed only while nothing needs converting. If the
  document declares none and every priced line names the same `price_currency`, that code
  IS the document's currency. Two different codes with no stated base leave nothing to
  convert into, so those lines count as unpriced and `bom.currency` fails (preventing
  silent addition of mixed currencies like JPY + EUR + USD).
- **Manufacturer vs supplier counting:** `bom.single_source` counts distinct
  `manufacturer` values where recorded (two distributors shipping one factory's part =
  one source). Where a line records no `manufacturer`, it falls back to counting
  *suppliers*, and the verdict reports how many lines are in that state. Record
  `manufacturer` and `mpn` on anything you would be sad to lose.
- **Threshold defaults:** `moq_ratio_limit`, `moq_excess_limit`,
  `moq_idle_limit_fraction`, `single_source_limit`, and the `spares_fraction` ceiling
  state their rationale and rejected alternatives in `bomlib.py`.

### The arithmetic in one paragraph

For each line the build *needs* `qty_per_unit × build_quantity × (1 + spares)`, and
*buys* that lifted to the MOQ and rounded up to the order multiple — the gap between
those two numbers is where a cheap part quietly becomes an expensive one. Extended cost
is purchase quantity × unit price, never need × price. Vendor subtotals below a stated
order minimum get the shortfall added. One-time charges (tooling, setup, programming, a
test fixture) are added to the run and amortised across it, which is why per-unit cost
falls with quantity and why a per-unit price quoted at one quantity means nothing at
another. Ship date is the longest effective lead time in the BOM, because the build
cannot ship before the last part arrives. **Idle capital** is that same gap in money:
`(purchased - needed) × price`, summed over every line — bounded by a share of parts
spend rather than a flat sum, because the same figure is a sensible alarm on a small buy
and an insult on a large one.

Sanity check: if per-unit cost moves sharply when you change `build_quantity`, the run is
dominated by one-time charges; if it barely moves, it is dominated by parts, and
negotiating tooling is wasted effort.

## Common failure modes

- **`bom.cost` SKIPs with "N lines have no usable price".** Intended: fix `bom.complete`
  first rather than treating unknowns as zero.
- **`bom.availability` FAILs with "no ship date".** No stock and no lead time, stock
  below order need with no lead time for the rest, or stock against an unreadable
  quantity (`qty_per_unit`, out-of-range spares, bad MOQ) — stock cannot cover an unknown
  need.
- **`bom.moq` passes with a 4x overbuy in the detail line.** Intended: 4x on a four-cent
  label is $30. Every line's idle money counts toward the total, and a single line past
  `moq_ratio_limit` that idles more than `moq_excess_limit` fails on its own.
- **`bom.moq` SKIPs on an unpriced overbuy.** A 100x overbuy with no price is not zero
  idle capital; price it or state `moq_excess_total_limit`.
- **`bom.availability` SKIPs with "no `lead_time_budget_weeks`".** No dead parts and
  every line has a ship date, but no schedule budget was written down.
- **`bom.availability` FAILs with "not a number of weeks".** Vendor text like `ARO 8
  weeks` or `TBD`; ARO starts at PO, so convert to calendar weeks on the way in.
- **`bom.cost` FAILs while per-unit cost is under budget.** An `order_minimums` key names
  a vendor no line buys from.
- **`bom.currency` FAILs on a priced line.** Missing/unusable `fx_rates` entry or mixed
  currencies with no base `currency`; `bom.cost` skips alongside it.
- **`bom.single_source` FAILs on a known single-source part.** Set
  `single_source_accepted: true` with an `acceptance_note` recording re-qualification
  cost to make the trade conscious and green.
- **`bom.process_rules` FAILs with "the design does not declare it".** A rule requires a
  `design` attribute your BOM never declared.
- **Everything SKIPs.** No `bom_path` (or inline `bom`) in the projection.
