"""tools/core_seal.py - the frozen zone of the program and the seal that says "these exact files were checked".

    python tools/core_seal.py status                              read-only: which core files differ from the seal
    python tools/core_seal.py write --i-reviewed-the-changes      the OWNER seals the current files after a hand edit

`core_seal.json` (project root): {"version", "sealed_at", "sealed_by", "files": {relative path: sha256}}. The hash is of the bytes as
they are on disk (no line-ending or encoding normalisation). The gatekeeper asks `check(root)` before every irreversible action:
seal missing / unreadable / a core file changed, missing or not listed -> nothing is sent (generating and preparing still work).
The list of core files is project.CORE_FILES - extensions, docs and tests are deliberately NOT core.

Who writes the seal: `tools/deploy.py --apply` as its LAST step (after the installed program imported and its quick tests passed;
--rollback puts the previous seal back with the files), and the owner by hand with the `write` command.
AN ASSISTANT MUST NOT RUN `write` (and must not edit core_seal.json): sealing is the statement "a human or the deploy checks accepted
this code". An assistant that edits a core file and seals it itself has removed the check. The permission block denies it.

What this is and is not: a guard against ACCIDENT - a half-finished or mistaken edit of a core file in the live folder cannot reach
the outside world. It is not a defence against someone who wants to get past it: whoever can edit the core can edit the seal, and there
is deliberately no signature or secret here that would pretend otherwise.
"""
import hashlib
import json
import os
import sys
import time

import common

VERSION = 1
SEAL_NAME = "core_seal.json"
HOW_TO_FIX = ("Nothing is sent until the seal matches again: install the checked version with tools/deploy.py --apply, or after a hand "
              "edit that YOU reviewed: python tools/core_seal.py write --i-reviewed-the-changes")


def core_files():
    return [rel for rel, _why in common.project().CORE_FILES]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def current(root):
    """{relative path: sha256, or None when the file is missing / unreadable}."""
    out = {}
    for rel in core_files():
        try:
            out[rel] = _sha256(os.path.join(root, *rel.split("/")))
        except OSError:
            out[rel] = None
    return out


def read_seal(root):
    """(seal dict, None) or (None, why it cannot be used)."""
    path = os.path.join(root, SEAL_NAME)
    if not os.path.isfile(path):
        return None, f"{SEAL_NAME} is missing"
    try:
        with open(path, encoding="utf-8") as f:
            seal = json.load(f)
    except (OSError, ValueError) as e:
        return None, f"{SEAL_NAME} cannot be read ({type(e).__name__}: {e})"
    files = seal.get("files") if isinstance(seal, dict) else None
    if not isinstance(files, dict) or not files or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
        return None, f"{SEAL_NAME} has no usable file list"
    if seal.get("version") != VERSION:
        return None, f"{SEAL_NAME} has version {seal.get('version')!r}, expected {VERSION}"
    return seal, None


def differences(root, seal=None):
    """[(relative path, "changed" | "missing" | "not sealed" | "no longer core")] against `seal` (default: the one on disk)."""
    if seal is None:
        seal, _ = read_seal(root)
    sealed = (seal or {}).get("files", {})
    now = current(root)
    out = []
    for rel, digest in now.items():
        if digest is None:
            out.append((rel, "missing"))
        elif rel not in sealed:
            out.append((rel, "not sealed"))
        elif sealed[rel] != digest:
            out.append((rel, "changed"))
    return out + [(rel, "no longer core") for rel in sorted(sealed) if rel not in now]


def check(root):
    """(True, "") when every core file equals the seal; otherwise (False, one text naming the files and the way out). Never raises.
    A broken check is a failed check (fail closed)."""
    try:
        seal, why = read_seal(root)
        if seal is None:
            return False, f"the core seal cannot be used: {why}. {HOW_TO_FIX}"
        diff = differences(root, seal)
        if not diff:
            return True, ""
        return False, (f"core files differ from {SEAL_NAME} (sealed {seal.get('sealed_at', '?')}): "
                       + ", ".join(f"{rel} ({state})" for rel, state in diff) + f". {HOW_TO_FIX}")
    except Exception as e:
        return False, f"the core seal check itself failed ({type(e).__name__}: {e}). {HOW_TO_FIX}"


def write(root, sealed_by):
    """Writes core_seal.json for the files as they are now (atomically) and returns the seal. Raises when a core file is missing.
    Callers: tools/deploy.py and the `write` command below - nobody else."""
    files = current(root)
    missing = [rel for rel, digest in files.items() if digest is None]
    if missing:
        raise FileNotFoundError("core file(s) missing, nothing sealed: " + ", ".join(missing))
    seal = {"version": VERSION, "sealed_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "sealed_by": str(sealed_by), "files": dict(sorted(files.items()))}
    path = os.path.join(root, SEAL_NAME)
    tmp = path + f".tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(seal, f, indent=1)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return seal


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    root = common.CODE
    cmd = argv[0] if argv else "status"
    if cmd == "status" and len(argv) <= 1:
        seal, why = read_seal(root)
        diff = dict(differences(root, seal))
        print(f"seal: {'NOT USABLE - ' + why if seal is None else seal.get('sealed_at')}")
        for rel, reason in common.project().CORE_FILES:
            print(f"  {diff.get(rel, 'ok'):12} {rel}   [{reason}]")
        ok = check(root)[0]
        print("RESULT: sealed - actions are allowed" if ok else "RESULT: NOT sealed - actions are refused, preparing still works")
        return 0 if ok else 1
    if cmd == "write":
        if argv[1:] != ["--i-reviewed-the-changes"]:
            print("Sealing is the statement that YOU looked at the changes of the core files.\n    python tools/core_seal.py write --i-reviewed-the-changes\nNothing was written.")
            return 2
        import locks
        live, why = locks.production_live()                  # the DATA root (run_logs/live), which can differ from the code folder
        if live:
            print(f"REFUSED: a run is live ({why}) - it reads these files. Nothing was written.")
            return 1
        try:
            seal = write(root, "manual (owner)")
        except Exception as e:
            print(f"REFUSED: {e}")
            return 1
        print(f"Sealed {len(seal['files'])} core files at {seal['sealed_at']}.")
        return 0
    print(__doc__.split("\n\n")[0])
    return 2


if __name__ == "__main__":
    sys.exit(main())
