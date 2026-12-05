import os
import re
import time
import logging
from typing import Any
from urllib.parse import urlparse
import requests

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("scraper-worker")
API_URL = os.environ["API_URL"].rstrip("/")
WORKER_TOKEN = os.environ["WORKER_TOKEN"]
OUTSCRAPER_API_KEY = os.getenv("OUTSCRAPER_API_KEY", "")
INSTANTLY_API_KEY = os.getenv("INSTANTLY_API_KEY", "")
INSTANTLY_LIST_ID = os.getenv("INSTANTLY_LIST_ID", "b4704c64-52ae-49d6-9e2b-ee854845dd0e")
TARGET_COUNT = int(os.getenv("TARGET_COUNT", "10000"))
MIN_EMPLOYEES = int(os.getenv("MIN_EMPLOYEES", "6"))
BATCH_SIZE = int(os.getenv("INSTANTLY_BATCH_SIZE", "100"))
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "10"))
OUTSCRAPER_URL = "https://api.outscraper.com/businesses"
INSTANTLY_URL = "https://api.instantly.ai/api/v2/leads"

def api_headers():
    return {"Authorization": f"Bearer {WORKER_TOKEN}", "Content-Type": "application/json"}

def api_post(path: str, payload: dict):
    response = requests.post(f"{API_URL}{path}", json=payload, headers=api_headers(), timeout=45)
    response.raise_for_status()
    return response.json()

def normalize_domain(site: str | None) -> str | None:
    if not site: return None
    try:
        host = urlparse(site if "://" in site else f"https://{site}").netloc.lower()
        return host.removeprefix("www.") or None
    except Exception: return None

def first_email(record: dict) -> str | None:
    candidates = []
    for key in ("email", "emails", "email_address"):
        value = record.get(key)
        if isinstance(value, str): candidates.append(value)
        elif isinstance(value, list): candidates.extend(value)
    enrichment = record.get("contacts_n_leads") or record.get("contacts") or {}
    if isinstance(enrichment, dict):
        for key in ("emails", "email", "email_addresses"):
            value = enrichment.get(key)
            if isinstance(value, str): candidates.append(value)
            elif isinstance(value, list): candidates.extend(value)
        for contact in enrichment.get("contacts", []):
            if isinstance(contact, dict):
                value = contact.get("email") or contact.get("emails")
                if isinstance(value, str): candidates.append(value)
                elif isinstance(value, list): candidates.extend(value)
    for candidate in candidates:
        if isinstance(candidate, str):
            email = candidate.strip().lower()
            if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email): return email
    return None

def employee_count(record: dict) -> int | None:
    sources = [record, record.get("company_insights"), record.get("company")]
    exact_keys = ("employees", "employee_count", "employees_count", "number_of_employees", "company_size")
    for source in sources:
        if not isinstance(source, dict): continue
        for key in exact_keys:
            value = source.get(key)
            if isinstance(value, int): return value
            if isinstance(value, str):
                match = re.fullmatch(r"\s*(\d+)\s*", value.replace(",", ""))
                if match: return int(match.group(1))
        # For ranges such as "6-10", use the lower bound (conservative qualification).
        value = source.get("employees_range")
        if isinstance(value, str):
            match = re.search(r"(\d+)\s*[-–]", value)
            if match: return int(match.group(1))
            match = re.search(r"(\d+)\s*\+", value)
            if match: return int(match.group(1))
    return None

def extract_records(payload: Any) -> list[dict]:
    data = payload.get("data", payload.get("results", [])) if isinstance(payload, dict) else payload
    if isinstance(data, list):
        flat = []
        for item in data:
            if isinstance(item, list): flat.extend(x for x in item if isinstance(x, dict))
            elif isinstance(item, dict): flat.append(item)
        return flat
    return []

def outscraper_page(query: str, cursor: str | None, geo_scope: str = "FR"):
    # A country filter covers the whole national dataset; do not seed only major cities.
    body = {
        "query": query,
        "limit": 1000,
        "cursor": cursor,
        "include_total": False,
        "filters": {
            "country_code": geo_scope,
            "business_statuses": ["operational"],
            "business_only": True,
            "broad_match": True
        },
        "enrichments": {
            "contacts_n_leads": {"contacts_per_company": 3, "emails_per_contact": 2},
            "company_insights": True
        }
    }
    api_key = os.environ.get("JOB_OUTSCRAPER_API_KEY", OUTSCRAPER_API_KEY)
    response = requests.post(OUTSCRAPER_URL, json=body,
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"}, timeout=240)
    response.raise_for_status()
    payload = response.json()
    if isinstance(payload, dict) and payload.get("error"):
        raise RuntimeError(payload.get("errorMessage") or "Outscraper returned an error")
    return payload

def next_cursor(payload: Any):
    if not isinstance(payload, dict): return None
    return payload.get("cursor") or payload.get("next_cursor") or (payload.get("pagination") or {}).get("next_cursor")

def push_batch(leads: list[dict], list_id: str):
    if not leads: return 0
    api_key = os.environ.get("JOB_INSTANTLY_API_KEY", INSTANTLY_API_KEY)
    response = requests.post(INSTANTLY_URL, json={
        "list_id": list_id, "leads": leads, "skip_if_in_workspace": True,
        "verify_leads_on_import": False
    }, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, timeout=90)
    response.raise_for_status()
    result = response.json()
    return min(len(leads), int(result.get("leads_uploaded", len(leads))))

def make_lead(record: dict, email: str) -> dict:
    company = record.get("name") or record.get("company_name") or ""
    site = record.get("site") or record.get("website") or record.get("domain") or ""
    phone = record.get("phone") or record.get("phone_number") or ""
    address = record.get("full_address") or record.get("address") or ""
    city = record.get("city") or record.get("address_city") or ""
    return {"email": email, "company_name": company[:200], "phone": phone, "website": site,
        "custom_variables": {"city": city, "address": address, "source": "Outscraper",
        "employee_count": employee_count(record), "google_rating": record.get("rating"),
        "google_reviews": record.get("reviews")}}

def process_job(job: dict):
    job_id = job["id"]
    list_id = job.get("target_list_id") or INSTANTLY_LIST_ID
    target = int(job.get("target_count") or TARGET_COUNT)
    queries = job.get("search_queries") or ["agence marketing digital en France"]
    query_index = int(job.get("query_index") or 0)
    cursor = job.get("cursor")
    scraped = int(job.get("scraped_count") or 0)
    qualified = int(job.get("qualified_count") or 0)
    pushed = int(job.get("pushed_count") or 0)
    skipped = int(job.get("skipped_count") or 0)
    geo_scope = job.get("geo_scope") or "France"
    os.environ["JOB_OUTSCRAPER_API_KEY"] = job.get("outscraper_api_key") or OUTSCRAPER_API_KEY
    os.environ["JOB_INSTANTLY_API_KEY"] = job.get("instantly_api_key") or INSTANTLY_API_KEY
    buffer: list[dict] = []
    seen_emails: set[str] = set()
    log.info("Starting %s: %s target, %s queries, country=%s", job_id, target, len(queries), geo_scope)
    while pushed < target and query_index < len(queries):
        query = queries[query_index]
        scoped_query = query if geo_scope.lower() == "france" else f"{query} in {geo_scope}, France"
        page = outscraper_page(scoped_query, cursor, "FR")
        records = extract_records(page)
        if not records:
            query_index += 1
            cursor = None
            api_post("/internal/progress", {"job_id": job_id, "query_index": query_index, "cursor": None})
            continue
        for record in records:
            scraped += 1
            email = first_email(record)
            count = employee_count(record)
            if count is None or count < MIN_EMPLOYEES or not email or email in seen_emails:
                skipped += 1
                continue
            seen_emails.add(email)
            buffer.append(make_lead(record, email))
            qualified += 1
            if len(buffer) >= BATCH_SIZE:
                pushed += push_batch(buffer, list_id)
                buffer.clear()
                api_post("/internal/progress", {"job_id": job_id, "scraped_count": scraped,
                    "qualified_count": qualified, "pushed_count": pushed, "skipped_count": skipped,
                    "cursor": cursor, "query_index": query_index})
                if pushed >= target: break
        cursor = next_cursor(page)
        if buffer and (len(records) < 1000 or not cursor or pushed + len(buffer) >= target):
            pushed += push_batch(buffer[:max(0, target-pushed)], list_id)
            buffer.clear()
        if not cursor: query_index += 1
        api_post("/internal/progress", {"job_id": job_id, "scraped_count": scraped,
            "qualified_count": qualified, "pushed_count": pushed, "skipped_count": skipped,
            "cursor": cursor, "query_index": query_index})
    api_post("/internal/finish", {"job_id": job_id, "status": "completed"})
    log.info("Completed %s: pushed=%s scraped=%s", job_id, pushed, scraped)
    os.environ.pop("JOB_OUTSCRAPER_API_KEY", None)
    os.environ.pop("JOB_INSTANTLY_API_KEY", None)

def main():
    log.info("Scraper worker started")
    while True:
        try:
            job = api_post("/internal/claim", {}).get("job")
            if not job:
                time.sleep(POLL_SECONDS)
                continue
            try: process_job(job)
            except Exception as exc:
                log.exception("Job %s failed", job.get("id"))
                api_post("/internal/finish", {"job_id": job["id"], "status": "failed", "last_error": str(exc)[:2000]})
        except Exception:
            log.exception("Worker loop error")
            time.sleep(POLL_SECONDS)

if __name__ == "__main__": main()
