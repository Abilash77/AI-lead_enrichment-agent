import asyncio
import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from app import web
from app.crawler import Crawl
from app.main import process_evidence


@pytest.fixture
def client(monkeypatch):
    for key in ("LLM_PROVIDER", "GROQ_API_KEY", "ENRICHMENT_ACCESS_TOKEN",
                "REQUIRE_ENRICHMENT_TOKEN", "ENRICHMENT_DOMAINS", "APP_ALLOWED_HOSTS"):
        monkeypatch.delenv(key, raising=False)
    with TestClient(web.create_app()) as instance:
        yield instance


def test_health_and_homepage(client):
    assert client.get("/health").json()["llm_configured"] is False
    homepage = client.get("/")
    assert homepage.status_code == 200
    assert "AI Lead Enrichment Agent" in homepage.text
    assert client.get("/static/app.js").status_code == 200
    results = client.get("/api/results").json()
    assert results["source"] == "submission"
    assert len(results["results"]) == 3


@pytest.mark.parametrize("domains", [
    [], ["a.com", "b.com", "c.com", "d.com"], [123], ["http://127.0.0.1/"],
    ["169.254.169.254"], ["foo.local"], ["postman.com.evil.com"],
    ["postman.com:443"], ["vapi.ai/"], ["localhost"],
])
def test_invalid_domains(client, domains):
    assert client.post("/api/enrich", json={"domains": domains}).status_code == 422


def test_request_limits_and_missing_configuration(client):
    assert client.post("/api/enrich", content="wrong").status_code == 415
    assert client.post("/api/enrich", json={"domains": ["x" * 4096]}).status_code == 413
    assert client.post("/api/enrich", json={"domains": ["postman.com"]}).status_code == 503
    assert client.post("/api/enrich", json={"companies": ["postman.com"]}).status_code == 422


def test_missing_results(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web, "SAMPLE", tmp_path / "missing.json")
    with TestClient(web.create_app()) as empty:
        assert empty.get("/api/results").status_code == 404


def test_access_token_and_per_domain_pipeline_errors(client, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-placeholder")
    monkeypatch.setenv("ENRICHMENT_ACCESS_TOKEN", "demo-placeholder")

    async def fake_run(settings, *, transport, offline_browser):
        assert settings.domains == ("postman.com", "vapi.ai")
        assert isinstance(transport, web.PublicNetwork)
        assert offline_browser is True
        async with httpx.AsyncClient() as http:
            return [await process_evidence(domain, http, settings,
                                           Crawl(errors=["HTTP 403"]), [])
                    for domain in settings.domains]

    monkeypatch.setattr(web, "run", fake_run)
    with TestClient(web.create_app()) as protected:
        payload = {"domains": ["www.postman.com", "vapi.ai"]}
        assert protected.post("/api/enrich", json=payload).status_code == 401
        response = protected.post("/api/enrich", json=payload,
                                  headers={"Authorization": "Bearer demo-placeholder"})
        assert response.status_code == 200
        assert [row["extraction_status"] for row in response.json()["results"]] == ["failed", "failed"]
        assert protected.get("/api/results").json()["source"] == "live"


@pytest.mark.parametrize("exception, status", [(RuntimeError("secret"), 502), (TimeoutError(), 504)])
def test_api_error_response_sanitizes_details(client, monkeypatch, exception, status):
    monkeypatch.setenv("GROQ_API_KEY", "test-placeholder")

    async def fail(*args, **kwargs):
        raise exception

    monkeypatch.setattr(web, "run", fail)
    with TestClient(web.create_app()) as active:
        result = active.post("/api/enrich", json={"domains": ["postman.com"]})
        assert result.status_code == status
        assert "secret" not in result.text
        assert active.get("/api/results").json()["source"] == "submission"


def test_llm_failure_and_website_failure_are_returned_per_domain(client, monkeypatch):
    from app.llm import ExtractionError
    from app import main
    from app.extractor import extract

    monkeypatch.setenv("GROQ_API_KEY", "test-placeholder")

    async def fail_llm(*args):
        raise ExtractionError("Provider returned HTTP 503")

    async def fake_crawl(domain, *args):
        if domain == "vapi.ai":
            return Crawl(errors=["HTTP 403"])
        return Crawl([extract("<h1>Postman</h1>", f"https://{domain}/", 100).evidence])

    monkeypatch.setattr(main, "enrich_grounded", fail_llm)
    monkeypatch.setattr(main, "crawl", fake_crawl)
    with TestClient(web.create_app()) as active:
        response = active.post("/api/enrich", json={"domains": ["postman.com", "vapi.ai"]})
        assert response.status_code == 200
        one, two = response.json()["results"]
        assert "Provider returned HTTP 503" in one["errors"]
        assert "HTTP 403" in two["errors"]


def test_transport_pins_public_dns_and_rejects_private_resolution(monkeypatch):
    async def scenario():
        async def resolve(host, port, **kwargs):
            address = "127.0.0.1" if host.startswith("private.") else "93.184.215.14"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

        captured = []

        def capture(request):
            captured.append(request)
            return httpx.Response(200, text="ok")

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        network = web.PublicNetwork(("postman.com",))
        await network.transport.aclose()
        network.transport = httpx.MockTransport(capture)
        async with httpx.AsyncClient(transport=network) as client:
            response = await client.get("https://www.postman.com/")
            assert response.request.url.host == "www.postman.com"
            assert captured[0].url.host == "93.184.215.14"
            assert captured[0].headers["host"] == "www.postman.com"
            assert captured[0].extensions["sni_hostname"] == "www.postman.com"
            for url in ("http://169.254.169.254/", "https://private.postman.com/",
                        "http://api.groq.com/", "https://www.postman.com:8443/"):
                with pytest.raises(httpx.ConnectError):
                    await client.get(url)
        assert len(captured) == 1

    asyncio.run(scenario())
