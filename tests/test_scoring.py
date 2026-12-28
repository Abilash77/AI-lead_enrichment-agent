from app.schemas import Evidence, Findings
from app.scoring import missing, score


def test_score_requires_evidence_and_populated_fields():
    page = Evidence(url="https://example.com", title="Example", description="",
                    headings=[], text="Text " * 70, emails=[], linkedin_urls=[])
    empty = Findings(company_name=None, company_overview=None, target_audience=[],
                     contact_emails=[], leadership_team=[], sources=[])
    assert score(empty, [page]) == 0
    partial = empty.model_copy(update={"company_name": "Example", "sources": [page.url]})
    assert score(partial, [page]) == 0.13
    assert "contact_emails" in missing(partial)
