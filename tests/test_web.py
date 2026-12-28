import asyncio
import socket
import csv
import io
from threading import Event
from time import monotonic, sleep

import httpx
import pytest
from fastapi.testclient import TestClient

from app import web
from app.crawler import Crawl
from app.main import process_evidence


@pytest.fixture
def client(monkeypatch):
    for key in ("LLM_PROVIDER", "GROQ_API_KEY", "OPENAI_API_KEY", "ENRICHMENT_ACCESS_TOKEN",
                "REQUIRE_ENRICHMENT_TOKEN", "ENRICHMENT_DOMAINS", "APP_ALLOWED_HOSTS",
                "FRONTEND_ORIGINS", "ENRICHMENT_JOB_DB", "ENRICHMENT_DAILY_JOBS"):
        monkeypatch.delenv(key, raising=False)
    with TestClient(web.create_app()) as instance:
        yield instance


def wait_for_job(client, path, status, headers=None):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        job = response.json()
        if job["status"] == status:
            return job
        sleep(0.01)
    pytest.fail(f"Expected job status {status}, got {job}")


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

    async def fake_run(settings, *, transport, offline_browser, progress):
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
        assert response.status_code == 202
        path = response.headers["Location"]
        assert protected.get(path).status_code == 401
        headers = {"Authorization": "Bearer demo-placeholder"}
        wait_for_job(protected, path, "completed", headers)
        result = protected.get(path + "/results", headers=headers)
        assert [row["extraction_status"] for row in result.json()["results"]] == ["failed", "failed"]
        assert protected.get("/api/results", headers=headers).json()["source"] == "live"
        assert protected.get("/api/results").json()["source"] == "submission"


@pytest.mark.parametrize("exception, message", [
    (RuntimeError("secret"), "Enrichment could not complete"),
    (TimeoutError(), "Enrichment reached the 90-second limit. Try fewer domains."),
])
def test_api_error_response_sanitizes_details(client, monkeypatch, exception, message):
    monkeypatch.setenv("GROQ_API_KEY", "test-placeholder")

    async def fail(*args, **kwargs):
        raise exception

    monkeypatch.setattr(web, "run", fail)
    with TestClient(web.create_app()) as active:
        result = active.post("/api/enrich", json={"domains": ["postman.com"]})
        assert result.status_code == 202
        path = result.headers["Location"]
        job = wait_for_job(active, path, "failed")
        assert job["error"] == message
        assert "secret" not in str(job)
        assert active.get(path + "/results").status_code == 409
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
        assert response.status_code == 202
        path = response.headers["Location"]
        wait_for_job(active, path, "completed")
        one, two = active.get(path + "/results").json()["results"]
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


def test_job_progress_exports_and_restart(client, monkeypatch, tmp_path):
    from app.main import OUTPUT
    from app.jobs import csv_export

    monkeypatch.setenv("GROQ_API_KEY", "test-placeholder")
    monkeypatch.setenv("ENRICHMENT_JOB_DB", str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("ENRICHMENT_DAILY_JOBS", "1")
    release = Event()
    baseline = OUTPUT.validate_json(web.SAMPLE.read_bytes())[0]

    async def fake_run(settings, *, transport, offline_browser, progress):
        progress("postman.com", "crawling")
        if not await asyncio.to_thread(release.wait, 5):
            raise RuntimeError("test job was not released")
        progress("postman.com", "extracting")
        return [baseline]

    monkeypatch.setattr(web, "run", fake_run)
    with TestClient(web.create_app()) as active:
        payload = {"domains": ["postman.com"]}
        response = active.post("/api/enrich", json=payload)
        assert response.status_code == 202
        path = response.headers["Location"]
        try:
            job = wait_for_job(active, path, "running")
            assert job["domains"] == [{"domain": "postman.com", "stage": "crawling"}]
            assert active.get(path + "/results").status_code == 409
            assert active.post("/api/enrich", json=payload).status_code == 429
        finally:
            release.set()
        wait_for_job(active, path, "completed")
        result = active.get(path + "/results").json()["results"][0]
        assert result["company_name"] == baseline.company_name
        assert result["ideal_customer_profile"] is None
        assert "ideal_customer_profile" in result["missing_information"]
        json_file = active.get(path + "/export?format=json")
        assert json_file.json() == [result]
        assert "attachment" in json_file.headers["content-disposition"]
        csv_file = active.get(path + "/export?format=csv")
        rows = list(csv.DictReader(io.StringIO(csv_file.text)))
        assert rows[0]["domain"] == "postman.com"
        assert rows[0]["company_name"] == baseline.company_name
        assert active.get(path + "/export?format=xml").status_code == 422
        dangerous = baseline.model_copy(update={"company_name": "=SUM(1)"})
        assert list(csv.DictReader(io.StringIO(csv_export([dangerous]))))[0]["company_name"] == "'=SUM(1)"
    with TestClient(web.create_app()) as restarted:
        assert restarted.get(path + "/results").json()["results"][0] == result
        assert restarted.post("/api/enrich", json=payload).status_code == 429


def test_pages_cors_and_job_lookup(client):
    response = client.options("/api/enrich", headers={
        "Origin": "https://abilash77.github.io", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "Authorization,Content-Type",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://abilash77.github.io"
    assert client.get("/api/jobs/f9047bac-843c-4d47-8476-7ad2811e050e").status_code == 404
    assert client.get("/api/jobs/not-a-job-id").status_code == 422
