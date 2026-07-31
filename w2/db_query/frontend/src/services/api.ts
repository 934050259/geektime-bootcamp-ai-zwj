/** Axios API client instance. */

import axios from "axios";
import type { ExportFormat } from "../utils/exportResults";

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000";

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    "Content-Type": "application/json",
  },
});

// Request interceptor
apiClient.interceptors.request.use(
  (config) => {
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

// Response interceptor
apiClient.interceptors.response.use(
  (response) => {
    return response;
  },
  (error) => {
    // Handle common errors
    if (error.response) {
      const message =
        error.response.data?.detail || error.response.data?.error || "An error occurred";
      console.error("API Error:", message);
    }
    return Promise.reject(error);
  }
);

/**
 * Execute SQL and download the result file from the server (one-shot export).
 * Useful when callers want query + export without holding rows in the UI.
 */
export async function exportQueryFromServer(
  databaseName: string,
  sql: string,
  format: ExportFormat
): Promise<{ filename: string; rowCount: number }> {
  const response = await apiClient.post(
    `/api/v1/dbs/${databaseName}/query/export`,
    { sql, format },
    { responseType: "blob" }
  );

  const disposition = response.headers["content-disposition"] as string | undefined;
  const match = disposition?.match(/filename="?([^"]+)"?/);
  const filename =
    match?.[1] ||
    `${databaseName}_${new Date().toISOString().slice(0, 19)}.${format}`;

  const rowCountHeader = response.headers["x-row-count"];
  const rowCount = rowCountHeader ? Number(rowCountHeader) : 0;

  const blob = new Blob([response.data], {
    type: format === "csv" ? "text/csv" : "application/json",
  });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  URL.revokeObjectURL(link.href);

  return { filename, rowCount };
}
