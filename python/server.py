"""Public web server for on-demand LSU degree scraping."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from python.scraper import (
    DEFAULT_INDEX,
    CatalogFetcher,
    discover_programs,
    parse_course,
    parse_program,
)


logger = logging.getLogger("lsu-degreepath")
scrape_executor = ProcessPoolExecutor(max_workers=1)
SCHEMA_VERSION = 2


def fetch_program_index(index_url: str) -> list[dict[str, Any]]:
    """Fetch the LSU index outside Uvicorn's Windows event loop process."""
    with CatalogFetcher() as fetcher:
        return discover_programs(fetcher.get(index_url), index_url)


def fetch_program_plan(meta: dict[str, Any], catalog_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Scrape one plan and its course records in an isolated worker process."""
    with CatalogFetcher() as fetcher:
        program, course_ids = parse_program(fetcher.get(meta["url"]), meta, catalog_id)
        if not program["concentrations"]:
            raise ValueError("LSU did not publish a semester plan that DegreePath could read.")
        course_urls = {
            item["coid"]: item["url"]
            for concentration in program["concentrations"]
            for semester in concentration["semesters"]
            for item in semester["items"]
            if item.get("coid") and item.get("url")
        }
        course_urls.update(
            {
                alternative["coid"]: alternative["url"]
                for concentration in program["concentrations"]
                for semester in concentration["semesters"]
                for item in semester["items"]
                for alternative in item.get("alternatives", [])
                if alternative.get("coid") and alternative.get("url")
            }
        )
        course_urls.update(
            {
                component["coid"]: component["url"]
                for concentration in program["concentrations"]
                for semester in concentration["semesters"]
                for item in semester["items"]
                for alternative in item.get("alternatives", [])
                for component in alternative.get("components", [])
                if component.get("coid") and component.get("url")
            }
        )
        scraped_courses = {}
        for coid in sorted(course_ids):
            course = parse_course(fetcher.get(course_urls[coid]), course_urls[coid], coid)
            scraped_courses[course["code"]] = course
    return program, scraped_courses


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
DATA = ROOT / "data"
SEED_CATALOG_FILE = DIST / "catalog.json"
CATALOG_FILE = Path(os.getenv("CATALOG_DATA_FILE", str(DATA / "catalog.json")))
INDEX_FILE = DATA / "program-index.json"


class CatalogService:
    def __init__(self) -> None:
        self.index_url = os.getenv("LSU_CATALOG_URL", DEFAULT_INDEX)
        self.index_ttl = timedelta(hours=float(os.getenv("PROGRAM_INDEX_TTL_HOURS", "12")))
        self._programs: list[dict[str, Any]] | None = None
        self._lock = threading.RLock()

    @staticmethod
    def _read_json(path: Path, fallback: dict[str, Any]) -> dict[str, Any]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return fallback

    @staticmethod
    def _write_json(path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    def _cached_index_is_fresh(self) -> bool:
        if not INDEX_FILE.exists():
            return False
        modified = datetime.fromtimestamp(INDEX_FILE.stat().st_mtime, tz=timezone.utc)
        return datetime.now(timezone.utc) - modified < self.index_ttl

    def programs(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._programs is not None:
                return self._programs
            if self._cached_index_is_fresh():
                saved = self._read_json(INDEX_FILE, {"programs": []})
                if saved.get("programs"):
                    self._programs = saved["programs"]
                    return self._programs
            self._programs = scrape_executor.submit(fetch_program_index, self.index_url).result()
            self._write_json(
                INDEX_FILE,
                {"generatedAt": datetime.now(timezone.utc).isoformat(), "source": self.index_url, "programs": self._programs},
            )
            return self._programs

    def catalog(self) -> dict[str, Any]:
        seed = self._read_json(SEED_CATALOG_FILE, {})
        cached = self._read_json(CATALOG_FILE, {})
        if cached.get("schemaVersion") != SCHEMA_VERSION and seed:
            self._write_json(CATALOG_FILE, seed)
        return self._read_json(
            CATALOG_FILE,
            {
                "schemaVersion": SCHEMA_VERSION,
                "generatedAt": None,
                "catalog": {"id": "35", "source": self.index_url, "name": "LSU General Catalog"},
                "programs": [],
                "courses": {},
            },
        )

    def public_programs(self) -> list[dict[str, Any]]:
        cached_ids = {program["id"] for program in self.catalog().get("programs", [])}
        return [{**program, "cached": program["id"] in cached_ids} for program in self.programs()]

    def scrape_program(self, program_id: str) -> dict[str, Any]:
        # The client supplies only an ID from our LSU-derived index. It cannot
        # submit a URL, which keeps this endpoint from becoming an open proxy.
        with self._lock:
            catalog = self.catalog()
            existing = next((item for item in catalog.get("programs", []) if item["id"] == program_id), None)
            if existing:
                return {"program": existing, "courses": catalog.get("courses", {}), "cached": True}

            meta = next((item for item in self.programs() if item["id"] == program_id), None)
            if not meta:
                raise KeyError(program_id)

            catalog_id = catalog.get("catalog", {}).get("id", "35")
            program, scraped_courses = scrape_executor.submit(fetch_program_plan, meta, catalog_id).result()

            catalog["programs"] = [*catalog.get("programs", []), program]
            catalog.setdefault("courses", {}).update(scraped_courses)
            catalog["generatedAt"] = datetime.now(timezone.utc).isoformat()
            self._write_json(CATALOG_FILE, catalog)
            return {"program": program, "courses": scraped_courses, "cached": False}


service = CatalogService()
app = FastAPI(title="LSU DegreePath", version="1.0.0")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/programs")
async def list_programs() -> dict[str, Any]:
    try:
        programs = await asyncio.to_thread(service.public_programs)
        return {"programs": programs}
    except Exception as exc:
        logger.exception("Could not read LSU's program index")
        detail = str(exc).strip() or exc.__class__.__name__
        raise HTTPException(status_code=502, detail=f"Could not read LSU's program index: {detail}") from exc


@app.post("/api/programs/{program_id}/scrape")
async def scrape_selected_program(program_id: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(service.scrape_program, program_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That program is not in the current LSU catalog.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("LSU catalog import failed for program %s", program_id)
        detail = str(exc).strip() or exc.__class__.__name__
        raise HTTPException(status_code=502, detail=f"LSU catalog import failed: {detail}") from exc


@app.get("/")
def index() -> FileResponse:
    return FileResponse(DIST / "index.html")


@app.get("/catalog.json")
def catalog_data() -> FileResponse:
    service.catalog()
    return FileResponse(CATALOG_FILE, media_type="application/json", headers={"Cache-Control": "no-store"})


app.mount("/", StaticFiles(directory=DIST), name="static")
