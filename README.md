# Marketing Agency Scraper — France

Asynchronous Outscraper → Instantly pipeline for French digital marketing agencies.

## What it does

- Creates persistent jobs through a FastAPI endpoint.
- A Vercel Daemon continuously polls the API and processes jobs.
- Searches Outscraper business records for French marketing/digital agencies.
- Requests `contacts_n_leads` and `company_insights` enrichments.
- Enforces a strict minimum headcount of 6 (more than 5); unknown headcount is skipped.
- Requires a valid email before importing a lead to Instantly.
- Pushes to the configured Instantly list in batches of 100.
- Stores job state and progress in Postgres (Neon).

## Important targeting note

The headcount rule is strict: records with no employee-count evidence are skipped, not assumed to meet the threshold. The final count may therefore be below 10,000 if Outscraper cannot enrich enough businesses with firmographic data.

## Vercel deployment

This project uses Vercel Services + Daemons. Daemons are long-running pull workers; they are not HTTP endpoints. The API service handles job creation/status and the daemon polls it through a private service binding.

1. Create a private GitHub repository and push this project.
2. In Vercel, create a project linked to that repository and deploy to Production.
3. Configure the environment variables from `.env.example` in the Vercel project:
   - `DATABASE_URL`: Neon Postgres connection string.
   - `OUTSCRAPER_API_KEY`: Outscraper API key.
   - `INSTANTLY_API_KEY`: Instantly API v2 key with lead create permissions.
   - `INSTANTLY_LIST_ID`: destination list ID.
   - `SCRAPER_API_TOKEN` and `WORKER_TOKEN`: two different long random secrets.
4. Redeploy after setting the variables.

The Daemon is configured for `sin1` (Singapore). Change it if your Vercel account does not support that region for Daemons.

## Start a job

```bash
curl -X POST "https://YOUR-PROJECT.vercel.app/jobs" \
  -H "Authorization: Bearer $SCRAPER_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"target_count":10000,"target_list_id":"b4704c64-52ae-49d6-9e2b-ee854845dd0e"}'
```

## Check progress

```bash
curl "https://YOUR-PROJECT.vercel.app/jobs/JOB_ID" \
  -H "Authorization: Bearer $SCRAPER_API_TOKEN"
```

## Outscraper API usage

The worker calls Outscraper's documented `/businesses` endpoint directly because it supports both `company_insights` (employee count) and `contacts_n_leads` (emails/contacts) enrichments. The API key is sent in the `X-API-KEY` header. See:
- https://docs.outscraper.com/endpoints/businesses/
- https://github.com/outscraper/outscraper-python

## Instantly API usage

Bulk import uses the Instantly API v2 `/api/v2/leads` endpoint with `list_id`, `leads`, and `skip_if_in_workspace`.
The destination list defaults to `b4704c64-52ae-49d6-9e2b-ee854845dd0e`.

## Safety

- Never commit `.env` or API keys.
- Use a private repository.
- Rotate the Outscraper key that was previously pasted into chat.
- This project does not start a scrape automatically on deploy; create a job explicitly.
