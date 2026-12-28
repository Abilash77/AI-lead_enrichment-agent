import json

import pytest
from pydantic import ValidationError

from app.schemas import CompanyIntelligence, Leadership


def record(**updates):
    data = dict(domain="example.com", company_name=None, company_overview=None,
                target_audience=[], contact_emails=[], leadership_team=[],
                data_confidence_score=0.0, sources=[], missing_information=["company_name"],
                extraction_status="failed", errors=[], website_evidence=[],
                usage=dict(model=None))
    return CompanyIntelligence.model_validate_json(json.dumps(data | updates))


@pytest.mark.parametrize("updates", [
    {"contact_emails": ["bad@"]}, {"data_confidence_score": -0.01},
    {"data_confidence_score": 1.01}, {"sources": ["not a url"]},
    {"extraction_status": "maybe"}, {"extra": True},
])
def test_rejects_invalid_records(updates):
    with pytest.raises(ValidationError):
        record(**updates)


@pytest.mark.parametrize("value", [0.0, 1.0])
def test_score_boundaries(value):
    assert record(data_confidence_score=value).data_confidence_score == value


@pytest.mark.parametrize("url", [None, "https://www.linkedin.com/in/person"])
def test_linkedin_profile(url):
    person = Leadership(name="Example Person", role="CEO", linkedin_url=url,
                        source_url="https://example.com/about")
    assert (str(person.linkedin_url) if person.linkedin_url else None) == url


@pytest.mark.parametrize("url", [
    "https://linkedin.com/company/test", "https://linkedin.com.evil.test/in/person",
    "https://www.linkedin.com/in/", "missing",
])
def test_rejects_non_profile_urls(url):
    with pytest.raises(ValidationError):
        Leadership(name="Example Person", role="CEO", linkedin_url=url,
                   source_url="https://example.com")
