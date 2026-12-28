import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager
from math import isfinite
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError, field_validator
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import DEFAULT_DOMAINS, Settings
from .jobs import Job, JobStore, ResultSet, Stage, csv_export
from .main import OUTPUT, run
from .public_network import PublicNetwork
from .schemas import Record
from .utils import domain_name

LOG = logging.getLogger(__name__)
ASSETS = Path(__file__).with_name("static")
SAMPLE = Path(__file__).resolve().parent.parent / "output" / "output.json"
MAX_BODY = 4096
JOB_TIMEOUT = 90
MAX_DOMAINS = 3
PAGES_ORIGIN = "https://abilash77.github.io"


class EnrichRequest(Record):
    domains: list[str] = Field(min_length=1, max_length=MAX_DOMAINS)

    @field_validator("domains")
    @classmethod
    def public_domains(cls, domains: list[str]) -> list[str]:
        normalized = []
        for value in domains:
            if not value or len(value) > 253 or any(char in value for char in "/:@?#\\"):
                raise ValueError("Enter hostnames without paths, ports, or schemes")
            name = domain_name(value)
            if (name.endswith((".localhost", ".local", ".internal", ".test", ".example",
                               ".invalid", ".onion", ".home", ".lan"))
                    or any(len(label) > 63 for label in name.split("."))):
                raise ValueError("Enter a public hostname")
            normalized.append(name)
        return list(dict.fromkeys(normalized))


async def bounded_body(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "Request body exceeds 4 KiB")
        data.extend(chunk)
    return bytes(data)


def create_app() -> FastAPI:
    provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
    if provider not in {"groq", "openai"}:
        raise ValueError("LLM_PROVIDER must be groq or openai")
    key = os.getenv(f"{provider.upper()}_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL") or ("openai/gpt-oss-120b" if provider == "groq" else "gpt-4.1-mini")
    rates = []
    for variable in ("LLM_INPUT_USD_PER_MILLION", "LLM_OUTPUT_USD_PER_MILLION"):
        raw = os.getenv(variable, "").strip()
        rate = float(raw) if raw else None
        if rate is not None and (not isfinite(rate) or rate < 0):
            raise ValueError(f"{variable} must be finite and nonnegative")
        rates.append(rate)
    access_token = os.getenv("ENRICHMENT_ACCESS_TOKEN", "").strip()
    require_token = os.getenv("REQUIRE_ENRICHMENT_TOKEN", "").lower() == "true"
    domain_config = os.getenv("ENRICHMENT_DOMAINS", ",".join(DEFAULT_DOMAINS))
    allowed = () if domain_config.strip() == "*" else tuple(dict.fromkeys(
        EnrichRequest(domains=[domain.strip()]).domains[0] for domain in domain_config.split(",")
    ))
    job_limit = int(os.getenv("ENRICHMENT_DAILY_JOBS", "20"))
    if not 1 <= job_limit <= 200:
        raise ValueError("ENRICHMENT_DAILY_JOBS must be between 1 and 200")
    db_path = os.getenv("ENRICHMENT_JOB_DB", ":memory:")
    sample = ResultSet(source="submission", results=OUTPUT.validate_json(SAMPLE.read_bytes())) if SAMPLE.is_file() else None
    tasks: set[asyncio.Task[None]] = set()
    store: JobStore

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        nonlocal store
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        store = JobStore(db_path)
        try:
            yield
        finally:
            pending = list(tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            store.close()

    app = FastAPI(title="Autonomous AI Lead Enrichment Agent", lifespan=lifespan)
    origins = os.getenv("FRONTEND_ORIGINS", PAGES_ORIGIN)
    app.add_middleware(
        CORSMiddleware, allow_origins=[origin.strip() for origin in origins.split(",") if origin.strip()],
        allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"],
        expose_headers=["Content-Disposition", "Location", "Retry-After"],
    )
    allowed_hosts = os.getenv("APP_ALLOWED_HOSTS")
    if allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts.split(","))
    app.mount("/static", StaticFiles(directory=ASSETS), name="static")

    @app.get("/", include_in_schema=False)
    async def homepage():
        return FileResponse(ASSETS / "index.html", headers={
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        })

    @app.get("/health")
    async def health():
        return {"status": "ok", "provider": provider, "llm_configured": bool(key),
                "enrichment_enabled": bool(key and (access_token or not require_token)),
                "access_token_required": bool(access_token or require_token),
                "allowed_domains": allowed, "example_domains": DEFAULT_DOMAINS,
                "max_domains": MAX_DOMAINS, "busy": bool(tasks)}

    def authorized(authorization: str) -> bool:
        return not access_token or secrets.compare_digest(
            authorization.encode("utf-8"), f"Bearer {access_token}".encode("utf-8"),
        )

    def check_access(authorization: str) -> None:
        if require_token and not access_token:
            raise HTTPException(503, "Live enrichment access has not been configured")
        if not authorized(authorization):
            raise HTTPException(401, "A valid enrichment access token is required",
                                headers={"WWW-Authenticate": "Bearer"})

    def get_job(job_id: UUID) -> Job:
        job = store.get(str(job_id))
        if job is None:
            raise HTTPException(404, "Enrichment job not found or expired")
        return job

    def completed_results(job_id: UUID) -> ResultSet:
        job = get_job(job_id)
        if job.status != "completed":
            raise HTTPException(409, job.error or "Enrichment results are not ready")
        result = store.results(job.job_id)
        if result is None:
            raise HTTPException(404, "Enrichment results are no longer available")
        return result

    async def execute(job: Job, settings: Settings) -> None:
        progress = {item.domain: item for item in job.domains}

        def report(domain: str, stage: Stage) -> None:
            progress[domain].stage = stage
            store.put(job)

        try:
            job.status = "running"
            store.put(job)
            async with asyncio.timeout(JOB_TIMEOUT):
                records = await run(settings, transport=PublicNetwork(settings.domains),
                                    offline_browser=True, progress=report)
            for record in records:
                if record.ideal_customer_profile is None:
                    record.missing_information.append("ideal_customer_profile")
                    if record.extraction_status == "success":
                        record.extraction_status = "partial"
                state = record.extraction_status
                progress[record.domain].stage = "complete" if state == "success" else state
            store.finish(job, ResultSet(source="live", results=records))
        except TimeoutError:
            store.fail(job, f"Enrichment reached the {JOB_TIMEOUT}-second limit. Try fewer domains.")
        except asyncio.CancelledError:
            store.fail(job, "The service shut down during enrichment. Start a new job.")
            raise
        except Exception as exc:
            LOG.error("Hosted enrichment failed (%s)", type(exc).__name__)
            store.fail(job, "Enrichment could not complete")

    @app.get("/api/results", response_model=ResultSet)
    async def results(authorization: str = Header(default="")):
        latest = store.results() if authorized(authorization) else None
        if latest is None and sample is None:
            raise HTTPException(404, "No enrichment results available")
        return latest or sample

    @app.post("/api/enrich", response_model=Job, status_code=202, openapi_extra={
        "requestBody": {"required": True, "content": {
            "application/json": {"schema": EnrichRequest.model_json_schema()},
        }},
    })
    async def enrich(request: Request, response: Response, authorization: str = Header(default="")):
        check_access(authorization)
        if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
            raise HTTPException(415, "Use Content-Type: application/json")
        try:
            async with asyncio.timeout(5):
                payload = EnrichRequest.model_validate_json(await bounded_body(request))
        except TimeoutError as exc:
            raise HTTPException(408, "Request body timed out") from exc
        except ValidationError as exc:
            raise HTTPException(422, "Supply one to three valid public company hostnames") from exc
        if allowed and any(domain not in allowed for domain in payload.domains):
            raise HTTPException(422, "Use a hostname from the service's approved domains")
        if not key:
            raise HTTPException(503, "Live enrichment is unavailable until the provider is configured")
        if tasks:
            raise HTTPException(429, "An enrichment job is already running",
                                headers={"Retry-After": "10"})
        job = store.create(payload.domains, job_limit)
        if job is None:
            raise HTTPException(429, "The service reached its daily enrichment limit")
        settings = Settings(domains=tuple(payload.domains), provider=provider, model=model,
                            api_key=key, max_pages=4, timeout=12, context_chars=15500,
                            input_rate=rates[0], output_rate=rates[1])
        task = asyncio.create_task(execute(job, settings))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        response.headers["Location"] = f"/api/jobs/{job.job_id}"
        return job.model_copy(deep=True)

    @app.get("/api/jobs/{job_id}", response_model=Job)
    async def job_status(job_id: UUID, response: Response, authorization: str = Header(default="")):
        check_access(authorization)
        response.headers["Cache-Control"] = "no-store"
        return get_job(job_id)

    @app.get("/api/jobs/{job_id}/results", response_model=ResultSet)
    async def job_results(job_id: UUID, response: Response, authorization: str = Header(default="")):
        check_access(authorization)
        response.headers["Cache-Control"] = "no-store"
        return completed_results(job_id)

    @app.get("/api/jobs/{job_id}/export")
    async def export_job(job_id: UUID, format: Literal["json", "csv"] = "json",
                         authorization: str = Header(default="")):
        check_access(authorization)
        result = completed_results(job_id)
        content = OUTPUT.dump_json(result.results, indent=2) if format == "json" else csv_export(result.results)
        media_type = "application/json" if format == "json" else "text/csv"
        return Response(content, media_type=media_type, headers={
            "Content-Disposition": f'attachment; filename="lead-enrichment-{job_id}.{format}"',
            "Cache-Control": "no-store",
        })

    return app


app = create_app()
