"""Container entry point. LAKE_SERVE selects the service: agent (default) or mcp."""

from __future__ import annotations

import os
import sys


def main() -> None:
    serve = os.environ.get("LAKE_SERVE", "agent").strip().lower()
    if serve == "agent":
        from ask_the_lake.runtime import main as run
    elif serve == "mcp":
        from ask_the_lake.mcp_server import main as run
    else:
        sys.exit(f"LAKE_SERVE must be 'agent' or 'mcp', got '{serve}'")
    run()


if __name__ == "__main__":
    main()
