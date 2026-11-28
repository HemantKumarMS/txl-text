"""Compatibility entry point for the original TXL research harness."""

from txl_text import *  # noqa: F403
from txl_text import main


if __name__ == "__main__":
    raise SystemExit(main())
