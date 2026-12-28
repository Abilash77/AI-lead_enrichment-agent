import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.crawler import Crawl
from app.grounding import ModelSelection, ground
from app.llm import AuthenticationError
from app.main import OUTPUT, export, process_evidence, run_saved
from app.schemas import Evidence


URL = "https://example.com/about"


def evidence():
    return Evidence(
        url=URL, title="About Example", description="", headings=[],
        text="Example builds developer tools. Built for engineering teams. "
             "Alex Sample, Example's CEO, leads the team.",
        emails=["team@example.com"], linkedin_urls=["https://www.linkedin.com/in/other-person"],
    )


def response():
    return {
        "company_name": {"name": "Example", "quote": "About Example", "source_url": URL},
        "overview": [{"quote": "Example builds developer tools.", "source_url": URL}],
        "target_audience": [{"quote": "engineering teams", "source_url": URL}],
        "contact_emails": [{"email": "team@example.com", "source_url": URL}],
        "leadership_team": [{
            "name": "Alex Sample", "role": "CEO", "source_url": URL,
            "quote": "Alex Sample, Example's CEO, leads the team.",
            "linkedin_url": "https://www.linkedin.com/in/other-person",
        }],
    }


def test_grounding_discards_fabricated_quotes_and_unassociated_profiles():
    data = response()
    data["overview"].append({"quote": "Example is based in Tokyo.", "source_url": URL})
    data["target_audience"].append({"quote": "engineering teams", "source_url": "https://other.com"})
    data["contact_emails"].append({"email": "invented@example.com", "source_url": URL})
    data["leadership_team"].append(dict(data["leadership_team"][0], role="CFO"))
    verified = ground(ModelSelection.model_validate(data), [evidence()])
    assert verified.findings.company_overview == "Example builds developer tools."
    assert verified.findings.target_audience == ["engineering teams"]
    assert verified.findings.contact_emails == ["team@example.com"]
    assert len(verified.findings.leadership_team) == 1
    assert verified.findings.leadership_team[0].linkedin_url is None
    assert len(verified.warnings) == 5
    assert len(verified.citations) == 5
    assert all(str(citation.source_url) == URL for citation in verified.citations)


def test_grounded_response_keeps_explicit_person_to_profile_link():
    data = response()
    profile = data["leadership_team"][0]["linkedin_url"]
    excerpt = f"Alex Sample, Example's CEO, LinkedIn: {profile}"
    data["leadership_team"][0]["quote"] = excerpt
    page = evidence().model_copy(update={"text": evidence().text + " " + excerpt})
    verified = ground(ModelSelection.model_validate(data), [page])
    assert str(verified.findings.leadership_team[0].linkedin_url) == profile
    assert verified.citations[-1].field == "linkedin_url"


def test_saved_evidence_run_exports_verified_findings_and_actual_usage(tmp_path):
    async def scenario():
        path = tmp_path / "output.json"
        async with httpx.AsyncClient() as offline:
            previous = await process_evidence(
                "example.com", offline, Settings(), Crawl([evidence()], ["Some page timed out"]),
                ["Missing GROQ_API_KEY"],
            )
        export([previous], path)

        def handler(request):
            assert request.url.host == "api.groq.com"
            assert request.headers["Authorization"] == "Bearer mock-key"
            sent = json.loads(request.content)
            assert json.loads(sent["messages"][1]["content"])[0]["url"] == URL
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(response())}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
            })

        settings = Settings(domains=("example.com", "another.com"), api_key="mock-key",
                            evidence_input=path, input_rate=0.33, output_rate=0.71)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            records = await run_saved(settings, client)
        export(records, path)
        fact, absent = OUTPUT.validate_json(path.read_bytes())
        assert fact.company_name == "Example"
        assert fact.extraction_status == "partial"
        assert fact.data_confidence_score == 0.85
        assert fact.missing_information == ["leadership_linkedin_urls"]
        assert fact.crawl_errors == ["Some page timed out"]
        assert "Missing GROQ_API_KEY" not in fact.errors
        assert len(fact.finding_citations) == 5
        assert fact.usage.total_tokens == 600
        assert fact.usage.estimated_cost_usd == pytest.approx(0.000236)
        assert absent.extraction_status == "failed"
        assert absent.usage.requests == 0

    asyncio.run(scenario())


def test_invalid_key_stops_a_saved_run_without_changing_export(tmp_path):
    async def scenario():
        path = tmp_path / "output.json"
        async with httpx.AsyncClient() as offline:
            old = await process_evidence("example.com", offline, Settings(), Crawl([evidence()]), [])
        export([old], path)
        original = path.read_bytes()
        requests = []

        def handler(request):
            requests.append(request.url)
            return httpx.Response(401, text="untrusted response body")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            no_key = Settings(domains=("example.com", "another.com"), evidence_input=path)
            with pytest.raises(AuthenticationError, match="Missing GROQ_API_KEY"):
                await run_saved(no_key, client)
            assert not requests
            invalid = Settings(domains=no_key.domains, evidence_input=path, api_key="mock-key")
            with pytest.raises(AuthenticationError, match="HTTP 401"):
                await run_saved(invalid, client)
        assert len(requests) == 1
        assert path.read_bytes() == original

    asyncio.run(scenario())

def test_ideal_customer_profile_requires_matching_evidence():
    data = response()
    data["ideal_customer_profile"] = {"quote": "Built for engineering teams.", "source_url": URL}
    result = ground(ModelSelection.model_validate(data), [evidence()])
    assert result.findings.ideal_customer_profile == "Built for engineering teams."
    assert any(c.field == "ideal_customer_profile" and str(c.source_url) == URL
               for c in result.citations)
    data["ideal_customer_profile"]["quote"] = "Built for banks."
    result = ground(ModelSelection.model_validate(data), [evidence()])
    assert result.findings.ideal_customer_profile is None
    assert "Discarded ICP without a matching quotation" in result.warnings
