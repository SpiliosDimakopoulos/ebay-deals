# Kit origin

Files copied from `vinted-deals` (a sibling folder `../vinted-deals`, not part of this repository), with the sha1 of the SOURCE file at the time of the copy.
`python tools/selfcheck.py` warns (it does not fail) when a source file changed since: the owner decides whether to sync. READ-ONLY on the source.
Regenerate (only after a decision to sync): `python tools/kit_origin.py --write`.

| file here | source in vinted-deals | sha1 of the source | adaptation |
|---|---|---|---|
| `project.py` | `project.py` | a5214463c1d9251a8f7e90be35e6cfc0b9bb05c1 | edited per PLAN 8.1 (names, CORE_FILES, tasks, no packages) |
| `core/settings.py` | `core/settings.py` | 5d59749d0bc6be62529690c6ffc22b113654e85c | paths of ebay-deals (ebay.sqlite, vinted_ref.sqlite, html, env_file, vinted_root) |
| `core/schedule.py` | `core/schedule.py` | 7aa9f9ca4424cd3ea563904a7f08b2782337b055 | slots are {hour: [modes]} (config/schedule.json of PLAN 8.2) |
| `core/gatekeeper.py` | `core/gatekeeper.py` | 063f6c41f218c673ea385f76ded4246f7b8bb1ab | PLAN 8.3: collect_refusal = .env allowlist, daily cap, 24 h pause; Vinted host/credential rules removed |
| `core/report.py` | `core/report.py` | 0e379cae903354659e0fe43c0add80ef0c6209a2 | PLAN 8.6: Greek eBay block, auction line, HTML with data age, photo download by urllib |
| `core/judge.py` | `core/judge.py` | cb280b4eb03ef8358cfa457cf988c582e5630a0f | PLAN 8.5: _call/parse/add_usage/judge mechanics kept; new PROMPT/SCHEMA/build_input; blind judge removed |
| `core/actions.py` | `core/actions.py` | 8cbf1ac92616cdea52513aa5b92ff75757d40387 | unchanged (the irreversible publish path); only the outbox name pattern differs (rules.py) |
| `adapters/ports.py` | `adapters/ports.py` | d6feed182de138d16683fe59ada08034c39f8aec | SourcePort reduced to search/get_item |
| `adapters/telegram.py` | `adapters/telegram.py` | 5ce979009d9b53df3888e5b735bab95c438bd8b6 | urllib instead of httpx (no vendor folder), config via settings.env_file |
| `tools/common.py` | `tools/common.py` | b7410e3391cd31879b2729fef6d7821462580fd4 | unchanged |
| `tools/locks.py` | `tools/locks.py` | 6d4a854df2f231cdbf38badeb38923b9f6c7eea2 | unchanged |
| `tools/run_logger.py` | `tools/run_logger.py` | 19da972b4b047a1a92dd069ac7ac83765641bbd2 | '[extensions] SKIPPED' marker removed |
| `tools/runlog.py` | `tools/runlog.py` | b65d25f0e5a1a27356d45ab8dac088851f3260a2 | unchanged |
| `tools/run_hidden.py` | `tools/run_hidden.py` | b3eea56df912cf5decaaa1f36f3e446d33b57b41 | controller job and problems_page hook removed |
| `tools/selfcheck.py` | `tools/selfcheck.py` | 6bccc57733eef761d54b4b0a5e0c5a7e835f259c | import list of ebay-deals; prints kit-origin warnings |
| `tools/selfheal.py` | `tools/selfheal.py` | 6ecb62405b05f17768e2c8fe92ff6ad6739e53a5 | store name ebay.sqlite |
| `tools/state_backup.py` | `tools/state_backup.py` | 4e1ef5662680ca7e2e792ee7e76c2082f7edf65e | snapshot strips the candidates table (24 h rule); off-disk mirror removed |
| `tools/deploy.py` | `tools/deploy.py` | 1dd7ee2c0ea1551eabc5f431c63cfbd0513d50d5 | import list of ebay-deals |
| `tools/core_seal.py` | `tools/core_seal.py` | 8265e1e9a51ba2c1180a5c1bf486be32d8e13f9c | unchanged |
| `tools/nice.py` | `tools/nice.py` | 0cda72494c3c3436bdb3d5db4c7e9b331462780b | unchanged |
| `tools/housekeeping.py` | `tools/housekeeping.py` | 55bd7db5c20ac45e5be6f1b2efc214982efcd2be | unchanged |
| `tests/helpers.py` | `tests/helpers.py` | 4f1dc22e68a1be96bba372b35d3d2b4639e20c9c | sandbox without `cli.py init`; fake .env |
| `tests/test_core_seal.py` | `tests/test_core_seal.py` | b3e45990a88a1fff2b97df11ddd65d5461976174 | unchanged |
| `tests/test_locks.py` | `tests/test_locks.py` | efc8f353535a5f5c2faea645983b9fb3ffbb397d | unchanged |
| `tests/test_nice.py` | `tests/test_nice.py` | dd2ab9428146f7ba39ef314c97c4f257195e7a12 | unchanged |
| `tests/test_common.py` | `tests/test_common.py` | 47b6fa5e2d8d93c482c20e0ba16ca7a8e20392a5 | unchanged |
