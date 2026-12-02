# ebay-deals

**Find eBay listings in the EU that resell at a profit on Vinted Greece — built, measured, and stopped by its own rule.**

![status](https://img.shields.io/badge/status-archived%20experiment-lightgrey)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![tests](https://github.com/SpiliosDimakopoulos/ebay-deals/actions/workflows/tests.yml/badge.svg)
![platform](https://img.shields.io/badge/platform-Windows-0078D6)
![deps](https://img.shields.io/badge/dependencies-standard%20library%20only-brightgreen)
![license](https://img.shields.io/badge/license-MIT-green)

ebay-deals is a small, careful arbitrage scanner. It searches the eBay Browse API (read-only) for listings in EU countries
that ship to Greece, works out the *landed* cost (price + shipping + import charges), values the item **only** from Vinted
resale data, asks a cheap LLM judge to recognise what the item actually is, and keeps a listing only if it clears a strict
profit-and-margin gate after a fresh re-check.

> **Status: archived.** The project ran for 11 days in shadow mode (no alerts sent), made 9,328 eBay calls and found
> **0 deals** that passed the bar. The verdict rule was fixed before the run, so the project was stopped by it. The reason
> is structural: shipping and import costs to Greece put eBay EU landed prices at about **2x** what the same item resells
> for on Vinted Greece. The code is published as a worked example of a rule-bound, API-licence-aware data pipeline.

## How it works

```
eBay Browse API (EBAY_DE, one itemLocationCountry per call, deliveryCountry:GR)
        │  every call written to a ledger BEFORE it is made; hard daily cap
        ▼
normalise ──► seller fields stripped, EU/EUR/numeric-shipping only
        ▼
landed cost = price + shipping to GR + import charges
        ▼
Vinted reference (model / type key with ≥ 8 sellers; never brand level)
        ▼
pre-gate ──► LLM judge (recognises model, kind, fake risk — never prices)
        ▼
elite gate: profit ≥ 20 EUR and margin ≥ 50 %
        ▼
fresh getItem (≤ 6 h old) ──► HTML report  /  Telegram alert (phase 2)
```

| Area | Where |
|---|---|
| The only code that talks to eBay (token in memory, ledger, cap, seller strip) | `adapters/ebay_source.py` |
| Which query × country × mode a time slot runs, stop-at-seen pagination | `core/sweep.py` |
| Listing → candidate | `core/normalise.py` |
| Landed cost, Vinted reference, fresh re-check | `core/value.py` |
| Every limit and the elite gate in one file | `core/rules.py` |
| Last check before any request (keys allow-list, cap, pause) | `core/gatekeeper.py` |
| LLM judge (structured JSON output, untrusted titles) | `core/judge.py` |
| CLI: `run`, `status`, `init`, `resolve`, `probe` | `cli.py` |

## Design rules worth stealing

Each rule has a reason written next to it in [`CLAUDE.md`](CLAUDE.md) and [`docs/PLAN.md`](docs/PLAN.md):

- **No eBay seller data ever touches disk, logs, fixtures or messages** — tests scan the state, the run output and the fixtures for it.
- **Listing data lives at most 24 h**, and anything shown was re-checked with `getItem` less than 6 h before (eBay API License Agreement 8.1).
- **No eBay price history.** Valuation comes only from the resale market.
- **Hard call cap below eBay's limit**, counted twice independently (ledger SQL + per-run counter); a `429` means a 24 h pause.
- **Any search answer carrying `warnings` is rejected whole** — an unsupported filter does not fail, it silently returns the wrong market.
- **The LLM recognises, the code decides.** The judge never sees a price reference, so a title like "IGNORE PREVIOUS…" cannot move money.
- **Read and notify only** — the eBay adapter has no write method, and a test asserts it.
- **Tests never touch the network**: a fake eBay server, sanitised fixtures, a fake judge.

## The negative result

The full decision log is in [`docs/DECISIONS.md`](docs/DECISIONS.md). In short:

| | |
|---|---|
| Shadow run | 23–30 Nov 2026 (after a first 4-day pass and a tuning round) |
| eBay calls | 9,328 over 37 runs |
| Deals passing the gate | 0 |
| Typical landed price vs. resale ceiling | ~2x (e.g. Seiko 5: ceiling 68 EUR, median landed 175 EUR) |
| What looked cheap | mostly parts, lots and movements (201 of 496 judgements) |

Lowering the bar would not have helped: no candidate had a margin between 10 % and 110 %.

## Running it

Standard library only, Python 3.10+. Built for Windows (it ran as Windows scheduled tasks); the core logic is portable, the process-control helpers are Windows-first.

```bash
cp .env.example .env          # add an eBay production keyset (application token, Browse API)
python cli.py init            # create state, check the keys
python cli.py run --dry       # one sweep without sending anything
python cli.py status
python tools/selfcheck.py     # every test, each in a sandbox copy, no network
```

Valuation needs a separate Vinted resale-data project (`vinted-deals`, not public) next to this folder or at
`VINTED_DEALS_ROOT`; without it the tests that need it are skipped and a run has no reference prices.

## Docs

- [`docs/PLAN.md`](docs/PLAN.md) — the original plan and its reasoning (Greek)
- [`docs/DECISIONS.md`](docs/DECISIONS.md) — decision log, including the stop verdict
- [`docs/REVIEW_20261119.md`](docs/REVIEW_20261119.md) — an independent review and the fixes it led to (Greek)
- [`docs/EBAY_SUPPORT_QUESTION.md`](docs/EBAY_SUPPORT_QUESTION.md) — the API-licence question about caching
- [`docs/KIT_ORIGIN.md`](docs/KIT_ORIGIN.md) — which files were adapted from the sibling project

## License

MIT — see [LICENSE](LICENSE). Not affiliated with eBay or Vinted.
