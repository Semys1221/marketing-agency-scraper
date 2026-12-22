import os
import uuid
import re
import difflib
from datetime import timedelta
import base64
import hashlib
import requests
from cryptography.fernet import Fernet
from typing import Any
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pathlib import Path
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import psycopg
from psycopg.types.json import Jsonb

app = FastAPI(title="Hercule France Lead Scraper", version="2.0.0")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
API_TOKEN = os.environ.get("SCRAPER_API_TOKEN", "")
WORKER_TOKEN = os.environ.get("WORKER_TOKEN", "")
TARGET_LIST_ID = os.environ.get("INSTANTLY_LIST_ID", "b4704c64-52ae-49d6-9e2b-ee854845dd0e")
BUILTIN_NICHES = ("paramedical", "coach")
MAX_ACTIVE_JOBS = int(os.environ.get("MAX_ACTIVE_JOBS", "3"))
INSTANTLY_API_URL = "https://api.instantly.ai/api/v2"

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
        # Idempotent upgrades for older scrape_jobs schemas. Never drop columns or rows.
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'queued'")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS target_count INTEGER NOT NULL DEFAULT 10000")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS target_list_id TEXT NOT NULL DEFAULT ''")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS cursor TEXT")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS query_index INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS search_queries JSONB NOT NULL DEFAULT '[]'::jsonb")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS niche TEXT NOT NULL DEFAULT 'custom'")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS geo_scope TEXT NOT NULL DEFAULT 'FR'")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS scraped_count INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS qualified_count INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS pushed_count INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS skipped_count INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS error_count INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS last_error TEXT")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS engine TEXT NOT NULL DEFAULT 'v1'")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS campaign_id TEXT")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS max_queries INTEGER NOT NULL DEFAULT 100")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS queries_done INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE scrape_jobs ADD COLUMN IF NOT EXISTS lane TEXT NOT NULL DEFAULT 'praticiens'")
        conn.execute("""CREATE TABLE IF NOT EXISTS scrape_batches (
                ts TIMESTAMPTZ NOT NULL DEFAULT NOW(), job_id TEXT NOT NULL, queries INTEGER NOT NULL,
                places INTEGER NOT NULL, emails INTEGER NOT NULL, pushed INTEGER NOT NULL)""")
        conn.execute("CREATE INDEX IF NOT EXISTS scrape_jobs_claim_idx ON scrape_jobs(status, created_at)")
        conn.execute("""CREATE TABLE IF NOT EXISTS scraper_settings (
            setting_key TEXT PRIMARY KEY, encrypted_value TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )""")

@app.on_event("startup")
def startup():
    if DATABASE_URL:
        init_db()

class OptimizeRequest(BaseModel):
    niche: str = Field(min_length=2, max_length=100)

class CreateJob(BaseModel):
    target_count: int = Field(default=10000, ge=100, le=10000)
    target_list_id: str = Field(default="", max_length=100)
    campaign_id: str | None = Field(default=None, min_length=10, max_length=100)
    max_queries: int = Field(default=100, ge=1, le=10000)  # hard Outscraper budget (~0.16 $/query)
    niche: str = Field(default="agence marketing", min_length=2, max_length=100)
    search_queries: list[str] = Field(default_factory=list, max_length=40)
    geo_scope: str = Field(default="France", min_length=2, max_length=150)

def settings_cipher():
    if not API_TOKEN:
        raise HTTPException(status_code=500, detail="SCRAPER_API_TOKEN is not configured")
    key = base64.urlsafe_b64encode(hashlib.sha256(API_TOKEN.encode()).digest())
    return Fernet(key)

def get_secret(conn, key: str, fallback: str = ""):
    row = conn.execute("SELECT encrypted_value FROM scraper_settings WHERE setting_key=%s", (key,)).fetchone()
    if row:
        try: return settings_cipher().decrypt(row[0].encode()).decode()
        except Exception: raise HTTPException(status_code=500, detail="Stored credentials cannot be decrypted")
    return fallback

def set_secret(conn, key: str, value: str):
    encrypted = settings_cipher().encrypt(value.encode()).decode()
    conn.execute("""INSERT INTO scraper_settings(setting_key, encrypted_value)
        VALUES (%s,%s) ON CONFLICT(setting_key) DO UPDATE
        SET encrypted_value=EXCLUDED.encrypted_value, updated_at=NOW()""", (key, encrypted))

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
    return FileResponse(Path(__file__).resolve().parent / "static" / "index.html")

@app.get("/health")
def health():
    return {"ok": True, "service": "marketing-agency-scraper"}

@app.get("/dashboard")
def dashboard():
    return FileResponse(Path(__file__).resolve().parent / "static" / "dashboard.html")

COST_PER_QUERY_USD = 0.16  # measured on the Outscraper invoice

@app.get("/stats")
def stats(authorization: str | None = Header(default=None)):
    require_api(authorization)
    with db() as conn:
        now = conn.execute("SELECT NOW()").fetchone()[0]
        job_rows = conn.execute("""SELECT id, status, lane, queries_done, max_queries, scraped_count, qualified_count,
            pushed_count, error_count, last_error, EXTRACT(EPOCH FROM NOW() - updated_at)
            FROM scrape_jobs WHERE engine='maps-v2' ORDER BY created_at, id""").fetchall()
        hours = conn.execute("""SELECT date_trunc('hour', ts), SUM(places), SUM(queries), SUM(emails), SUM(pushed)
            FROM scrape_batches WHERE ts > NOW() - INTERVAL '48 hours' GROUP BY 1 ORDER BY 1 DESC""").fetchall()
        recent = conn.execute("""SELECT j.lane, SUM(b.queries), SUM(b.places), SUM(b.pushed),
            EXTRACT(EPOCH FROM NOW() - MIN(b.ts))
            FROM scrape_batches b JOIN scrape_jobs j ON j.id = b.job_id
            WHERE b.ts > NOW() - INTERVAL '1 hour' GROUP BY j.lane""").fetchall()
    # Hourly pace per lane; below 10 minutes of history, scale as if 10 minutes had passed.
    pace = {lane: (int(q) * 3600 / max(float(age), 600), int(p) * 3600 / max(float(age), 600))
            for lane, q, p, _, age in recent}
    keys = ["id", "status", "lane", "queries_done", "max_queries", "scraped_count", "qualified_count",
            "pushed_count", "error_count", "last_error", "idle_seconds"]
    jobs, waiting = [], {}
    for row in job_rows:
        job = dict(zip(keys, row))
        job["idle_seconds"] = float(job["idle_seconds"])
        job["eta"] = None
        if job["status"] in ("queued", "running"):  # one lane works through its jobs one after another
            lane = job["lane"]
            waiting[lane] = waiting.get(lane, 0) + max(job["max_queries"] - job["queries_done"], 0)
            if pace.get(lane, (0, 0))[0]:
                job["eta"] = now + timedelta(hours=waiting[lane] / pace[lane][0])
        jobs.append(job)
    etas = [j["eta"] for j in jobs if j["eta"]]
    done, budget = sum(j["queries_done"] for j in jobs), sum(j["max_queries"] for j in jobs)
    totals = {"queries_done": done, "max_queries": budget,
              "spent_usd": done * COST_PER_QUERY_USD, "budget_usd": budget * COST_PER_QUERY_USD,
              "places_last_hour": sum(int(r[2]) for r in recent), "pushed_last_hour": sum(int(r[3]) for r in recent),
              "places_per_hour": sum(p for _, p in pace.values()), "eta": max(etas) if etas else None}
    return {"totals": totals, "jobs": jobs,
            "hours": [dict(zip(["hour", "places", "queries", "emails", "pushed"], h)) for h in hours]}

@app.post("/optimize")
def optimize(payload: OptimizeRequest):
    return {"niche": payload.niche.strip(), "search_queries": optimize_keywords(payload.niche)}

@app.get("/settings")
def read_settings(authorization: str | None = Header(default=None)):
    require_api(authorization)
    with db() as conn:
        return {"instantly_configured": bool(get_secret(conn, "instantly_api_key", os.getenv("INSTANTLY_API_KEY", ""))),
                "outscraper_configured": bool(get_secret(conn, "outscraper_api_key", os.getenv("OUTSCRAPER_API_KEY", ""))),
                "max_active_jobs": MAX_ACTIVE_JOBS}

class SettingsUpdate(BaseModel):
    instantly_api_key: str | None = Field(default=None, min_length=10, max_length=500)
    outscraper_api_key: str | None = Field(default=None, min_length=10, max_length=500)

@app.put("/settings")
def update_settings(payload: SettingsUpdate, authorization: str | None = Header(default=None)):
    require_api(authorization)
    with db() as conn:
        if payload.instantly_api_key: set_secret(conn, "instantly_api_key", payload.instantly_api_key.strip())
        if payload.outscraper_api_key: set_secret(conn, "outscraper_api_key", payload.outscraper_api_key.strip())
    return {"ok": True, "message": "Credentials saved securely"}

@app.get("/instantly/lists")
def instantly_lists(authorization: str | None = Header(default=None)):
    require_api(authorization)
    with db() as conn:
        key = get_secret(conn, "instantly_api_key", os.getenv("INSTANTLY_API_KEY", ""))
    if not key: raise HTTPException(status_code=400, detail="Instantly API key is not configured")
    try:
        response = requests.get(f"{INSTANTLY_API_URL}/lead-lists", params={"limit": 100},
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"}, timeout=30)
        response.raise_for_status()
        payload = response.json()
        items = payload.get("items", payload.get("data", [])) if isinstance(payload, dict) else payload
        return {"items": [{"id": x.get("id"), "name": x.get("name")} for x in items if x.get("id") and x.get("name")]}
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"Instantly lists unavailable: {str(exc)[:300]}")

@app.get("/jobs")
def list_jobs(authorization: str | None = Header(default=None)):
    require_api(authorization)
    with db() as conn:
        rows = conn.execute("""SELECT id,status,target_count,target_list_id,scraped_count,
            qualified_count,pushed_count,skipped_count,last_error,niche,geo_scope,created_at
            FROM scrape_jobs ORDER BY created_at DESC LIMIT 20""").fetchall()
    keys = ["job_id","status","target_count","target_list_id","scraped_count","qualified_count",
            "pushed_count","skipped_count","last_error","niche","geo_scope","created_at"]
    return {"items": [dict(zip(keys, row)) for row in rows]}

@app.post("/jobs", status_code=202)
def create_job(payload: CreateJob, authorization: str | None = Header(default=None)):
    require_api(authorization)
    job_id = str(uuid.uuid4())
    queries = list(dict.fromkeys(q.strip() for q in payload.search_queries if q.strip()))
    builtin = payload.niche in BUILTIN_NICHES  # terms and campaign come from worker/niches.py
    if not queries and not builtin:
        raise HTTPException(status_code=422, detail="At least one search keyword is required")
    if not builtin and not payload.campaign_id and len(payload.target_list_id) < 10:
        raise HTTPException(status_code=422, detail="campaign_id or target_list_id is required")
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('hercule_scraper_job_limit'))")
        active = conn.execute("SELECT COUNT(*) FROM scrape_jobs WHERE engine='maps-v2' AND status IN ('queued','running')").fetchone()[0]
        if active >= MAX_ACTIVE_JOBS:
            raise HTTPException(status_code=429, detail=f"Limite atteinte : {MAX_ACTIVE_JOBS} jobs actifs maximum. Attends qu'un job se termine.")
        conn.execute(
            """INSERT INTO scrape_jobs
               (id, target_count, target_list_id, search_queries, niche, geo_scope,
                campaign_id, max_queries, engine)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'maps-v2')""",
            (job_id, payload.target_count, payload.target_list_id, Jsonb(queries), payload.niche, payload.geo_scope,
             payload.campaign_id, payload.max_queries),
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
def claim_job(payload: dict[str, Any] | None = None, authorization: str | None = Header(default=None)):
    require_worker(authorization)
    with db() as conn:
        row = conn.execute("""
            SELECT id, target_count, target_list_id, cursor, query_index,
                   scraped_count, qualified_count, pushed_count, skipped_count,
                   search_queries, niche, geo_scope, campaign_id
            FROM scrape_jobs
            WHERE engine = 'maps-v2' AND lane = %s AND (status = 'queued'
               OR (status = 'running' AND updated_at < NOW() - INTERVAL '15 minutes'))
            ORDER BY created_at, id FOR UPDATE SKIP LOCKED LIMIT 1
        """, ((payload or {}).get("lane", "praticiens"),)).fetchone()
        if not row:
            return {"job": None}
        conn.execute("""UPDATE scrape_jobs SET status='running',
            started_at=COALESCE(started_at, NOW()), updated_at=NOW() WHERE id=%s""", (row[0],))
    keys = ["id", "target_count", "target_list_id", "cursor", "query_index",
            "scraped_count", "qualified_count", "pushed_count", "skipped_count",
            "search_queries", "niche", "geo_scope", "campaign_id"]
    job = dict(zip(keys, row))
    with db() as conn:
        job["outscraper_api_key"] = get_secret(conn, "outscraper_api_key", os.getenv("OUTSCRAPER_API_KEY", ""))
        job["instantly_api_key"] = get_secret(conn, "instantly_api_key", os.getenv("INSTANTLY_API_KEY", ""))
    return {"job": job}
