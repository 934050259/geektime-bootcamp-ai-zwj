/** Client-side query result export helpers (CSV / JSON). */

import type { QueryResult } from "../types/query";

export type ExportFormat = "csv" | "json";

const LARGE_EXPORT_THRESHOLD = 10000;

export function isLargeExport(rowCount: number): boolean {
  return rowCount > LARGE_EXPORT_THRESHOLD;
}

function serializeCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function escapeCsvCell(value: unknown): string {
  const stringValue = serializeCell(value);
  if (
    stringValue.includes(",") ||
    stringValue.includes('"') ||
    stringValue.includes("\n")
  ) {
    return `"${stringValue.replace(/"/g, '""')}"`;
  }
  return stringValue;
}

export function formatAsCsv(result: QueryResult): string {
  const headers = result.columns.map((col) => col.name);
  const lines = [headers.join(",")];

  for (const row of result.rows) {
    lines.push(headers.map((header) => escapeCsvCell(row[header])).join(","));
  }

  return lines.join("\n");
}

export function formatAsJson(result: QueryResult): string {
  return JSON.stringify(result.rows, null, 2);
}

export function buildExportFilename(
  databaseName: string,
  format: ExportFormat
): string {
  const timestamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, -5);
  const safeName = databaseName.replace(/[^a-zA-Z0-9-_]/g, "_");
  return `${safeName}_${timestamp}.${format}`;
}

function triggerDownload(
  content: string,
  filename: string,
  mimeType: string
): void {
  const blob = new Blob([content], { type: mimeType });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  URL.revokeObjectURL(link.href);
}

/**
 * Download query results as CSV or JSON from in-memory QueryResult.
 * Returns the number of exported rows.
 */
export function downloadQueryResult(
  result: QueryResult,
  format: ExportFormat,
  databaseName: string
): number {
  if (result.rows.length === 0) {
    throw new Error("No data to export");
  }

  const filename = buildExportFilename(databaseName, format);

  if (format === "csv") {
    triggerDownload(formatAsCsv(result), filename, "text/csv;charset=utf-8;");
  } else {
    triggerDownload(
      formatAsJson(result),
      filename,
      "application/json;charset=utf-8;"
    );
  }

  return result.rowCount;
}
