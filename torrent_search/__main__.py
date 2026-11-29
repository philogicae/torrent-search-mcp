import argparse
import logging
import sys
from os import getenv
from typing import Any, cast

import uvicorn


def _run_mcp(transport: str, host: str, port: int) -> None:
    """Import FastMCP only when an MCP transport is actually started."""
    token = getenv("TORRENT_SEARCH_MCP_TOKEN", "")
    if transport != "stdio" and token and len(token) < 32:
        raise SystemExit("TORRENT_SEARCH_MCP_TOKEN must contain at least 32 characters")
    from .mcp_server import mcp

    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        if not token and host not in {"127.0.0.1", "localhost", "::1"}:
            logging.getLogger(__name__).warning(
                "MCP HTTP/SSE is unauthenticated; set TORRENT_SEARCH_MCP_TOKEN for exposed deployments."
            )
        mcp.run(transport=cast(Any, transport), host=host, port=port)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Torrent Search Server.")
    parser.add_argument(
        "--mode",
        type=str,
        choices=["cli", "stdio", "http", "sse", "streamable-http", "api"],
        default="stdio",
        help="Mode to run in. Default: stdio.",
    )
    parser.add_argument(
        "--host", type=str, default="0.0.0.0", help="Host to bind the server to."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to bind the server to. Default: 8000.",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload for development.",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Development mode: hot reload on file changes (implies --reload).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of worker processes to use for the API server.",
    )
    parser.add_argument(
        "query",
        nargs="?",
        default=None,
        help="Search query (used with --mode cli).",
    )

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    # HTTP client INFO logs every outbound URL (including search queries);
    # keep warnings only so normal runs stay quiet and queries stay out of logs.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)

    if args.mode == "cli":
        from asyncio import run

        from .wrapper import TorrentSearchApi

        run(TorrentSearchApi().cli(args.query))
    elif args.mode == "api":
        if args.workers != 1:
            parser.error("the custom Telegram auth store requires --workers 1")
        print(f"Starting API server on {args.host}:{args.port}", file=sys.stderr)
        uvicorn.run(
            "torrent_search.api_server:app",
            host=args.host,
            port=args.port,
            reload=args.reload or args.dev,
            workers=args.workers,
        )
    else:
        print(f"Starting MCP server on {args.host}:{args.port}", file=sys.stderr)
        _run_mcp(args.mode, args.host, args.port)


if __name__ == "__main__":  # pragma: no cover - module entry guard
    main()
