# Adversarial lenses — sourcing

Five questions asked before any PO (Method rule 8). Attack the BOM: numbers look like knowledge even when stale.

## 1. What is the single point of failure?
- **One factory in disguise:** Name the line that ends the project. Two distributors for one factory = one source; record `manufacturer`/`mpn` or `bom.single_source` counts suppliers and flatters you.
- **Replacement work:** Rank by redesign, calibration, re-test, doc rev, and re-cert work—not unit price.
- **Concentration & non-BOM SPOFs:** Flag vendors holding multiple critical lines (enclosure + gasket = one fire), sole tooling, one fixture operator, or deposit bank account.

## 2. What happens at 10x — and 0.1x — quantity?
- **Price-tier mismatch:** Catch qty-1 prices used at 1,000, qty-1,000 quotes used for 25, and prototype teaser prices.
- **Scaling cliffs:** Spot tightening MOQs, exhausted stock, and manual assembly turning into weeks.
- **Process jumps & 0.1x:** At 10x, switching process/line/plant/country adds new lead times and first-article. At 0.1x (often build 2), minimums and tooling hurt hardest.

## 3. What if the riskiest part is gone in six weeks?
- **Alternate readiness:** Drop-in or rework (name it)? Name *who* qualifies it and *when* they are free—untested alternates do not exist.
- **Buffer & redesign:** Count weeks of build on hand (buy buffer before stock vanishes); price redesign time and whether it breaks committed tooling.

## 4. What is excluded from the quote?
- **NRE & logistics:** Tooling, fixtures, stencils, programming, first-article, test, per-order setup; freight, insurance, duty, brokerage, importer of record.
- **Terms & hidden specs:** Validity days, qty tier, deposit gating lead time, per-line vs. per-PO minimums, assumed tolerance/finish/material (cost jumps at 0.02 mm). Run `references/quote_checklist.md`.

## 5. Who qualifies the alternate — and who decides?
- **Signed qualification:** Name signer, test, and duration per critical line; confirm it covers the *current* revision.
- **Risk & ripples:** Record who accepts single-source risk with written reason; check if a new manufacturer shifts firmware, calibration, envelope, or cert marks.

## Before the money moves
- **Release gate:** Order riskiest line first; every sourcing claim `PASS` (never `SKIP`); read quote exclusions aloud to a second person; anchor schedule to *longest* BOM lead time (not average/typical).
