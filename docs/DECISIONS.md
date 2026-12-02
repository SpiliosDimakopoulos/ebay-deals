# ebay-deals decisions

## E1 (19-11-2026) Plan v1 accepted
Owner accepted PLAN.md §12 A1-A9 as proposed: landed cost + profit/margin instead of "shipping < 5 EUR"; shipping <= 15, landed <= 250;
EU + GR + CY sellers only via EBAY_DE + itemLocationCountry; feedbackScore >= 5 in memory only; outcomes.landed kept for Phase 3;
separate weekly Telegram cap 10; 17 initial queries. Phase 1 (shadow, HTML only) starts as soon as Phase 0 passes selfcheck.
Pending owner actions before Phase 2: A3 email eBay support, A4 EPN signup, A8 Telegram keys in .env.

## E2 (19-11-2026) Fixes after the first two live dry runs, Phase 1 started
Run 1: the judge saw 60 candidates, 51 parts + 5 accessories keyed to whole-watch / whole-console references (a 3 EUR 'casing clamp' at Seiko 5 ref 175).
Run 2: games keyed to the console (Super Mario 3D Land at the 3DS console ref 142): Vinted's gaming keys are consoles, games have no model key.
Changes: watches in eBay category 31387 (Armbanduhren) only; gaming queries are consoles (category 139971: switch, switch lite, switch oled,
game boy, 3ds, ds lite) with `exclude_unless` (game words without console words); judge kind `software`; MIN_LANDED_RATIO 0.20 (landed < 20 % of
the reference never queued); summaries without shippingOptions (~1/3) valued at 15 EUR, the fresh getItem must confirm a real EUR option to GR;
max bid = (resale - 3)/1.5 - shipping - import (exact 50 % margin). Test-run data cleared; scheduled tasks created (owner's go); Phase 1 day 1 = 19-11.
Phase 1 verdict due 26-11: elite precision >= 30 % and >= 3 elite/week -> Phase 2; < 1 elite/week with coverage >= 30 % -> stop.

## E3 (19-11-2026) No electronics
Owner: electronics do not interest him, on eBay or Vinted. The 6 console queries removed (11 left: 8 watches, 2 tops, 1 lego); gaming candidates
deleted from state; vinted-deals D24 switched off its gaming niche and the 11 electronics census leaves. Calls/day drop to ~600 new + ~216 auction.

## E4 (19-11-2026) Fixes after the review (docs/REVIEW_20261119.md); owner: "do what you think best"
The owner delegated the review's open decisions; taken as proposed. (1) Auctions: a summary without `price` is priced at `currentBidPrice`
(day 1: every auction dropped as 'no price'). (2) The fresh getItem names why it failed (`why`, event `fresh_drop`). (3) Watches only: tops
(Vinted ref ~28 EUR) and lego (theme keys 13-18 EUR) cannot pass PRE_MIN_PROFIT 15 even at landed 0 (0 of 2175 on day 1); 162 calls a day freed.
(4) Stop-at-seen per (query, country, mode) in `pair_seen`: overlapping queries no longer stop each other ('tissot' found fewer than 'tissot prx').
(5) Candidates are stored during the sweep, before seen; a network error skips one pair. (6) Worker: a title naming several models takes the
lowest model-level reference, low-confidence when they differ by more than x1.5 (PR50 titled 'PRX'). (7) `title_terms.json` "low_if": ladies' watches,
non-G-Shock Casio codes, 'for restore' keep a reference but are never elite. (8) resale = min(ref x 0.90, p40). (9) Judge: no MCP servers, project
settings only, 1 call per slot, the queue ranks what can be elite first and search-without-shipping last; prompt without consoles.
(10) Photos of today only; the 6 h freshness is checked in elite_gate; request rows carry {items, new} per page.
The Phase 1 verdict date stays 26-11, but the days from 20-11 (after these fixes) should weigh more than 19-11.
E4b (same day): the first run after E4 took > 80 min. pair_seen started empty, so every listing of every page was processed, and each listing
cost 4-5 autocommits. On the live store a commit cost ~0.5 s (on a copy of the same store: ~3 ms; cause outside the code, likely a file scanner on
state/, ΜΕ). Fix: one transaction per search page (`sweep.run_sweep`): 200 listings 0.05 s instead of 2.7 s on the copy. The slow run was stopped
with control/STOP (graceful: the sweep ends at the next request, the rest of the run completes) and STOP removed afterwards.

## E5 (23-11-2026) Queries per solid Vinted key, family/type fallback in the worker, auctions in every slot; owner: "proceed as you think best"
Why: 4 shadow days (20-23/11) gave 0 elite from 717 new listings (399 accepted, 95 judged; one near-miss lost at the fresh check: no shipping option to
Greece). Measured on the 110 candidates of 23-11: (a) eBay landed prices sit at about 2x the elite ceiling of their key (Seiko 5: ceiling 68, median
landed 175); no candidate had a margin between 10 % and 110 %, so lowering the bar would add nothing; (b) 59 of 110 came from two queries whose keys
cannot pay ('citizen eco-drive' ceiling 32-47, 'casio g-shock' 38); (c) 60 of 110 were valued at brand level (never elite, H7) because
`market.model_of` returns the first pattern that matches and the code patterns come before the family names.
(1) `config/queries.json`: 14 queries built from the Vinted side (every model/type key with >= 8 sellers, not low, ceiling >= 60 EUR; the list is in
`_why_model_queries`): the brands tissot / seiko / citizen plus the best keys, Pro Trek in both spellings; max_price 160 (casio 100). No other niche has a
key with a ceiling >= 60. (2) `tools/vinted_ref_worker.named_fallback`: a code key without a model-level reference takes the model the title itself
names (lowest; low when the named models, or the code's own few Vinted listings, disagree by more than x1.5), else the type the title names, and
that only when Vinted has no listing of the code. Replay on the 110 live titles: brand level 58 -> 44, able to carry an alert 37 -> 51.
(3) `title_terms.json`: cronografo / chronographe / solare / quarz get their English word (the type patterns are English/Greek/Romanian).
(4) `schedule.json`: auctions in all 6 slots (the 4 h window now covers 08:00-03:00; before, an auction ending 00-11 or 15-17 was never seen):
252 calls a slot (cap 400), 1512 a day (cap 2000). A HYPOTHESIS: the 3 auction rows seen so far had a negative margin. (5) `cli.py`: the reasons a
judged candidate was not elite are counted per run (`run_done.not_elite`, counts only), so the Phase 1 verdict is not made blind.
Not done: Best Offer flag (needs a stored column in the sealed `core/state.py`), typo queries (`sweep.py` sends auto_correct=KEYWORD), private-seller
words. Seen in vinted-deals and NOT touched (H10): the keys PROTREK / PRO TREK and ECODRIVE / ECO DRIVE are split, each half with fewer sellers.
The 7 shadow days restart at the install; PLAN 11's verdict moves to 7 days after it.

## E6 (30-11-2026) Phase 1 verdict: stopped (PLAN 11 stop rule); owner: "take it on, decide what is best"
7 shadow days after the E5 install (23-11 17:06 to 30-11 11:04): 37 runs, 9,328 eBay calls, 0 elite, coverage about 50 % (60 of 122 at the last run).
The rule fixed in advance was "< 1 elite a week with coverage >= 30 % = stop". The cause is structural, as E5 measured: eBay EU landed prices sit at
about 2x the elite ceiling of their Vinted key, and what looks cheap is parts, lots and movements (201 of 496 judgements were `part`).
Done: `control/STOP` written (every run now ends at the gate; delete the file to resume). Nothing else touched: scheduled tasks, seal, keys and
state stay as they are, so a resume is one file. Worth a second look only if vinted-deals' D25 gives real sold prices that are higher than the
asking medians the ceilings were built on.
