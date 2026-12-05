import os
import uuid
import re
import difflib
from typing import Any
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import psycopg
from psycopg.types.json import Jsonb

app = FastAPI(title="Hercule France Lead Scraper", version="2.0.0")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
API_TOKEN = os.environ.get("SCRAPER_API_TOKEN", "")
WORKER_TOKEN = os.environ.get("WORKER_TOKEN", "")
TARGET_LIST_ID = os.environ.get("INSTANTLY_LIST_ID", "b4704c64-52ae-49d6-9e2b-ee854845dd0e")

# Keyword expansion is intentionally transparent/editable in the UI.
NICHE_KEYWORDS = {
    "agence marketing": [
        "agence marketing", "agence marketing digital", "agence de marketing digital",
        "agence webmarketing", "agence acquisition digitale", "agence growth marketing",
        "agence publicité digitale", "agence communication digitale",
        "agence stratégie digitale", "agence inbound marketing",
        "agence performance marketing", "agence génération de leads",
        "agence marketing automation", "agence social media",
    ],
    "agence web": [
        "agence web", "agence création site internet", "agence développement web",
        "agence digitale", "agence création site e-commerce", "studio web",
        "agence UX UI", "agence refonte site internet",
    ],
    "agence seo": [
        "agence SEO", "agence référencement naturel", "consultant SEO",
        "agence référencement Google", "agence référencement local",
        "agence netlinking", "agence contenu SEO",
    ],
    "agence google ads": [
        "agence Google Ads", "agence SEA", "agence publicité Google",
        "agence acquisition payante", "agence PPC", "consultant Google Ads",
    ],
    "agence social media": [
        "agence social media", "agence réseaux sociaux", "agence community management",
        "agence influence marketing", "agence social ads", "agence Meta Ads",
    ],
    "agence communication": [
        "agence communication", "agence communication digitale", "agence publicité",
        "agence branding", "agence conseil communication", "agence création",
    ],
    "agence vidéo": [
        "agence production vidéo", "société production audiovisuelle",
        "agence vidéo corporate", "studio vidéo", "agence motion design",
    ],
    "agence branding": [
        "agence branding", "agence identité visuelle", "agence design graphique",
        "agence brand content", "studio branding",
    ],
}

def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg.connect(DATABASE_URL, connect_timeout=10)

def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scrape_jobs (
                id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'queued',
                target_count INTEGER NOT NULL, target_list_id TEXT NOT NULL,
                cursor TEXT, query_index INTEGER NOT NULL DEFAULT 0,
                search_queries JSONB NOT NULL DEFAULT '[]'::jsonb,
                niche TEXT NOT NULL DEFAULT 'custom',
                geo_scope TEXT NOT NULL DEFAULT 'FR',
                scraped_count INTEGER NOT NULL DEFAULT 0,
                qualified_count INTEGER NOT NULL DEFAULT 0,
                pushed_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ
            )
        """)
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS search_queries JSONB NOT NULL DEFAULT '[]'::jsonb")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS niche TEXT NOT NULL DEFAULT 'custom'")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS geo_scope TEXT NOT NULL DEFAULT 'FR'")
        conn.execute("CREATE INDEX IF NOT EXISTS scrape_jobs_claim_idx ON scrape_jobs(status, created_at)")

@app.on_event("startup")
def startup():
    if DATABASE_URL:
        init_db()

class OptimizeRequest(BaseModel):
    niche: str = Field(min_length=2, max_length=100)

class CreateJob(BaseModel):
    target_count: int = Field(default=10000, ge=100, le=10000)
    target_list_id: str = Field(default=TARGET_LIST_ID, min_length=10, max_length=100)
    niche: str = Field(default="agence marketing", min_length=2, max_length=100)
    search_queries: list[str] = Field(min_length=1, max_length=40)
    geo_scope: str = Field(default="FR", pattern="^FR$")

def require_token(value: str | None, expected: str, label: str):
    if not expected or value != f"Bearer {expected}":
        raise HTTPException(status_code=401, detail=f"Invalid {label} token")

def require_api(authorization: str | None):
    require_token(authorization, API_TOKEN, "API")

def require_worker(authorization: str | None):
    require_token(authorization, WORKER_TOKEN, "worker")

def optimize_keywords(niche: str) -> list[str]:
    raw = re.sub(r"\\s+", " ", niche.strip().lower())
    # Match common wording variants while preserving custom niches.
    aliases = {
        "marketing": "agence marketing", "agence marketing digital": "agence marketing",
        "agence de marketing": "agence marketing", "agence marketing digitale": "agence marketing",
        "agence marketting": "agence marketing", "agence marketig": "agence marketing",
        "agence markting": "agence marketing", "agence marketing digitial": "agence marketing",
        "agence seo": "agence seo", "référencement naturel": "agence seo",
        "agence sea": "agence google ads", "google ads": "agence google ads",
        "agence réseaux sociaux": "agence social media",
        "agence de communication": "agence communication",
    }
    key = aliases.get(raw, raw)
    if key not in NICHE_KEYWORDS:
        match = difflib.get_close_matches(key, list(NICHE_KEYWORDS), n=1, cutoff=0.78)
        if match:
            key = match[0]
    if key in NICHE_KEYWORDS:
        return NICHE_KEYWORDS[key]
    cleaned = niche.strip()
    variants = [cleaned, cleaned.lower()]
    if not cleaned.lower().startswith("agence "):
        variants.append("agence " + cleaned)
    variants += [
        cleaned + " en France",
        "entreprise spécialisée " + cleaned,
        "société " + cleaned,
    ]
    # Stable, de-duplicated list; the user's seed stays first.
    return list(dict.fromkeys(x.strip() for x in variants if x.strip()))[:12]

@app.get("/")
def index():
    return FileResponse("static/index.html")

@app.get("/health")
def health():
    return {"ok": True, "service": "marketing-agency-scraper"}

@app.post("/optimize")
def optimize(payload: OptimizeRequest):
    return {"niche": payload.niche.strip(), "search_queries": optimize_keywords(payload.niche)}

@app.post("/jobs", status_code=202)
def create_job(payload: CreateJob, authorization: str | None = Header(default=None)):
    require_api(authorization)
    job_id = str(uuid.uuid4())
    queries = list(dict.fromkeys(q.strip() for q in payload.search_queries if q.strip()))
    if not queries:
        raise HTTPException(status_code=422, detail="At least one search keyword is required")
    with db() as conn:
        conn.execute(
            """INSERT INTO scrape_jobs
               (id, target_count, target_list_id, search_queries, niche, geo_scope)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (job_id, payload.target_count, payload.target_list_id, Jsonb(queries), payload.niche, payload.geo_scope),
        )
    return {"job_id": job_id, "status": "queued", "target_count": payload.target_count,
            "search_queries": queries, "geo_scope": payload.geo_scope}

@app.get("/jobs/{job_id}")
def get_job(job_id: str, authorization: str | None = Header(default=None)):
    require_api(authorization)
    with db() as conn:
        row = conn.execute(
            """SELECT id, status, target_count, target_list_id, scraped_count,
                      qualified_count, pushed_count, skipped_count, error_count,
                      last_error, created_at, updated_at, started_at, finished_at,
                      niche, geo_scope, search_queries
               FROM scrape_jobs WHERE id = %s""", (job_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    keys = ["job_id", "status", "target_count", "target_list_id", "scraped_count",
            "qualified_count", "pushed_count", "skipped_count", "error_count",
            "last_error", "created_at", "updated_at", "started_at", "finished_at",
            "niche", "geo_scope", "search_queries"]
    return dict(zip(keys, row))

@app.post("/internal/claim")
def claim_job(authorization: str | None = Header(default=None)):
    require_worker(authorization)
    with db() as conn:
        row = conn.execute("""
            SELECT id, target_count, target_list_id, cursor, query_index,
                   scraped_count, qualified_count, pushed_count, skipped_count,
                   search_queries, niche, geo_scope
            FROM scrape_jobs
            WHERE status = 'queued'
               OR (status = 'running' AND updated_at < NOW() - INTERVAL '15 minutes')
            ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1
        """).fetchone()
        if not row:
            return {"job": None}
        conn.execute("""UPDATE scrape_jobs SET status='running',
            started_at=COALESCE(started_at, NOW()), updated_at=NOW() WHERE id=%s""", (row[0],))
    keys = ["id", "target_count", "target_list_id", "cursor", "query_index",
            "scraped_count", "qualified_count", "pushed_count", "skipped_count",
            "search_queries", "niche", "geo_scope"]
    return {"job": dict(zip(keys, row))}

@app.post("/internal/progress")
def update_progress(payload: dict[str, Any], authorization: str | None = Header(default=None)):
    require_worker(authorization)
    allowed = {k: payload[k] for k in (
        "cursor", "query_index", "scraped_count", "qualified_count",
        "pushed_count", "skipped_count", "error_count", "last_error"
    ) if k in payload}
    if not allowed:
        return {"ok": True}
    assignments = ", ".join(f"{k} = %s" for k in allowed)
    with db() as conn:
        conn.execute(f"UPDATE scrape_jobs SET {assignments}, updated_at=NOW() WHERE id=%s",
                     (*allowed.values(), payload["job_id"]))
    return {"ok": True}

@app.post("/internal/finish")
def finish_job(payload: dict[str, Any], authorization: str | None = Header(default=None)):
    require_worker(authorization)
    with db() as conn:
        conn.execute("""UPDATE scrape_jobs SET status=%s, last_error=%s,
            updated_at=NOW(), finished_at=NOW() WHERE id=%s""",
            (payload.get("status", "completed"), payload.get("last_error"), payload["job_id"]))
    return {"ok": True}
