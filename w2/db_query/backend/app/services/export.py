"""Query result export service (CSV / JSON)."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class ExportFormat(str, Enum):
    """Supported export formats."""

    CSV = "csv"
    JSON = "json"


def _serialize_cell(value: Any) -> str:
    """Convert a cell value to a CSV-safe string."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def to_csv(
    columns: list[str],
    rows: list[dict[str, Any]],
) -> str:
    """
    Format query results as RFC 4180 CSV text.

    Args:
        columns: Ordered column names (header row)
        rows: Row dicts keyed by column name

    Returns:
        CSV string with header + data rows
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(columns)

    for row in rows:
        writer.writerow([_serialize_cell(row.get(col)) for col in columns])

    return buffer.getvalue()


def to_json(
    rows: list[dict[str, Any]],
    *,
    pretty: bool = True,
) -> str:
    """
    Format query results as a JSON array of row objects.

    Args:
        rows: Row dicts
        pretty: Whether to pretty-print with indentation

    Returns:
        JSON string
    """

    def default(obj: Any) -> Any:
        if isinstance(obj, datetime):
            return obj.isoformat()
        return str(obj)

    if pretty:
        return json.dumps(rows, ensure_ascii=False, indent=2, default=default)
    return json.dumps(rows, ensure_ascii=False, default=default)


def format_export(
    columns: list[str],
    rows: list[dict[str, Any]],
    export_format: ExportFormat | str,
) -> tuple[str, str, str]:
    """
    Format rows into the requested export payload.

    Args:
        columns: Column names
        rows: Result rows
        export_format: csv or json

    Returns:
        Tuple of (content, media_type, file_extension)
    """
    fmt = ExportFormat(export_format) if isinstance(export_format, str) else export_format

    if fmt == ExportFormat.CSV:
        return to_csv(columns, rows), "text/csv; charset=utf-8", "csv"

    if fmt == ExportFormat.JSON:
        return to_json(rows), "application/json; charset=utf-8", "json"

    raise ValueError(f"Unsupported export format: {export_format}")


def build_export_filename(database_name: str, extension: str) -> str:
    """Build a timestamped export filename."""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in database_name)
    return f"{safe_name}_{timestamp}.{extension}"
