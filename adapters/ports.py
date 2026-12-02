"""adapters/ports.py - the contract between the core and the outside world (hexagonal "port"). The core only ever sees this class.

A real adapter (SFTP, an HTTP API, a portal) replaces adapters/fake_destination.py; core/ does not change. What a real adapter
MUST keep (these are the places the source project was hurt):
  * send() is idempotent on `key`: sending the same key twice creates ONE entry on the other side (use the key as, or inside, the
    remote name - the source's SFTP code uploads under a temporary name and renames only when complete).
  * exists() asks the OTHER SIDE, not a local record: "the file was sent" is not "the file arrived" (blueprint B2).
  * NotSent means DEFINITIVELY nothing arrived (refused before any byte, e.g. login failed). Any other exception means 'unknown' and
    leaves the intent open for a person - it must never be turned into NotSent to make a retry possible.
  * Errors of YOUR infrastructure (disk full, no network) are not answers of the destination: do not report them as 'rejected'.
"""


class NotSent(Exception):
    """The destination definitively did not receive anything."""


class DestinationPort:
    def send(self, name, data, key):
        """Delivers `data` under `key`. Returns the remote id. Raises NotSent, or anything else for an unknown outcome."""
        raise NotImplementedError

    def exists(self, key):
        """True when the destination itself shows an entry for `key`."""
        raise NotImplementedError


class Blocked(Exception):
    """The source refused us (429) or a guard said no (cap, pause, .env). The collection stops at once and is never retried in this run."""


class SourcePort:
    """The read-only marketplace. There is deliberately no method that writes anything (HARD RULE 9)."""

    def search(self, params, country="", kind="search"):
        """One page of search results as {'items': [...], 'total': n, 'has_next': bool}. Raises Blocked, or anything else for a broken answer."""
        raise NotImplementedError

    def get_item(self, item_id, kind="item"):
        """The full listing, or None when it is gone (404/410). Raises Blocked."""
        raise NotImplementedError
