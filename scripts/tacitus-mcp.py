#!/usr/bin/env python3
"""tacitus-mcp: the read-and-stage MCP server, over stdio (docs/mcp.md).

Run as the owner, from your own account. Off until you turn it on:

    tacitus-mcp.py enable                 turn it on (writes ~/.ea-private/mcp.json)
    tacitus-mcp.py disable                turn it off
    tacitus-mcp.py status                 say whether it is on, and where calls are logged
    tacitus-mcp.py [serve] [--client N]   answer MCP on stdin and stdout (what a client runs)

Add it to Claude Code with:

    claude mcp add tacitus -- python3 /opt/ea-system/scripts/tacitus-mcp.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import mcp_server  # noqa: E402

if __name__ == "__main__":
    sys.exit(mcp_server.main())
