#!/usr/bin/env python3
"""
Entry point for RhymeGuard Home — Self-Hosted Nursery-Rhyme-Free YouTube PWA.
"""

import argparse
import os
import signal
import sys

from app.network_info import get_network_urls
from app.server import create_server


def main() -> None:
    parser = argparse.ArgumentParser(
        description="RhymeGuard Home — Filtered YouTube PWA & Parental Dashboard"
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("HOST", "0.0.0.0"),
        help="Bind address (default: 0.0.0.0 for all home Wi-Fi devices)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8080")),
        help="Port to listen on (default: 8080)",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("RG_DB_PATH", os.path.join("data", "rhymeguard.db")),
        help="SQLite database path (default: data/rhymeguard.db)",
    )
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    static_dir = os.path.join(base_dir, "static")
    db_path = args.db if os.path.isabs(args.db) else os.path.join(base_dir, args.db)

    server = create_server(
        host=args.host,
        port=args.port,
        db_path=db_path,
        static_dir=static_dir,
    )

    net = get_network_urls(args.port)
    print("\n" + "=" * 62)
    print("  RhymeGuard Home is running!")
    print("=" * 62)
    print("  Open on phones & tablets (same Wi-Fi):")
    for u in net["urls"]:
        print(f"    -> {u}")
    print("\n  Default Parent PIN: 1234  (Change in Parent Dashboard -> Settings)")
    print("  Press Ctrl+C to stop.\n")

    def _shutdown(signum, _frame):
        print("\nShutting down RhymeGuard Home...")
        server.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
