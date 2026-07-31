"""Unit tests for export service and export API endpoint."""

import pytest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from app.main import app
from app.database import get_session
from app.models.database import DatabaseConnection, ConnectionStatus
from app.models.schemas import QueryResult, QueryColumn
from app.services.export import (
    ExportFormat,
    to_csv,
    to_json,
    format_export,
    build_export_filename,
)
from app.services.sql_validator import SqlValidationError


class TestExportService:
    """Pure unit tests for CSV/JSON formatters."""

    def test_to_csv_basic(self):
        columns = ["id", "name"]
        rows = [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}]
        csv_text = to_csv(columns, rows)
        lines = csv_text.strip().split("\n")
        assert lines[0] == "id,name"
        assert lines[1] == "1,Alice"
        assert lines[2] == "2,Bob"

    def test_to_csv_escapes_special_chars(self):
        columns = ["note"]
        rows = [{"note": 'hello, "world"\nnext'}]
        csv_text = to_csv(columns, rows)
        assert '"hello, ""world""\nnext"' in csv_text

    def test_to_csv_null_becomes_empty(self):
        columns = ["id", "name"]
        rows = [{"id": 1, "name": None}]
        csv_text = to_csv(columns, rows)
        assert csv_text.strip().split("\n")[1] == "1,"

    def test_to_json_pretty(self):
        rows = [{"id": 1, "name": "Alice"}]
        text = to_json(rows)
        assert '"id": 1' in text
        assert '"name": "Alice"' in text

    def test_to_json_datetime(self):
        rows = [{"ts": datetime(2026, 7, 31, 12, 0, 0)}]
        text = to_json(rows, pretty=False)
        assert "2026-07-31T12:00:00" in text

    def test_format_export_csv(self):
        content, media, ext = format_export(
            ["id"], [{"id": 1}], ExportFormat.CSV
        )
        assert ext == "csv"
        assert "text/csv" in media
        assert content.startswith("id\n")

    def test_format_export_json(self):
        content, media, ext = format_export(
            ["id"], [{"id": 1}], "json"
        )
        assert ext == "json"
        assert "application/json" in media
        assert '"id"' in content

    def test_build_export_filename(self):
        name = build_export_filename("blog_small", "csv")
        assert name.startswith("blog_small_")
        assert name.endswith(".csv")


@pytest.fixture
def test_session():
    engine = create_engine(
        "sqlite:///file:test_export_db?mode=memory&cache=shared&uri=true",
        connect_args={"check_same_thread": False, "uri": True},
    )
    SQLModel.metadata.create_all(engine)
    session = Session(engine, expire_on_commit=False)
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def client(test_session):
    def get_test_session():
        return test_session

    app.dependency_overrides[get_session] = get_test_session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def sample_connection(test_session):
    conn = DatabaseConnection(
        name="test_db",
        url="postgresql://user:pass@localhost/testdb",
        description="Test database",
        status=ConnectionStatus.ACTIVE,
        last_connected_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    test_session.add(conn)
    test_session.commit()
    test_session.refresh(conn)
    return conn


class TestExportApiEndpoint:
    """API tests for POST /api/v1/dbs/{name}/query/export."""

    @patch("app.api.v1.queries.execute_query_with_service", new_callable=AsyncMock)
    def test_export_csv_success(self, mock_execute, client, sample_connection):
        mock_execute.return_value = QueryResult(
            columns=[
                QueryColumn(name="id", dataType="integer"),
                QueryColumn(name="name", dataType="text"),
            ],
            rows=[{"id": 1, "name": "Alice"}],
            rowCount=1,
            executionTimeMs=12,
            sql="SELECT id, name FROM users",
        )

        response = client.post(
            "/api/v1/dbs/test_db/query/export",
            json={"sql": "SELECT id, name FROM users", "format": "csv"},
        )

        assert response.status_code == 200
        assert "text/csv" in response.headers["content-type"]
        assert "attachment" in response.headers["content-disposition"]
        assert response.headers["x-row-count"] == "1"
        assert response.headers["x-export-format"] == "csv"
        body = response.content.decode("utf-8")
        assert "id,name" in body
        assert "1,Alice" in body

    @patch("app.api.v1.queries.execute_query_with_service", new_callable=AsyncMock)
    def test_export_json_success(self, mock_execute, client, sample_connection):
        mock_execute.return_value = QueryResult(
            columns=[QueryColumn(name="id", dataType="integer")],
            rows=[{"id": 42}],
            rowCount=1,
            executionTimeMs=5,
            sql="SELECT id FROM users",
        )

        response = client.post(
            "/api/v1/dbs/test_db/query/export",
            json={"sql": "SELECT id FROM users", "format": "json"},
        )

        assert response.status_code == 200
        assert "application/json" in response.headers["content-type"]
        assert response.headers["x-export-format"] == "json"
        data = response.json()
        assert data == [{"id": 42}]

    def test_export_database_not_found(self, client):
        response = client.post(
            "/api/v1/dbs/missing/query/export",
            json={"sql": "SELECT 1", "format": "csv"},
        )
        assert response.status_code == 404

    @patch("app.api.v1.queries.execute_query_with_service", new_callable=AsyncMock)
    def test_export_validation_error(self, mock_execute, client, sample_connection):
        mock_execute.side_effect = SqlValidationError("Only SELECT queries are allowed")

        response = client.post(
            "/api/v1/dbs/test_db/query/export",
            json={"sql": "DELETE FROM users", "format": "csv"},
        )

        assert response.status_code == 400
        assert "Only SELECT" in response.json()["detail"]

    def test_export_invalid_format(self, client, sample_connection):
        response = client.post(
            "/api/v1/dbs/test_db/query/export",
            json={"sql": "SELECT 1", "format": "xlsx"},
        )
        assert response.status_code == 422
