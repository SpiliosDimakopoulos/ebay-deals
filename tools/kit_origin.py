"""tools/kit_origin.py - where the copied kit files came from (PLAN.md 2) and whether the source moved on since.

    python tools/kit_origin.py            print the warnings (a source file whose sha1 changed since the copy), exit 0 always
    python tools/kit_origin.py --write    regenerate docs/KIT_ORIGIN.md from the CURRENT source files (only after the owner decided to sync)

docs/KIT_ORIGIN.md lists, for every file copied from vinted-deals, the path in the source and the sha1 of the SOURCE file at the time of the copy.
selfcheck calls `warnings()`: a changed source is a WARNING, never a failure - the owner decides whether to sync. READ-ONLY on vinted-deals.
"""
import hashlib
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.dirname(HERE)
DOC = os.path.join(CODE, "docs", "KIT_ORIGIN.md")
# destination (relative to ebay-deals) -> (path in vinted-deals, how it was adapted)
COPIED = {
    "project.py": ("project.py", "edited per PLAN 8.1 (names, CORE_FILES, tasks, no packages)"),
    "core/settings.py": ("core/settings.py", "paths of ebay-deals (ebay.sqlite, vinted_ref.sqlite, html, env_file, vinted_root)"),
    "core/schedule.py": ("core/schedule.py", "slots are {hour: [modes]} (config/schedule.json of PLAN 8.2)"),
    "core/gatekeeper.py": ("core/gatekeeper.py", "PLAN 8.3: collect_refusal = .env allowlist, daily cap, 24 h pause; Vinted host/credential rules removed"),
    "core/report.py": ("core/report.py", "PLAN 8.6: Greek eBay block, auction line, HTML with data age, photo download by urllib"),
    "core/judge.py": ("core/judge.py", "PLAN 8.5: _call/parse/add_usage/judge mechanics kept; new PROMPT/SCHEMA/build_input; blind judge removed"),
    "core/actions.py": ("core/actions.py", "unchanged (the irreversible publish path); only the outbox name pattern differs (rules.py)"),
    "adapters/ports.py": ("adapters/ports.py", "SourcePort reduced to search/get_item"),
    "adapters/telegram.py": ("adapters/telegram.py", "urllib instead of httpx (no vendor folder), config via settings.env_file"),
    "tools/common.py": ("tools/common.py", "unchanged"),
    "tools/locks.py": ("tools/locks.py", "unchanged"),
    "tools/run_logger.py": ("tools/run_logger.py", "'[extensions] SKIPPED' marker removed"),
    "tools/runlog.py": ("tools/runlog.py", "unchanged"),
    "tools/run_hidden.py": ("tools/run_hidden.py", "controller job and problems_page hook removed"),
    "tools/selfcheck.py": ("tools/selfcheck.py", "import list of ebay-deals; prints kit-origin warnings"),
    "tools/selfheal.py": ("tools/selfheal.py", "store name ebay.sqlite"),
    "tools/state_backup.py": ("tools/state_backup.py", "snapshot strips the candidates table (24 h rule); off-disk mirror removed"),
    "tools/deploy.py": ("tools/deploy.py", "import list of ebay-deals"),
    "tools/core_seal.py": ("tools/core_seal.py", "unchanged"),
    "tools/nice.py": ("tools/nice.py", "unchanged"),
    "tools/housekeeping.py": ("tools/housekeeping.py", "unchanged"),
    "tests/helpers.py": ("tests/helpers.py", "sandbox without `cli.py init`; fake .env"),
    "tests/test_core_seal.py": ("tests/test_core_seal.py", "unchanged"),
    "tests/test_locks.py": ("tests/test_locks.py", "unchanged"),
    "tests/test_nice.py": ("tests/test_nice.py", "unchanged"),
    "tests/test_common.py": ("tests/test_common.py", "unchanged"),
}


def vinted_root():
    sys.path.insert(0, CODE)
    from core import settings
    return settings.vinted_root()


def sha1_of(path):
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def read_doc(path=DOC):
    """{dest: (source rel, sha1)} parsed from the table of KIT_ORIGIN.md."""
    out = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for ln in f:
                m = re.match(r"\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*([0-9a-f]{40})\s*\|", ln)
                if m:
                    out[m.group(1)] = (m.group(2), m.group(3))
    return out


def warnings(root=None, doc=DOC):
    """[text] - one per source file that changed or vanished since the copy (empty list = in sync). Never raises."""
    try:
        root = root or vinted_root()
        listed = read_doc(doc)
        out = [] if listed else [f"{os.path.basename(doc)} is missing or lists no files"]
        for dest, (src, sha) in sorted(listed.items()):
            p = os.path.join(root, *src.split("/"))
            if not os.path.isfile(p):
                out.append(f"{src}: source file is gone (copied as {dest})")
            elif sha1_of(p) != sha:
                out.append(f"{src}: changed in vinted-deals since the copy ({dest}) - decide whether to sync")
        return out
    except Exception as e:
        return [f"kit origin check could not run ({type(e).__name__}: {e})"]


def write_doc(root=None, doc=DOC):
    root = root or vinted_root()
    lines = ["# Kit origin", "",
             f"Files copied from `vinted-deals` (source root `{root}`), with the sha1 of the SOURCE file at the time of the copy.",
             "`python tools/selfcheck.py` warns (it does not fail) when a source file changed since: the owner decides whether to sync. READ-ONLY on the source.",
             "Regenerate (only after a decision to sync): `python tools/kit_origin.py --write`.", "",
             "| file here | source in vinted-deals | sha1 of the source | adaptation |", "|---|---|---|---|"]
    for dest, (src, how) in COPIED.items():
        lines.append(f"| `{dest}` | `{src}` | {sha1_of(os.path.join(root, *src.split('/')))} | {how} |")
    with open(doc, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    if "--write" in a:
        write_doc()
        print(f"written {DOC}")
        return 0
    w = warnings()
    for t in w:
        print("WARNING " + t)
    print("kit origin: in sync" if not w else f"kit origin: {len(w)} warning(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
