"""Vercel Daemon: Outscraper Google Maps -> Instantly.

Claims jobs from the API, keeps its whole state in Postgres so a restart or a new
deployment resumes without paying Outscraper twice.
"""
import gzip
import json
import logging
import os
import re
import signal
import sys
import time
from pathlib import Path

import psycopg
import requests
from outscraper import ApiClient
from psycopg.types.json import Jsonb

from niches import NICHES

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("scraper-worker")

HERE = Path(__file__).resolve().parent
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "30"))
BATCH_SIZE = int(os.getenv("QUERIES_PER_TASK", "4"))
PARALLEL = int(os.getenv("PARALLEL_TASKS", "10"))
LANE = sys.argv[1] if len(sys.argv) > 1 else "praticiens"  # one daemon per lane
ZONES = {"idf": "zone_idf.json", "30km": "zone_30km.json", "france": "cities.json", "fr": "cities.json"}
PLACES_PER_QUERY = int(os.getenv("PLACES_PER_QUERY", "100"))
TASK_TIMEOUT_S = 45 * 60
MAX_JOB_ERRORS = 10

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
JUNK_EMAIL = re.compile(
    r"(sentry|wixpress|example\.|doctolib|pagesjaunes|noreply|no-reply|@sante\.fr|ameli|\.png|\.jpg|"
    r"jean\.dupont|@domain|@email\.|u00|godaddy|wordpress)", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS scrape_done (query TEXT PRIMARY KEY, ts TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE TABLE IF NOT EXISTS scrape_leads (
    email TEXT PRIMARY KEY, job_id TEXT NOT NULL, payload JSONB NOT NULL,
    pushed BOOLEAN NOT NULL DEFAULT FALSE, ts TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE TABLE IF NOT EXISTS scrape_batches (
                ts TIMESTAMPTZ NOT NULL DEFAULT NOW(), job_id TEXT NOT NULL, queries INTEGER NOT NULL,
                places INTEGER NOT NULL, emails INTEGER NOT NULL, pushed INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS scrape_inflight (
    rid TEXT PRIMARY KEY, job_id TEXT NOT NULL, batch JSONB NOT NULL, ts DOUBLE PRECISION NOT NULL);
"""

stopping = False


def on_sigterm(*_):
    global stopping
    stopping = True
    log.info("SIGTERM received, stopping after the current step")


def pause(seconds: float):
    end = time.time() + seconds
    while not stopping and time.time() < end:
        time.sleep(1)


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10, autocommit=True, prepare_threshold=None)


def init_state():
    """Create state tables and seed the queries already paid for by the local run."""
    with connect() as conn:
        conn.execute(SCHEMA)
        seed = HERE / "done_queries.txt.gz"
        if seed.exists():
            queries = gzip.decompress(seed.read_bytes()).decode().split("\n")
            conn.execute("INSERT INTO scrape_done (query) SELECT q FROM unnest(%s::text[]) q WHERE q <> '' "
                         "ON CONFLICT DO NOTHING", (queries,))
        # Jobs shipped with the code: created once, never restarted by a redeploy.
        for job in json.loads((HERE / "jobs.json").read_text()):
            conn.execute(
                "INSERT INTO scrape_jobs (id, lane, niche, geo_scope, target_count, target_list_id, max_queries, engine) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,'maps-v2') ON CONFLICT (id) DO NOTHING",
                (job["id"], job["lane"], job["niche"], job["zone"], job["target"], job["list_id"], job["max_queries"]))


def api_claim():
    response = requests.post(
        os.environ["API_URL"].rstrip("/") + "/internal/claim",
        json={"lane": LANE}, headers={"Authorization": f"Bearer {os.environ['WORKER_TOKEN']}"}, timeout=45)
    response.raise_for_status()
    return response.json().get("job")


def build_queries(job: dict, done: set) -> list:
    """[(term, city, query)] not done yet, best expected yield first."""
    profile = NICHES.get(job["niche"])
    terms = profile["terms"] if profile else {t: (None, 1.0) for t in job.get("search_queries") or []}
    zone = (job.get("geo_scope") or "France").strip()
    if zone.lower() in ZONES:
        cities = json.loads((HERE / ZONES[zone.lower()]).read_text())
    else:
        cities = [{"city": zone, "pop": 1}]
    scored = []
    for c in cities:
        size = min(c["pop"], 150_000) * (0.5 if "arrondissement" in c["city"] else 1.0)
        for term, (_, weight) in terms.items():
            q = f"{term}, {c['city']}, France"
            if q not in done:
                scored.append((-(size * weight * weight), term, c["city"], q))
    scored.sort()
    return [(term, city, q) for _, term, city, q in scored]


def place_email(place: dict):
    for i in range(1, 6):
        email = (place.get(f"email_{i}") or "").strip().lower()
        if not email:
            continue
        status = place.get(f"email_{i}.emails_validator.status") or place.get(f"email_{i}_status")
        if status is not None and str(status).upper() not in ("RECEIVING", "VALID"):
            continue
        if EMAIL_RE.match(email) and not JUNK_EMAIL.search(email):
            return email
    return None


def make_lead(job: dict, term: str, city: str, place: dict, email: str) -> dict:
    variables = {
        "categorie": place.get("category") or place.get("type") or "",
        "ville": place.get("city") or city,
        "code_postal": str(place.get("postal_code") or ""),
        "source": "outscraper-daemon",
    }
    profile = NICHES.get(job["niche"])
    if profile:
        variables.update(profile["profiles"][profile["terms"][term][0]])
    return {"email": email, "company_name": (place.get("name") or "")[:200], "website": place.get("site") or "",
            "phone": place.get("phone") or "", "custom_variables": variables}


def ingest(conn, job: dict, batch: list, data: list):
    scraped = qualified = 0
    with conn.transaction():
        for index, (term, city, query) in enumerate(batch):
            places = data[index] if index < len(data) else []
            places = places if isinstance(places, list) else [places]
            for place in places:
                if not isinstance(place, dict):
                    continue
                scraped += 1
                email = place_email(place)
                if not email:
                    continue
                cur = conn.execute(
                    "INSERT INTO scrape_leads (email, job_id, payload) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                    (email, job["id"], Jsonb(make_lead(job, term, city, place, email))))
                qualified += cur.rowcount
            conn.execute("INSERT INTO scrape_done (query) VALUES (%s) ON CONFLICT DO NOTHING", (query,))
        conn.execute(
            "UPDATE scrape_jobs SET scraped_count=scraped_count+%s, qualified_count=qualified_count+%s, "
            "queries_done=queries_done+%s, error_count=0, updated_at=NOW() WHERE id=%s",
            (scraped, qualified, len(batch), job["id"]))
    log.info("batch: %s queries, %s places, %s new emails", len(batch), scraped, qualified)
    return scraped, qualified


def instantly_add(api_key: str, destination: dict, leads: list) -> int:
    last = None
    for attempt in range(4):
        try:
            response = requests.post(
                "https://api.instantly.ai/api/v2/leads/add",
                json={**destination, "leads": leads, "skip_if_in_workspace": True, "skip_if_in_campaign": True},
                headers={"Authorization": f"Bearer {api_key}"}, timeout=120)
            if response.status_code == 429 or response.status_code >= 500:
                raise RuntimeError(f"Instantly HTTP {response.status_code}")
            response.raise_for_status()
            return int(response.json().get("leads_uploaded") or 0)
        except Exception as exc:
            last = exc
            pause(15 * (attempt + 1))
            if stopping:
                break
    raise RuntimeError(f"Instantly push failed: {last}")


def pushed_count(conn, job_id: str) -> int:
    return conn.execute("SELECT pushed_count FROM scrape_jobs WHERE id=%s", (job_id,)).fetchone()[0]


def push_pending(conn, job: dict) -> int:
    """Push waiting leads, never beyond the job target. Returns the number accepted."""
    campaign = job.get("campaign_id") or NICHES.get(job["niche"], {}).get("campaign_id")
    destination = {"campaign_id": campaign} if campaign else {"list_id": job["target_list_id"]}
    total = 0
    while not stopping:
        room = job["target_count"] - pushed_count(conn, job["id"])
        if room <= 0:
            break
        rows = conn.execute(
            "SELECT email, payload FROM scrape_leads WHERE job_id=%s AND NOT pushed ORDER BY ts LIMIT %s",
            (job["id"], min(room, 1000))).fetchall()
        if not rows:
            break
        uploaded = instantly_add(job["instantly_api_key"], destination, [r[1] for r in rows])
        with conn.transaction():
            conn.execute("UPDATE scrape_leads SET pushed=TRUE WHERE email = ANY(%s)", ([r[0] for r in rows],))
            conn.execute("UPDATE scrape_jobs SET pushed_count=pushed_count+%s, skipped_count=skipped_count+%s, "
                         "updated_at=NOW() WHERE id=%s", (uploaded, len(rows) - uploaded, job["id"]))
        total += uploaded
    return total


def finish(conn, job_id: str, status: str, error: str | None = None):
    conn.execute("UPDATE scrape_jobs SET status=%s, last_error=%s, finished_at=NOW(), updated_at=NOW() WHERE id=%s",
                 (status, error, job_id))
    log.info("job %s %s %s", job_id, status, error or "")


def process_job(conn, job: dict):
    client = ApiClient(api_key=job["outscraper_api_key"])
    done = {r[0] for r in conn.execute("SELECT query FROM scrape_done")}
    inflight = [[rid, [tuple(j) for j in batch], ts] for rid, batch, ts in
                conn.execute("SELECT rid, batch, ts FROM scrape_inflight WHERE job_id=%s", (job["id"],)).fetchall()]
    busy = {j[2] for _, batch, _ in inflight for j in batch}
    queue = [j for j in build_queries(job, done) if j[2] not in busy]
    log.info("job %s (%s): %s queries left, %s tasks resumed", job["id"], job["niche"], len(queue), len(inflight))
    stalled = 0
    push_pending(conn, job)

    while not stopping:
        row = conn.execute("SELECT pushed_count, queries_done, target_count, max_queries, status "
                           "FROM scrape_jobs WHERE id=%s", (job["id"],)).fetchone()
        pushed, used, target, budget, status = row
        if status != "running":
            return
        reached = pushed >= target
        left = budget - used - sum(len(batch) for _, batch, _ in inflight)
        while not reached and not stopping and queue and left > 0 and len(inflight) < PARALLEL:
            batch = queue[:min(BATCH_SIZE, left)]
            result = client.google_maps_search(
                [j[2] for j in batch], limit=PLACES_PER_QUERY, language="fr", region="FR",
                enrichment=["domains_service", "emails_validator_service"], async_request=True)
            del queue[:len(batch)]
            conn.execute("INSERT INTO scrape_inflight VALUES (%s,%s,%s,%s)",
                         (result["id"], job["id"], Jsonb(batch), time.time()))
            inflight.append([result["id"], batch, time.time()])
            left -= len(batch)

        if not inflight:
            push_pending(conn, job)
            if stopping:
                break
            reason = None
            if pushed_count(conn, job["id"]) < target:
                reason = "query budget reached" if used >= budget else "query pool exhausted"
            finish(conn, job["id"], "completed", reason)
            return

        pause(20)
        conn.execute("UPDATE scrape_jobs SET updated_at=NOW() WHERE id=%s", (job["id"],))  # heartbeat
        for item in list(inflight):
            if stopping:
                break
            rid, batch, submitted = item
            try:
                archive = client.get_request_archive(rid) or {}
            except Exception as exc:
                log.warning("poll error %s: %s", rid, exc)
                continue
            state = archive.get("status")
            if state == "Success":
                places, new = ingest(conn, job, batch, archive.get("data") or [])
                conn.execute("DELETE FROM scrape_inflight WHERE rid=%s", (rid,))
                inflight.remove(item)
                accepted = push_pending(conn, job)
                conn.execute("INSERT INTO scrape_batches (job_id, queries, places, emails, pushed) VALUES (%s,%s,%s,%s,%s)",
                             (job["id"], len(batch), places, new, accepted))
                stalled = stalled + 1 if new and not accepted and pushed_count(conn, job["id"]) < target else 0
                if stalled >= 20:
                    finish(conn, job["id"], "failed", "Instantly accepts nothing (20 batches in a row)")
                    return
            elif state not in ("Pending", "In Progress", None) or time.time() - submitted > TASK_TIMEOUT_S:
                log.warning("task %s status=%s, queries requeued", rid, state)
                conn.execute("DELETE FROM scrape_inflight WHERE rid=%s", (rid,))
                inflight.remove(item)
                queue[:0] = batch

    # Shutting down: hand the job back so the next instance resumes it at once.
    conn.execute("UPDATE scrape_jobs SET status='queued', updated_at=NOW() WHERE id=%s AND status='running'",
                 (job["id"],))


def run_job(job: dict):
    try:
        with connect() as conn:
            process_job(conn, job)
    except Exception as exc:
        log.exception("job %s interrupted", job["id"])
        with connect() as conn:  # transient errors requeue the job; only repeated ones fail it
            conn.execute(
                "UPDATE scrape_jobs SET error_count=error_count+1, last_error=%s, updated_at=NOW(), "
                "status=CASE WHEN error_count+1 >= %s THEN 'failed' ELSE 'queued' END WHERE id=%s",
                (str(exc)[:2000], MAX_JOB_ERRORS, job["id"]))
        pause(60)


def main():
    signal.signal(signal.SIGTERM, on_sigterm)
    log.info("Scraper worker started (lane %s)", LANE)
    ready = False
    while not stopping:
        try:
            if not ready:  # waking the API first runs its schema migration
                requests.get(os.environ["API_URL"].rstrip("/") + "/health", timeout=45).raise_for_status()
                init_state()
                ready = True
            job = api_claim()
            if job:
                run_job(job)
                continue
        except Exception:
            log.exception("worker loop error")
        pause(POLL_SECONDS)


if __name__ == "__main__":
    main()
