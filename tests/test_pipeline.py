import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.cost_tracker import CostTracker
from app.crawler import Crawl, crawl
from app.extractor import extract
from app.llm import RetryableExtraction, enrich, validate
from app.main import OUTPUT, export, process


def findings():
    return {"company_name": "Example", "company_overview": "Example makes developer tools.",
            "target_audience": ["Developers"], "contact_emails": [], "leadership_team": [],
            "sources": ["https://example.com/"]}


def test_provider_retries_invalid_json_and_reports_usage():
    async def scenario():
        attempts = 0

        def handler(request):
            nonlocal attempts
            attempts += 1
            assert request.headers["authorization"] == "Bearer mock-key"
            content = "not JSON" if attempts == 1 else json.dumps(findings())
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                            "usage": {"prompt_tokens": 10,
                                                      "completion_tokens": 5, "total_tokens": 15}})

        settings = Settings(api_key="mock-key")
        tracker = CostTracker(settings.model, 1, 2)
        page = extract("<h1>Example</h1><p>Developer tools for developers.</p>",
                       "https://example.com/", 1000).evidence
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await enrich(client, settings, [page], tracker)
        assert result.company_name == "Example"
        assert tracker.report().total_tokens == 30
        assert tracker.report().estimated_cost_usd == pytest.approx(0.00004)

    asyncio.run(scenario())


def test_rejects_unobserved_email():
    page = extract("<h1>Example</h1>", "https://example.com/", 1000).evidence
    with pytest.raises(RetryableExtraction, match="email"):
        validate(json.dumps(findings() | {"contact_emails": ["fake@example.com"]}), [page])


def test_failed_site_does_not_prevent_partial_record_and_export(tmp_path):
    async def scenario():
        def handler(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            if request.url.host == "blocked.example":
                return httpx.Response(403)
            return httpx.Response(200, text="<h1>Example</h1><p>Developer tools.</p>", headers={"content-type": "text/html"})

        settings = Settings(delay=0, max_pages=1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            results = await asyncio.gather(*(
                process(domain, client, None, settings, ["Missing API key"])
                for domain in ("blocked.example", "example.com")
            ))
        assert [record.extraction_status for record in results] == ["failed", "partial"]
        assert "HTTP 403" in results[0].errors[1]
        assert results[1].website_evidence and results[1].company_name is None
        destination = tmp_path / "output.json"
        export(results, destination)
        assert OUTPUT.validate_json(destination.read_text(encoding="utf-8")) == results

    asyncio.run(scenario())


def test_robots_disallow_and_cross_domain_redirect():
    async def scenario():
        seen = []

        def handler(request):
            seen.append(str(request.url))
            if request.url.path == "/robots.txt":
                rules = "User-agent: *\nDisallow: /" if request.url.host == "blocked.example" else ""
                return httpx.Response(200, text=rules)
            assert request.url.host != "third-party.example"
            return httpx.Response(302, headers={"Location": "https://third-party.example/"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            settings = Settings(delay=0, max_pages=1)
            blocked = await crawl("blocked.example", client, None, settings)
            redirected = await crawl("example.com", client, None, settings)
        assert not blocked.pages and "Disallowed" in blocked.errors[0]
        assert not redirected.pages and "outside" in redirected.errors[0]
        assert len(seen) == 3

    asyncio.run(scenario())


def test_context_budget_counts_json_encoding():
    page = extract("<h1>Example</h1><p>" + "é" * 100 + "</p>",
                   "https://example.com/", 1000).evidence
    selected = Crawl(pages=[page]).context(360)
    assert selected
    assert len(json.dumps([item.model_dump(mode="json") for item in selected])) <= 360



def test_compressed_responses_are_decoded_once():
    import gzip

    async def scenario():
        def handler(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, stream=httpx.ByteStream(gzip.compress(b"<h1>Example</h1>")),
                                  headers={"content-type": "text/html", "content-encoding": "gzip"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await crawl("example.com", client, None, Settings(delay=0, max_pages=1))
        assert result.pages and result.pages[0].text == "Example"

    asyncio.run(scenario())
