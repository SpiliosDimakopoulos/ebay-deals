"""adapters/ - the outside world behind ports. get() is the one place that chooses a destination adapter; the eBay source is built by
cli.py (it needs the store connection for its call ledger)."""


def get(destination):
    if destination == "telegram":
        from adapters.telegram import TelegramDestination
        return TelegramDestination()
    raise ValueError(f"unknown destination {destination!r}")
