from .schemas import Evidence, Findings

WEIGHTS = {
    "company_name": 0.08, "company_overview": 0.27, "target_audience": 0.15,
    "contact_emails": 0.15, "leadership_team": 0.20,
}


def missing(findings: Findings) -> list[str]:
    return [field for field in WEIGHTS if not getattr(findings, field)]


def score(findings: Findings, pages: list[Evidence]) -> float:
    populated = sum(weight for field, weight in WEIGHTS.items() if getattr(findings, field))
    cited = {str(url) for url in findings.sources}
    substantive = sum(str(page.url) in cited and len(page.text) >= 250 for page in pages)
    return round(populated + 0.05 * min(3, substantive), 2)
