# Autonomous AI Lead Enrichment Agent

The agent turns a list of company domains into structured, source-linked research. It collects public website evidence about products, audiences, contacts, and company leadership, then uses a configurable LLM to extract findings. Every input domain receives a record, including when a website or provider fails.

## Architecture

```mermaid
flowchart LR
    A[CLI and settings] --> B[Robots-aware HTTP crawler]
    B --> C[Playwright Chromium]
    B --> D[HTTP HTML fallback]
    C --> E[BeautifulSoup and Trafilatura]
    D --> E
    E --> F[Rank links and bound the evidence]
    F -->|More relevant pages| B
    F -->|Crawl complete| G[Groq or OpenAI]
    G --> H[Pydantic and citation checks]
    H --> I[Confidence and usage]
    F -->|Provider unavailable| I
    I --> J[Atomic JSON export]
```

- Python 3.11+ and asyncio orchestrate up to two companies at a time.
- HTTPX and Protego handle HTTP requests, redirects, and robots policy. Playwright renders eligible pages in isolated Chromium contexts.
- BeautifulSoup extracts titles, descriptions, headings, links, and public email addresses. Trafilatura extracts main text with a cleaned DOM fallback.
- Tenacity retries transient API failures and invalid extraction responses. Pydantic v2 checks response types, URLs, and email syntax. Pytest exercises the pipeline with mocked HTTP requests.

## Project layout

```text
app/
  __init__.py       Package marker
  main.py           CLI, domain isolation, and atomic export
  web.py            FastAPI web service
  static/           Responsive enrichment dashboard
  public_network.py Public DNS checks and IP-pinned connections
  config.py         CLI and dotenv settings
  browser.py        Robots policy, pacing, HTTP, and Chromium
  crawler.py        Page ranking, traversal, and context budget
  extractor.py      DOM cleanup and evidence extraction
  llm.py            Provider adapters and retries
  grounding.py      Per-finding verification and citations
  schemas.py        Strict findings, evidence, and output models
  scoring.py        Evidence completeness weights
  cost_tracker.py   Provider usage and optional cost estimate
  utils.py          URL normalization and scope checks
tests/              Schema, extraction, scoring, and pipeline tests
output/output.json  Reviewed live Groq submission result
logs/.gitkeep       Log directory marker
.env.example        Empty credential settings
.gitignore          Local data, logs, credentials, and environment exclusions
pytest.ini          Test discovery settings
requirements.txt    Runtime dependencies
requirements-dev.txt Runtime and test dependencies
Dockerfile          Linux application and browser dependencies
render.yaml         Render Docker web service Blueprint
README.md           Setup and usage
LICENSE             MIT license
```

## Windows PowerShell setup

From the project directory:

```powershell
py -3.11 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements-dev.txt
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Get-Location) '.venv/browsers'
& $python -m playwright install chromium --only-shell
Copy-Item .env.example .env
notepad .env
```

Use `python -m venv .venv` if Python 3.11+ is installed without the Windows `py` launcher.

Set `PLAYWRIGHT_BROWSERS_PATH` again in each new PowerShell session when using this project-local browser install. If the download is interrupted, rerun the install command. To use a locally installed browser, pass `--browser-channel msedge` or `--browser-channel chrome` when running the agent.

For Groq, create an API key in [Groq Console](https://console.groq.com/keys), set `GROQ_API_KEY` in `.env`, and leave `LLM_PROVIDER=groq`. The default Groq model is `openai/gpt-oss-120b`. The integration uses the provider's [JSON Object Mode](https://console.groq.com/docs/structured-outputs) and validates the schema locally.

For OpenAI, create a key in [OpenAI API keys](https://platform.openai.com/api-keys), set `LLM_PROVIDER=openai` and `OPENAI_API_KEY`. The default model is `gpt-4.1-mini`. Choose a model that supports JSON object responses via `LLM_MODEL` or `--model`.

Optional usage rates `LLM_INPUT_USD_PER_MILLION` and `LLM_OUTPUT_USD_PER_MILLION` must reflect the selected model and provider. Leave them blank to export an unavailable cost.

## Run and test

```powershell
& $python -m app.main --domains postman.com supabase.com vapi.ai --max-pages 5 --timeout 20 --output output/crawl-local.json
& $python -m app.main --evidence-input output/output.json --context-chars 15500 --output output/enriched-local.json
& $python -m app.main --help
& $python -m pytest -q
& $python -c "from pathlib import Path; from app.main import OUTPUT; print([row.domain for row in OUTPUT.validate_json(Path('output/output.json').read_bytes())])"
```

The included `output/output.json` is the reviewed submission artifact. The commands above write reruns to separate, ignored files. Running the CLI without `--output` writes to `output/output.json`.

Use `--evidence-input` to load a previous export without launching Chromium or crawling the sites again. The agent validates the saved pages and extracts each requested domain in sequence. The input and output can be the same path because the agent validates and atomically replaces the file after extraction. A missing or rejected key stops the saved-evidence run before replacing the export.

Defaults include a 1.5-second inter-request delay and five candidate pages per domain, including the homepage. Robots crawl delays and request rates may increase the interval. `--page-chars` caps clean page body text and `--context-chars` caps serialized evidence sent per company. Progress appears in the terminal and `logs/enrichment.log`. Exit code 0 means every domain had complete findings. Exit code 1 means some results were partial or failed. Exit code 2 means the run aborted before writing a result. Check the exported records for per-domain details.

## Sample record shape

This example illustrates an unavailable result using a reserved fictional domain.

```json
{
  "domain": "example.com",
  "company_name": null,
  "company_overview": null,
  "target_audience": [],
  "contact_emails": [],
  "leadership_team": [],
  "data_confidence_score": 0.0,
  "sources": [],
  "missing_information": [
    "company_name", "company_overview", "target_audience",
    "contact_emails", "leadership_team"
  ],
  "extraction_status": "failed",
  "errors": ["No usable public website pages retrieved"],
  "website_evidence": [],
  "finding_citations": [],
  "crawl_errors": [],
  "usage": {
    "model": "openai/gpt-oss-120b",
    "requests": 0,
    "requests_with_usage": 0,
    "input_tokens": null,
    "output_tokens": null,
    "total_tokens": null,
    "estimated_cost_usd": null
  }
}
```

A leadership item includes `name`, `role`, `linkedin_url` (nullable), and `source_url`. Emails in the findings must match addresses in cited pages. Each evidence page shows its own observed addresses. Evidence can include links or content that the LLM left out of the findings. `finding_citations` gives each selected value its source page and a matching excerpt where applicable. `crawl_errors` carries forward the collection errors separately from extraction errors.

## Failures and evidence quality

The crawler checks robots rules before requests, scopes navigation and redirects to the input hostname and its subdomains, and stops requests to a domain on HTTP 429. A missing robots file (404 or 410) permits crawling. An unreachable or otherwise unsuccessful robots response prevents crawling that origin. The browser renders a fetched HTML document with a bounded number of same-domain resources. If Chromium is unavailable or rendering fails, the crawler uses the HTTP response HTML. Access denials, failed requests, and unusable pages appear in the record.

The model selects exact excerpts for the company description, audience, and leadership. The agent checks each excerpt against its cited page after normalizing whitespace and typographic punctuation. A leadership excerpt must name the person and their role. A LinkedIn URL requires the same excerpt to associate the person with the URL and the page to contain that profile link. Emails must match the captured addresses on their cited page. Unsupported selections are dropped and recorded in `errors`.

The agent retries invalid responses and transient failures up to three total attempts. It honors the provider retry delay for short rate limits and reports longer delays without reissuing the request. A verified record is `partial` when some fields are unavailable, including missing profiles for verified leaders. A record is `failed` if no usable pages are available or a configured provider yields no verified findings. A crawl with missing credentials preserves its evidence with empty LLM findings.

## Confidence score

The deterministic score measures evidence completeness on a 0–1 scale. Validated company name earns 0.08, overview 0.27, target audience 0.15, public emails 0.15, and leadership 0.20. Each cited page with at least 250 characters in the supplied context earns 0.05, capped at three pages. Schema validation alone earns zero. Unavailable model findings or citations contribute zero. The score measures coverage of verified selections. LinkedIn links do not add to the numeric score.

## Usage and cost

Each record includes its model, request attempt count, and the sum of actual provider-reported prompt, completion, and total tokens for attempts with usage metadata. `requests_with_usage` shows the coverage. Metrics are null when the provider supplies no data for them. The estimated cost applies configured rates to reported tokens. The estimate can differ from billed cost, for example when input tokens are served from cache.

## Verified live run

On December 28, 2026, Groq accepted `openai/gpt-oss-120b` extraction requests for Postman, Supabase, and Vapi. The agent reused the earlier crawl and fetched three first-party pages to support leadership and audience findings. A focused follow-up corrected company names and completed Supabase's audience field. All three records contain a verified company name, overview, target audience, public emails, and leadership names and roles.

| Domain | Evidence pages | Public emails | Leaders | Confidence | Reported tokens | Estimated USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| postman.com | 5 | 3 | 1 | 0.95 | 6,736 | $0.002476 |
| supabase.com | 6 | 5 | 4 | 1.00 | 5,781 | $0.002245 |
| vapi.ai | 6 | 1 | 1 | 1.00 | 6,767 | $0.002473 |

Every record is partial because the evidence did not verify a LinkedIn profile for any extracted leader. The original Supabase company-page read error remains in the record. Groq rate-limited some requests, and the retry respected the provider's delay. The final export tracks 19,284 reported tokens and an estimated $0.007193 for the calls represented in the records, excluding earlier troubleshooting. Estimates apply the published uncached input and output rates of $0.33 and $0.71 per million tokens. [Groq model pricing](https://console.groq.com/docs/model/openai/gpt-oss-120b)

The full suite passed 28 tests, including all 23 existing tests and five additional mocked pipeline tests. The exported records passed Pydantic validation and a citation-by-citation check against the saved evidence.

## Limitations and future work

Highly dynamic or access-controlled sites can yield sparse evidence. JavaScript that depends on external assets, blocked requests, or more than the render budget can be incomplete. Public emails are syntax-checked and matched to page evidence. Deliverability and account ownership are outside this workflow. Quote matching confirms that text was observed. Selecting the right speaker, employer, or intended audience still requires context, especially on testimonial and conference pages. A missing LinkedIn URL means no person-to-profile link was verified in the supplied evidence. Optional automated external search remains future work.

The submission includes the reviewed `output/output.json`, which contains public website excerpts, company contact addresses, and public leadership details. The ignore rules exclude `.env`, browser binaries in the project virtual environment, private logs, and local rerun files.

## Web dashboard and API

Run locally from the project directory after installing the dependencies and Chromium above.

```powershell
& $python -m uvicorn app.web:app --host 127.0.0.1 --port 8000 --env-file .env
```

If you want to preview the dashboard without an API key or a .env file, omit --env-file .env. Open http://127.0.0.1:8000 for the dashboard or http://127.0.0.1:8000/docs for the API contract. The dashboard loads the audited submission output while live access is unconfigured.

| Endpoint | What it returns |
| --- | --- |
| GET / | Interactive dashboard |
| GET /health | Provider configuration, approved domains, and service availability |
| POST /api/enrich | Validated company records for a JSON body such as {"domains":["postman.com","vapi.ai"]} |
| GET /api/results | The latest result in this process, or the reviewed submission on startup. Returns 404 if neither is available. |

The API accepts up to three approved bare hostnames, one active job at a time, and a 4 KiB JSON body. A job has a 90-second time budget and visits up to four candidate pages per domain. A provider or crawl failure can yield an individual failed record. Requests that cannot be processed receive an HTTP error. The service resolves each outbound destination, rejects nonpublic IPv4 addresses and requires an IPv4 DNS record, and pins connections to an approved address while retaining the hostname for TLS. Chromium receives website resources through the checked HTTP client. Live results are shared public-company research and kept in memory until restart. The submission JSON remains on disk and is never overwritten by the API.

## Deploy on Render

Create a [Render Blueprint](https://render.com/docs/infrastructure-as-code) from the GitHub repository and select its default branch. The included render.yaml defines a Docker Web Service, a free plan, and the /health health check. To configure it manually, choose **Web Service** with the **Docker** runtime and the repository root as the root directory. Render builds the Dockerfile and starts its CMD automatically. The Dockerfile installs Linux Chromium and its system dependencies and runs one Uvicorn worker on Render's PORT. No separate native build or start command is needed. [Render Docker deployments](https://render.com/docs/docker)

For a local Linux-container build and launch:

```powershell
docker build -t lead-enrichment .
docker run --rm -p 127.0.0.1:8000:10000 lead-enrichment
```

Set the following in **Dashboard → Environment**, or supply them when prompted by the Blueprint. Production uses environment variables directly.

| Variable | Configuration |
| --- | --- |
| LLM_PROVIDER | groq by default. Use openai for OpenAI. |
| GROQ_API_KEY | Secret for Groq. Paste the key into Render's environment editor. |
| OPENAI_API_KEY | Secret required only with LLM_PROVIDER=openai. |
| ENRICHMENT_ACCESS_TOKEN | Separate long random secret for POST /api/enrich. Enter this access token in the UI or send it as a bearer token. Do not share the LLM provider key with dashboard users. |
| REQUIRE_ENRICHMENT_TOKEN | true in Render. Keeps live access off until an access token is configured. |
| ENRICHMENT_DOMAINS | Optional comma-separated allowlist. Defaults to postman.com,supabase.com,vapi.ai. |
| LLM_MODEL | Optional provider model override. |
| LLM_INPUT_USD_PER_MILLION, LLM_OUTPUT_USD_PER_MILLION | Optional pricing for the selected model to enable estimated costs. |
| PLAYWRIGHT_BROWSERS_PATH | Already set in the image. Keep its image default. |

After Render reports a successful deploy, open the public URL and check /health for llm_configured and enrichment_enabled. Check /api/results for the submission records. Run an authorized enrichment for one domain and check the record's status, sources, and provider usage. On failure, open the service's **Events** and **Logs** tabs for build and runtime details. Free instances can cold-start, and upstream sites or provider quotas can delay or limit live enrichment. [Render health checks](https://render.com/docs/health-checks)
