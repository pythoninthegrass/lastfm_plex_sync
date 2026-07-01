import argparse


def sync_args(**kwargs) -> argparse.Namespace:
    """Build an argparse.Namespace for cmd_sync with sensible defaults."""
    defaults = {"direction": "both", "apply": False, "no_cache": True, "verbose": False}
    return argparse.Namespace(**{**defaults, **kwargs})
