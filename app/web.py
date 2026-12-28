import asyncio
import logging
import os
import secrets
from math import isfinite
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import DEFAULT_DOMAINS, Settings
from .main import OUTPUT, run
from .public_network import PublicNetwork
from .schemas import CompanyIntelligence, Record
from .utils import domain_name

LOG = logging.getLogger(__name__)
ASSETS = Path(__file__).with_name("static")
SAMPLE = Path(__file__).resolve().parent.parent / "output" / "output.json"
MAX_BODY = 4096
JOB_TIMEOUT = 90
MAX_DOMAINS = 3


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


class ResultSet(Record):
    source: str
    results: list[CompanyIntelligence]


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
    allowed = tuple(dict.fromkeys(
        EnrichRequest(domains=[domain.strip()]).domains[0]
        for domain in os.getenv("ENRICHMENT_DOMAINS", ",".join(DEFAULT_DOMAINS)).split(",")
    ))
    latest = None
    if SAMPLE.is_file():
        latest = ResultSet(source="submission", results=OUTPUT.validate_json(SAMPLE.read_bytes()))
    gate = asyncio.Lock()
    app = FastAPI(title="Autonomous AI Lead Enrichment Agent")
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
                "allowed_domains": allowed, "max_domains": MAX_DOMAINS, "busy": gate.locked()}

    @app.get("/api/results", response_model=ResultSet)
    async def results():
        if latest is None:
            raise HTTPException(404, "No enrichment results available")
        return latest

    @app.post("/api/enrich", response_model=ResultSet, openapi_extra={
        "requestBody": {"required": True, "content": {
            "application/json": {"schema": EnrichRequest.model_json_schema()},
        }},
    })
    async def enrich(request: Request, authorization: str = Header(default="")):
        nonlocal latest
        if require_token and not access_token:
            raise HTTPException(503, "Live enrichment access has not been configured")
        if access_token and not secrets.compare_digest(
            authorization.encode("utf-8"), f"Bearer {access_token}".encode("utf-8"),
        ):
            raise HTTPException(401, "A valid enrichment access token is required",
                                headers={"WWW-Authenticate": "Bearer"})
        if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
            raise HTTPException(415, "Use Content-Type: application/json")
        try:
            async with asyncio.timeout(5):
                payload = EnrichRequest.model_validate_json(await bounded_body(request))
        except TimeoutError as exc:
            raise HTTPException(408, "Request body timed out") from exc
        except ValidationError as exc:
            raise HTTPException(422, "Supply one to three valid public company hostnames") from exc
        if any(domain not in allowed for domain in payload.domains):
            raise HTTPException(422, "Use a hostname from the service's approved domains")
        if not key:
            raise HTTPException(503, "Live enrichment is unavailable until the provider is configured")
        if gate.locked():
            raise HTTPException(429, "An enrichment job is already running",
                                headers={"Retry-After": "10"})

        async with gate:
            settings = Settings(domains=tuple(payload.domains), provider=provider, model=model,
                                api_key=key, max_pages=4, timeout=12, context_chars=15500,
                                input_rate=rates[0], output_rate=rates[1])
            try:
                async with asyncio.timeout(JOB_TIMEOUT):
                    records = await run(settings, transport=PublicNetwork(settings.domains),
                                        offline_browser=True)
            except TimeoutError as exc:
                raise HTTPException(504, "Enrichment reached the 90-second limit. Try fewer domains.") from exc
            except Exception as exc:
                LOG.error("Hosted enrichment failed (%s)", type(exc).__name__)
                raise HTTPException(502, "Enrichment could not complete") from exc
            latest = ResultSet(source="live", results=records)
            return latest

    return app


app = create_app()
