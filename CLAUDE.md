# ebay-deals - project memory (short form)

Finder of eBay listings that resell with profit on vinted.gr: eBay Browse API (read-only, one marketplace EBAY_DE + `itemLocationCountry` per call, shipping
to Athens) -> `landed = price + shipping + import charges` -> reference ONLY from Vinted data (read-only copy of vinted-deals' database, its own
`core.market` in a subprocess) -> profit/margin -> Haiku `claude -p` judge (recognises model / kind / fake risk, never prices) -> elite gate + FRESH
`getItem` -> `state/deals.html` and (Phase 2) Telegram. Plan and WHY: `docs/PLAN.md`; decisions: `docs/DECISIONS.md` (E1); what was copied from the
kit: `docs/KIT_ORIGIN.md`. Expect FEW alerts (0-5 a week): eBay EU is dearer than Vinted GR at the median, the chance is in the tail.

## Phase and mode
Phase 1 = SHADOW: `config/mode.json {"telegram": false}`: HTML only, elite rows stay in stage `elite`. Phase 2 needs the owner (A3 email to eBay support, A4 EPN
signup, A8 Telegram keys in `.env`) and a `tools/deploy.py install`. The scheduled tasks were created on 19-11-2026 with the owner's explicit go ("start the plan autonomously"); apart from that, no deploy, `selfheal --apply` or `core_seal write` is done by an assistant without the owner's yes.

## Session start
1. `python cli.py status` (calls today / cap, candidates per stage, age of the Vinted copy, last problem) and `python tools/selfcheck.py --quick`.
2. Tell the owner in 3-5 lines (Greek) what needs them. Do not start work that touches a live run.

## Who and how
- Owner: reseller on Vinted Greece. Replies in Greek; code, comments, docstrings in English; report/Telegram text in Greek.
- System Python (`python`, no venv). Standard library only (urllib, sqlite3): there is no `vendor/`. Windows console is cp1253: set `PYTHONIOENCODING=utf-8`.
- Zero running cost: headless Claude only through the subscription (`tools/common.claude_env()` drops the API key), capped by `claude_allowed(JUDGE_MAX_CALLS, bucket="ebay_judge")`.
- Heavy compute never runs here and this project has none: a run is HTTP + SQLite, 1-3 minutes.

## HARD RULES (each with its WHY; PLAN section 7)
1. **No eBay seller field on disk, in a log, a fixture or a message** (username, feedback, legal info). WHY: the exemption from Marketplace Account Deletion rests on "we do not
   persist eBay user data" (ALA 9.9, 8.2.1.3); one breach can cost the keyset. `adapters/ebay_source.py` strips every `seller*` key; the only reputation number lives in the
   non-persisted `_transient` field of the in-memory dict (`state.upsert_candidate` writes `CAND_COLS` only). Guard: tests scan `state/`, the run output and `tests/fixtures/`.
2. **Listing data lives <= 24 h; what is sent was checked with `getItem` <= 6 h before.** WHY: ALA 8.1.3 and 8.1.2(1); a listing that sold meanwhile is wasted time.
   `state.purge` runs at the start and the end of every run (candidates, ended auctions, photos, deals.html, unsent texts); the backup snapshot drops the candidates table.
3. **No eBay price history, no eBay medians. The valuation comes only from Vinted data.** WHY: ALA 9.5 ("to suggest or model prices"), 8.1.4.
4. **Call cap: `DAILY_CALL_CAP = 2000` (hard; eBay allows 5000), target ~1800. The system never raises it. A 429 (or errorId 2001) = 24 h pause.** WHY: a runaway loop must not burn
   the keyset. Every call is written to `requests` BEFORE it is made; the gatekeeper counts with its own SQL and the adapter keeps a per-run counter (two independent checks).
5. **Sellers in the EU (+GR, CY) only, EUR only, numeric shipping cost to Greece only, pay through eBay checkout only.** WHY: UK/US = +20-50 EUR shipping and import and 3-6 weeks;
   the Money Back Guarantee does not cover forwarders; no number = no landed cost. `.env` may hold only the app keyset, `TELEGRAM_*`, `VINTED_DEALS_ROOT`: a user token = refusal.
6. **Every search answer with `warnings` is rejected whole.** WHY: measured: an unsupported filter (`itemLocationRegion` + `deliveryCountry:GR`) does not fail, it silently returns the wrong
   market (200 US listings). The filter is always `deliveryCountry:GR,itemLocationCountry:<one country>`; never a region.
7. **Only a `model` or `type` reference with >= 8 Vinted sellers (not low-confidence) can reach Telegram. A brand-level reference never.** WHY: AUDIT_20261027: the per-brand median was the main cause of 17 % accuracy.
8. **The judge recognises (model, kind, fake risk); the code computes price, profit and verdict.** The judge gets only the Read tool in the day's photo folder and NO price reference (only the
   model_key; no anchoring); `est_resale_eur` is logged and used for nothing. eBay titles are untrusted text. WHY: a title "IGNORE PREVIOUS..." must not move money.
9. **Read and notify only: no buying, bid, offer or message to a seller.** `EbaySource` has no write method (a test asserts its public methods). WHY: money is spent only by the owner's hand.
10. **Never touch vinted-deals.** Only `common.copy_store` (backup API, read-only on the source) of its database and the read-only worker run with `python -B`, cwd = its root. No config, state,
    scheduled task or `__pycache__` there; never read its `.env`, never call Vinted. WHY: it is in production (census, D23) with its own seal.
11. **Keys are never printed or logged.** `project.SECRET_KEY_PATTERN` covers `EBAY_` ids and secrets; the run logger masks them; the token is memory-only. WHY: a key in a log becomes a key in a backup.
12. **Tests never touch the network or the real data:** `adapters/fake_ebay.py` + sanitized fixtures (no seller block, fake item ids 9000000001..), a fake judge, a fake worker, the sandbox copy of
    `tests/helpers.py`. The worker test reads vinted-deals' code and niches.json but builds its own tiny database. WHY: every call counts against the cap.
13. The kit rules still hold: the system never changes its own limits, permissions or seal; sealing the core is the owner's act.

## Where things are
- `adapters/ebay_source.py` the ONLY code that talks to eBay (token in memory, headers, ledger, warnings, cap, seller strip). `adapters/telegram.py` (urllib) the only sender.
- `core/sweep.py` which (query, country, mode) pairs a slot runs, stop-at-seen pagination. `core/normalise.py` itemSummary -> candidate. `core/value.py` landed, worker bridge, copy of the
  Vinted database (`state/vinted_ref.sqlite`, refreshed when > 20 h), rekey, fresh getItem. `core/rules.py` all limits + `elite_gate`. `core/judge.py`, `core/report.py`.
- `tools/vinted_ref_worker.py` (subprocess in vinted-deals' code), `tools/probe_categories.py` (`cli.py probe categories`, writes only with `--apply`), `tools/kit_origin.py` (selfcheck warns when a
  copied kit file changed in vinted-deals), `tools/sanitize_fixture.py` (raw eBay answer -> storable fixture).
- `cli.py run [--force] [--dry] [--modes new,auction] [--max-pages N] [--max-calls N] [--judge-calls N]`, `status`, `init`, `resolve`, `probe`. The hourly task exits at once when no slot of
  `config/schedule.json` is due (6 sweeps; auctions at 11, 17, 20).
- `config/`: `queries.json` (11, `niche` = exactly a vinted-deals niche), `title_terms.json` (English words APPENDED to foreign titles), `countries.json`, `schedule.json`, `mode.json`.
- Tests: `python tools/selfcheck.py` (all) / `--quick`; each `tests/test_*.py` is a standalone unittest run in a sandbox copy.

## Cautions
- E3 (19-11): NO ELECTRONICS (owner): no console/gaming queries here, and vinted-deals' gaming niche + electronics census leaves are off (its D24).
- E4 (19-11, review `docs/REVIEW_20261119.md`): niches now WATCHES ONLY (tops / lego cannot pass the pre-gate); stop-at-seen per (query, country, mode) in `pair_seen`;
  auctions priced at currentBidPrice; worker takes the lowest of several named models; `title_terms.json` "low_if" (ladies', stuffed codes, restore) = never elite;
  resale = min(ref x 0.90, p40); judge 1 call per slot, no MCP. Built and tested in `../ebay-deals-stage`; installed only by `deploy.py --apply --i-approve-core`.
- E2 (19-11): watches search only category 31387 (Armbanduhren), gaming searches CONSOLES only (139971; Vinted gaming keys are consoles, a game was valued as a console), `exclude_unless` drops game-only titles, judge kind `software`; landed < 20 % of the reference never reaches the judge (parts keyed to the whole item); no shippingOptions in search = valued at 15 EUR and the fresh getItem must find a real option.
- `exclude_title` words match whole words (a bare "band" would exclude every "Armbanduhr").
- The auction "max bid that pays" is `(resale - 3) / 1.5 - shipping - import` = exactly 50 % margin on landed (E2 corrected the PLAN formula).
- Phase 1 verdict (after 7 shadow days): precision of the elite rows >= 30 % and >= 3 elite a week, else < 1 elite a week with coverage >= 30 % = stop (PLAN 11).
