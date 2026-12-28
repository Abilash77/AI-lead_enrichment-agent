"""Turn model-selected evidence into verified, source-linked findings."""

import re
import unicodedata
from dataclasses import dataclass

from pydantic import EmailStr, Field, HttpUrl

from .schemas import Evidence, FindingCitation, Findings, Leadership, Record


class Quote(Record):
    quote: str = Field(min_length=1, max_length=600)
    source_url: HttpUrl


class NamedQuote(Quote):
    name: str = Field(min_length=1, max_length=120)


class CitedEmail(Record):
    email: EmailStr
    source_url: HttpUrl


class CitedLeader(NamedQuote):
    role: str = Field(min_length=1, max_length=160)
    linkedin_url: HttpUrl | None


class ModelSelection(Record):
    company_name: NamedQuote | None
    overview: list[Quote] = Field(max_length=2)
    ideal_customer_profile: Quote | None = None
    target_audience: list[Quote] = Field(max_length=10)
    contact_emails: list[CitedEmail] = Field(max_length=30)
    leadership_team: list[CitedLeader] = Field(max_length=15)


@dataclass(slots=True)
class GroundedResult:
    findings: Findings
    citations: list[FindingCitation]
    warnings: list[str]


def normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.translate(str.maketrans("‘’“”–—‐", chr(39) * 2 + chr(34) * 2 + "---"))
    return " ".join(normalized.split()).casefold()


def contains_term(text: str, term: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(normalize(term)) + r"(?!\w)", normalize(text)))


def ground(selection: ModelSelection, pages: list[Evidence]) -> GroundedResult:
    by_url = {str(page.url): page for page in pages}
    citations = []
    warnings = []

    def supported(candidate: Quote) -> bool:
        page = by_url.get(str(candidate.source_url))
        return page is not None and any(
            normalize(candidate.quote) in normalize(content)
            for content in (page.title, page.description, *page.headings, page.text)
        )

    def cite(field: str, value: str, url: HttpUrl, quote: str | None = None) -> None:
        citation = FindingCitation(field=field, value=value, source_url=url, quote=quote)
        if citation not in citations:
            citations.append(citation)

    name = None
    if candidate := selection.company_name:
        if supported(candidate) and contains_term(candidate.quote, candidate.name):
            name = candidate.name
            cite("company_name", name, candidate.source_url, candidate.quote)
        else:
            warnings.append("Discarded company name without matching evidence")

    profile_text = None
    if profile_quote := selection.ideal_customer_profile:
        if supported(profile_quote):
            profile_text = " ".join(profile_quote.quote.split())
            cite("ideal_customer_profile", profile_text, profile_quote.source_url, profile_quote.quote)
        else:
            warnings.append("Discarded ICP without a matching quotation")

    overview = []
    audiences = []
    for field, candidates, values in (
        ("company_overview", selection.overview, overview),
        ("target_audience", selection.target_audience, audiences),
    ):
        for quote in candidates:
            if supported(quote):
                value = " ".join(quote.quote.split())
                if value.casefold() not in {item.casefold() for item in values}:
                    values.append(value)
                    cite(field, value, quote.source_url, quote.quote)
            else:
                warnings.append(f"Discarded {field} item without a matching quotation")

    emails = {}
    for item in selection.contact_emails:
        page = by_url.get(str(item.source_url))
        observed = {email.casefold(): email for email in page.emails} if page else {}
        if value := observed.get(item.email.casefold()):
            emails[value.casefold()] = value
            cite("contact_emails", value, item.source_url)
        else:
            warnings.append("Discarded public email absent from its cited page")

    leaders = []
    for person in selection.leadership_team:
        if (len(person.quote) > 350 or not supported(person)
                or not contains_term(person.quote, person.name)
                or not contains_term(person.quote, person.role)):
            warnings.append("Discarded leadership claim without a matching name and role excerpt")
            continue
        page = by_url[str(person.source_url)]
        profile = person.linkedin_url
        if profile and (profile not in page.linkedin_urls
                        or not contains_term(person.quote, str(profile))):
            warnings.append("Omitted LinkedIn profile without explicit person-to-link evidence")
            profile = None
        leader = Leadership(name=person.name, role=person.role, linkedin_url=profile,
                            source_url=person.source_url)
        if leader not in leaders:
            leaders.append(leader)
            cite("leadership_team", f"{person.name} — {person.role}", person.source_url, person.quote)
            if profile:
                cite("linkedin_url", str(profile), person.source_url, person.quote)

    return GroundedResult(
        findings=Findings(company_name=name, company_overview=" ".join(overview) or None,
                          ideal_customer_profile=profile_text,
                          target_audience=audiences, contact_emails=list(emails.values()),
                          leadership_team=leaders,
                          sources=list(dict.fromkeys(item.source_url for item in citations))),
        citations=citations,
        warnings=list(dict.fromkeys(warnings)),
    )
