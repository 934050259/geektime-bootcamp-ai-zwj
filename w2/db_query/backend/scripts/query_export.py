#!/usr/bin/env python3
"""CLI: execute a SELECT query and export results as CSV or JSON.

Supports two modes:
1. API mode (default) — calls the db_query backend export endpoint
2. Direct psql mode — for local PostgreSQL when the API is not running

Examples:
  # Via running FastAPI backend
  python scripts/query_export.py --db blog_small \\
    --sql "SELECT id, title FROM posts LIMIT 10" --format csv

  # Natural-language friendly wrapper used by Claude Code /query-export
  python scripts/query_export.py --db ecommerce_medium \\
    --sql "SELECT * FROM products LIMIT 20" --format json \\
    --output-dir ./exports
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, request


DEFAULT_API_BASE = "http://localhost:8000"


def build_filename(database: str, fmt: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in database)
    return f"{safe}_{stamp}.{fmt}"


def export_via_api(
    api_base: str,
    database: str,
    sql: str,
    fmt: str,
    output_dir: Path,
) -> Path:
    """POST /api/v1/dbs/{name}/query/export and save the file."""
    url = f"{api_base.rstrip('/')}/api/v1/dbs/{database}/query/export"
    payload = json.dumps({"sql": sql, "format": fmt}).encode("utf-8")
    req = request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with request.urlopen(req, timeout=60) as resp:
            content = resp.read()
            disposition = resp.headers.get("Content-Disposition", "")
            filename = build_filename(database, fmt)
            if "filename=" in disposition:
                filename = disposition.split("filename=")[-1].strip().strip('"')
            row_count = resp.headers.get("X-Row-Count", "?")
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"API error {exc.code}: {detail}") from exc
    except error.URLError as exc:
        raise SystemExit(
            f"Cannot reach API at {api_base}: {exc.reason}\n"
            "Start the backend with: cd w2/db_query/backend && "
            "uv run uvicorn app.main:app --reload"
        ) from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / filename
    out_path.write_bytes(content)
    print(f"Exported {row_count} rows → {out_path}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Execute SQL and export results as CSV or JSON",
    )
    parser.add_argument("--db", required=True, help="Database connection name")
    parser.add_argument("--sql", required=True, help="SELECT query to execute")
    parser.add_argument(
        "--format",
        choices=["csv", "json"],
        default="csv",
        help="Export format (default: csv)",
    )
    parser.add_argument(
        "--output-dir",
        default="exports",
        help="Directory to write the export file (default: exports)",
    )
    parser.add_argument(
        "--api-base",
        default=DEFAULT_API_BASE,
        help=f"db_query API base URL (default: {DEFAULT_API_BASE})",
    )
    args = parser.parse_args()

    export_via_api(
        api_base=args.api_base,
        database=args.db,
        sql=args.sql,
        fmt=args.format,
        output_dir=Path(args.output_dir),
    )


if __name__ == "__main__":
    main()
