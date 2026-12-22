# Marketing Agency Scraper — France

Asynchronous Outscraper → Instantly pipeline for French digital marketing agencies.

## What it does

- Creates persistent jobs through a FastAPI endpoint.
- A Vercel Daemon continuously polls the API and processes jobs.
- Runs Outscraper Google Maps tasks with email enrichment and validation (one email per business).
- Adds leads to an Instantly campaign (or list), skipping those already in the workspace.
- Keeps jobs, done queries, leads and in-flight tasks in Postgres: a restart resumes without paying twice.
- Stops each job at its target or at `max_queries` (hard budget, about 0.16 $ per query).

Built-in niches `paramedical` and `coach` (terms, campaign, sequence variables) are in `worker/niches.py`.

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

The Daemon runs in `iad1`, next to the API, with 1 GiB of memory. On the Hobby plan an always-on 1 GiB instance uses the monthly quota in about 17 days; scale it to zero between runs with `vercel daemons scale scraper iad1=0`.

## Start a job

```bash
curl -X POST "https://YOUR-PROJECT.vercel.app/jobs" \
  -H "Authorization: Bearer $SCRAPER_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"niche":"coach","target_count":500,"max_queries":100}'
```

## Check progress

```bash
curl "https://YOUR-PROJECT.vercel.app/jobs/JOB_ID" \
  -H "Authorization: Bearer $SCRAPER_API_TOKEN"
```

## Monitoring

`/dashboard` (API token required): places scraped per hour, planned pace, expected end date, budget and errors.

## Safety

- Never commit `.env` or API keys.
- Use a private repository.
- Rotate the Outscraper key that was previously pasted into chat.
- This project does not start a scrape automatically on deploy; create a job explicitly.
