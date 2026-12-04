import os
import uuid
from datetime import datetime, timezone
from typing import Any

import psycopg
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="Hercule Marketing Agency Scraper", version="1.0.0")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
API_TOKEN = os.environ.get("SCRAPER_API_TOKEN", "")
WORKER_TOKEN = os.environ.get("WORKER_TOKEN", "")
TARGET_LIST_ID = os.environ.get("INSTANTLY_LIST_ID", "b4704c64-52ae-49d6-9e2b-ee854845dd0e")


def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg.connect(DATABASE_URL, connect_timeout=10)


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scrape_jobs (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'queued',
                target_count INTEGER NOT NULL,
                target_list_id TEXT NOT NULL,
                cursor TEXT,
                query_index INTEGER NOT NULL DEFAULT 0,
                scraped_count INTEGER NOT NULL DEFAULT 0,
                qualified_count INTEGER NOT NULL DEFAULT 0,
                pushed_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                started_at TIMESTAMPTZ,
                finished_at TIMESTAMPTZ
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS scrape_jobs_claim_idx
            ON scrape_jobs(status, created_at)
        """)


@app.on_event("startup")
def startup():
    if DATABASE_URL:
        init_db()


class CreateJob(BaseModel):
    target_count: int = Field(default=10000, ge=100, le=10000)
    target_list_id: str = Field(default=TARGET_LIST_ID, min_length=10, max_length=100)


def require_token(value: str | None, expected: str, label: str):
    if not expected or value != f"Bearer {expected}":
        raise HTTPException(status_code=401, detail=f"Invalid {label} token")


def require_api(authorization: str | None):
    require_token(authorization, API_TOKEN, "API")


def require_worker(authorization: str | None):
    require_token(authorization, WORKER_TOKEN, "worker")


@app.get("/health")
def health():
    return {"ok": True, "service": "marketing-agency-scraper"}


@app.post("/jobs", status_code=202)
def create_job(payload: CreateJob, authorization: str | None = Header(default=None)):
    require_api(authorization)
    job_id = str(uuid.uuid4())
    with db() as conn:
        conn.execute(
            """INSERT INTO scrape_jobs (id, target_count, target_list_id)
               VALUES (%s, %s, %s)""",
            (job_id, payload.target_count, payload.target_list_id),
        )
    return {"job_id": job_id, "status": "queued", "target_count": payload.target_count}


@app.get("/jobs/{job_id}")
def get_job(job_id: str, authorization: str | None = Header(default=None)):
    require_api(authorization)
    with db() as conn:
        row = conn.execute(
            """SELECT id, status, target_count, target_list_id, scraped_count,
                      qualified_count, pushed_count, skipped_count, error_count,
                      last_error, created_at, updated_at, started_at, finished_at
               FROM scrape_jobs WHERE id = %s""",
            (job_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    keys = ["job_id", "status", "target_count", "target_list_id", "scraped_count",
            "qualified_count", "pushed_count", "skipped_count", "error_count",
            "last_error", "created_at", "updated_at", "started_at", "finished_at"]
    return dict(zip(keys, row))


@app.post("/internal/claim")
def claim_job(authorization: str | None = Header(default=None)):
    require_worker(authorization)
    with db() as conn:
        row = conn.execute("""
            SELECT id, target_count, target_list_id, cursor, query_index,
                   scraped_count, qualified_count, pushed_count, skipped_count
            FROM scrape_jobs
            WHERE status = 'queued'
               OR (status = 'running' AND updated_at < NOW() - INTERVAL '15 minutes')
            ORDER BY created_at
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        """).fetchone()
        if not row:
            return {"job": None}
        conn.execute("""
            UPDATE scrape_jobs SET status='running',
                started_at=COALESCE(started_at, NOW()), updated_at=NOW()
            WHERE id=%s
        """, (row[0],))
    keys = ["id", "target_count", "target_list_id", "cursor", "query_index",
            "scraped_count", "qualified_count", "pushed_count", "skipped_count"]
    return {"job": dict(zip(keys, row))}


@app.post("/internal/progress")
def update_progress(payload: dict[str, Any], authorization: str | None = Header(default=None)):
    require_worker(authorization)
    allowed = {
        "cursor": payload.get("cursor"),
        "query_index": payload.get("query_index"),
        "scraped_count": payload.get("scraped_count"),
        "qualified_count": payload.get("qualified_count"),
        "pushed_count": payload.get("pushed_count"),
        "skipped_count": payload.get("skipped_count"),
        "error_count": payload.get("error_count"),
        "last_error": payload.get("last_error"),
    }
    fields = [(k, v) for k, v in allowed.items() if k in payload]
    if not fields:
        return {"ok": True}
    assignments = ", ".join(f"{k} = %s" for k, _ in fields)
    values = [v for _, v in fields]
    with db() as conn:
        conn.execute(
            f"UPDATE scrape_jobs SET {assignments}, updated_at=NOW() WHERE id=%s",
            (*values, payload["job_id"]),
        )
    return {"ok": True}


@app.post("/internal/finish")
def finish_job(payload: dict[str, Any], authorization: str | None = Header(default=None)):
    require_worker(authorization)
    with db() as conn:
        conn.execute("""
            UPDATE scrape_jobs SET status=%s, last_error=%s,
                updated_at=NOW(), finished_at=NOW()
            WHERE id=%s
        """, (payload.get("status", "completed"), payload.get("last_error"), payload["job_id"]))
    return {"ok": True}
