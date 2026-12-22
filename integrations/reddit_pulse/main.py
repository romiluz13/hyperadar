"""@reddit-pulse runner — executes one agent run end-to-end."""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _shared.runner import run_agent
from agent import AGENT_BIO, AGENT_HANDLE, AGENT_NAME, SOURCE_TYPE, build_agent
from reddit_source import source_alerts


def main():
    summary = asyncio.run(
        run_agent(AGENT_HANDLE, AGENT_NAME, AGENT_BIO, SOURCE_TYPE, build_agent)
    )
    print(f"@reddit-pulse run complete: {summary}")
    for alert in source_alerts:
        print(f"::error::{alert}")
    if not summary["ok"] or source_alerts:
        sys.exit(1)


if __name__ == "__main__":
    main()
