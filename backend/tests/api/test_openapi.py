import json
import subprocess
import sys
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker

from competitorpulse.api.app import create_app
from competitorpulse.config import Settings

BACKEND = Path(__file__).resolve().parents[2]


def test_committed_openapi_matches_the_app() -> None:
    settings = Settings(database_url="postgresql+psycopg://unused@localhost/unused")
    app = create_app(async_sessionmaker(), settings)

    committed = json.loads((BACKEND / "openapi.json").read_text())

    assert committed == app.openapi()


def test_export_needs_no_database_or_environment() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "competitorpulse.api.export_openapi"],
        capture_output=True,
        text=True,
        check=True,
        env={},
        cwd=BACKEND,
    )

    assert result.stdout == (BACKEND / "openapi.json").read_text()


def test_schema_keeps_the_contract_names() -> None:
    schema = json.loads((BACKEND / "openapi.json").read_text())

    names = set(schema["components"]["schemas"])
    assert {
        "CompetitorIn",
        "CompetitorOut",
        "FieldChangeOut",
        "SnapshotOut",
        "StatusOut",
        "HealthOut",
    } <= names
    operations = {
        operation["operationId"] for path in schema["paths"].values() for operation in path.values()
    }
    assert operations == {
        "listCompetitors",
        "addCompetitor",
        "removeCompetitor",
        "listSnapshots",
        "getStatus",
        "getHealth",
    }
