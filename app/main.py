import asyncio
import json
import logging
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import httpx
from playwright.async_api import Browser, Error as PlaywrightError, async_playwright
from pydantic import TypeAdapter, ValidationError

from .browser import USER_AGENT
from .config import Settings, parse_settings
from .cost_tracker import CostTracker
from .crawler import Crawl, crawl
from .llm import AuthenticationError, ExtractionError, enrich_grounded
from .schemas import CompanyIntelligence, Findings
from .scoring import missing, score
from .utils import internal

LOG = logging.getLogger(__name__)
OUTPUT = TypeAdapter(list[CompanyIntelligence])
PipelineStage = Literal["crawling", "extracting", "complete", "partial", "failed"]
Progress = Callable[[str, PipelineStage], None]


async def process(domain: str, client: httpx.AsyncClient, browser: Browser | None,
                  settings: Settings, setup_errors: list[str],
                  progress: Progress | None = None) -> CompanyIntelligence:
    LOG.info("domain=%s event=processing", domain)
    if progress:
        progress(domain, "crawling")
    try:
        result = await crawl(domain, client, browser, settings)
    except Exception as exc:
        LOG.exception("domain=%s event=crawl_failed", domain)
        result = Crawl(errors=[f"Unexpected crawl error ({type(exc).__name__})"])
    return await process_evidence(domain, client, settings, result, setup_errors, progress=progress)


async def process_evidence(
    domain: str, client: httpx.AsyncClient, settings: Settings, result: Crawl,
    setup_errors: list[str], *, stop_on_auth: bool = False, progress: Progress | None = None,
) -> CompanyIntelligence:
    tracker = CostTracker(settings.model, settings.input_rate, settings.output_rate)
    findings = Findings(company_name=None, company_overview=None, target_audience=[],
                        contact_emails=[], leadership_team=[], sources=[])
    errors = list(setup_errors)
    errors.extend(result.errors)
    used_pages = result.context(settings.context_chars)
    if not result.pages:
        errors.append("No usable public website pages retrieved")
    elif not used_pages:
        errors.append("No usable page fits the LLM context budget")
    citations = []
    if settings.api_key and used_pages:
        if progress:
            progress(domain, "extracting")
        try:
            verified = await enrich_grounded(client, settings, used_pages, tracker)
            findings = verified.findings
            citations = verified.citations
            errors.extend(verified.warnings)
        except AuthenticationError as exc:
            if stop_on_auth:
                raise
            errors.append(str(exc))
        except ExtractionError as exc:
            errors.append(str(exc))
    gaps = missing(findings)
    if any(person.linkedin_url is None for person in findings.leadership_team):
        gaps.append("leadership_linkedin_urls")
    if not result.pages or (settings.api_key and not citations):
        status = "failed"
    else:
        status = "partial" if gaps else "success"
    LOG.log(logging.WARNING if status != "success" else logging.INFO,
            "domain=%s event=finished status=%s pages=%s errors=%s",
            domain, status, len(result.pages), len(errors))
    return CompanyIntelligence(
        **dict(findings), domain=domain, data_confidence_score=score(findings, used_pages),
        missing_information=gaps, extraction_status=status, errors=errors,
        website_evidence=result.pages, usage=tracker.report(), finding_citations=citations,
        crawl_errors=result.errors,
    )


def export(records: list[CompanyIntelligence], destination: Path) -> None:
    payload = json.dumps([record.model_dump(mode="json") for record in records],
                         ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    OUTPUT.validate_json(payload)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     prefix=".enrichment-", delete=False) as handle:
        temp_path = Path(handle.name)
        handle.write(payload)
    try:
        os.replace(temp_path, destination)
    finally:
        temp_path.unlink(missing_ok=True)


def load_evidence(path: Path) -> dict[str, Crawl]:
    crawls = {}
    for row in OUTPUT.validate_json(path.read_bytes()):
        if row.domain in crawls:
            raise ValueError(f"Duplicate domain in evidence input: {row.domain}")
        if any(not internal(str(page.url), row.domain) for page in row.website_evidence):
            raise ValueError(f"Out-of-scope page in evidence input for {row.domain}")
        previous_errors = row.crawl_errors
        if previous_errors is None:
            previous_errors = [error for error in row.errors if not error.startswith("Missing ")]
        crawls[row.domain] = Crawl(row.website_evidence, previous_errors)
    return crawls


async def run_saved(settings: Settings, client: httpx.AsyncClient) -> list[CompanyIntelligence]:
    if not settings.api_key:
        raise AuthenticationError(
            f"Missing {settings.provider.upper()}_API_KEY. Configure it in .env or the environment."
        )
    if settings.evidence_input is None:
        raise ValueError("Evidence input path required")
    crawls = load_evidence(settings.evidence_input)
    records = []
    for domain in settings.domains:
        LOG.info("domain=%s event=using_saved_evidence", domain)
        crawl_result = crawls.get(domain, Crawl(errors=["Domain absent from saved evidence"]))
        records.append(await process_evidence(
            domain, client, settings, crawl_result, [], stop_on_auth=True,
        ))
    return records


async def run(settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
              offline_browser: bool = False, progress: Progress | None = None) -> list[CompanyIntelligence]:
    errors = []
    if not settings.api_key:
        errors.append(f"Missing {settings.provider.upper()}_API_KEY. "
                      "Configure it in .env to enable LLM extraction.")
        LOG.warning("event=llm_setup_required detail=%s", errors[-1])

    async with httpx.AsyncClient(timeout=settings.timeout,
                                 headers={"User-Agent": USER_AGENT},
                                 transport=transport, trust_env=transport is None) as client:
        if settings.evidence_input is not None:
            return await run_saved(settings, client)

        async def run_domains(browser: Browser | None) -> list[CompanyIntelligence]:
            gate = asyncio.Semaphore(2)

            async def limited(domain: str) -> CompanyIntelligence:
                async with gate:
                    record = await process(domain, client, browser, settings, errors, progress)
                    if progress:
                        status = record.extraction_status
                        if status == "success" and record.ideal_customer_profile is None:
                            status = "partial"
                        progress(domain, "complete" if status == "success" else status)
                    return record

            return await asyncio.gather(*(limited(domain) for domain in settings.domains))

        try:
            play = await async_playwright().start()
        except (PlaywrightError, OSError) as exc:
            errors.append(f"Playwright unavailable ({type(exc).__name__}). Using HTTP HTML.")
            LOG.warning("event=browser_unavailable detail=%s", errors[-1])
            return await run_domains(None)
        try:
            try:
                browser_args = [
                    "--host-resolver-rules=MAP * ~NOTFOUND",
                    "--proxy-server=http://127.0.0.1:1",
                    "--proxy-bypass-list=<-loopback>",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                ] if offline_browser else []
                browser = await play.chromium.launch(headless=True, channel=settings.browser_channel,
                                                     args=browser_args)
            except PlaywrightError:
                errors.append("Chromium unavailable. Run python -m playwright install chromium. Using HTTP HTML.")
                LOG.warning("event=browser_unavailable detail=%s", errors[-1])
                return await run_domains(None)
            try:
                return await run_domains(browser)
            finally:
                try:
                    await browser.close()
                except PlaywrightError:
                    LOG.warning("event=browser_close_failed")
        finally:
            await play.stop()


def main() -> int:
    settings = parse_settings()
    Path("logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler("logs/enrichment.log", encoding="utf-8")])
    for logger in ("httpx", "trafilatura"):
        logging.getLogger(logger).setLevel(logging.WARNING)
    LOG.info("event=starting app=lead_enrichment")
    try:
        records = asyncio.run(run(settings))
    except (AuthenticationError, OSError, ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            LOG.error("event=run_aborted detail=Saved evidence failed schema validation")
        else:
            LOG.error("event=run_aborted detail=%s", exc)
        return 2
    export(records, settings.output)
    LOG.info("event=exported output=%s records=%s", settings.output, len(records))
    return 0 if all(record.extraction_status == "success" for record in records) else 1


if __name__ == "__main__":
    raise SystemExit(main())
