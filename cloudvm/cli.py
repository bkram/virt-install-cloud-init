"""Shared plumbing for the command-line entry points."""

from __future__ import annotations

import sys
from collections.abc import Callable

from cloudvm import CloudVMError


def run(main: Callable[[], int | None]) -> int:
    """Call ``main`` and turn expected failures into an exit status.

    CloudVMError is a failure the user can act on, so it is printed without a
    traceback. Anything else is a bug and keeps its traceback.
    """
    try:
        return main() or 0
    except CloudVMError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
