from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, field_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Leadership(Record):
    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    linkedin_url: HttpUrl | None
    source_url: HttpUrl

    @field_validator("linkedin_url")
    @classmethod
    def linkedin_profile(cls, url: HttpUrl | None) -> HttpUrl | None:
        if url and (
            url.scheme != "https"
            or url.host not in {"linkedin.com", "www.linkedin.com"}
            or not (url.path or "").startswith("/in/")
            or not (url.path or "")[4:].strip("/")
            or url.username or url.password
        ):
            raise ValueError("Expected a LinkedIn profile URL")
        return url


class Findings(Record):
    company_name: str | None = Field(min_length=1)
    company_overview: str | None = Field(min_length=1)
    ideal_customer_profile: str | None = Field(default=None, min_length=1)
    target_audience: list[str]
    contact_emails: list[EmailStr]
    leadership_team: list[Leadership]
    sources: list[HttpUrl]


class Evidence(Record):
    url: HttpUrl
    title: str
    description: str
    headings: list[str]
    text: str
    emails: list[EmailStr]
    linkedin_urls: list[HttpUrl]


class Usage(Record):
    model: str | None
    requests: int = 0
    requests_with_usage: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost_usd: float | None = None


class FindingCitation(Record):
    field: Literal["company_name", "company_overview", "ideal_customer_profile", "target_audience", "contact_emails",
                   "leadership_team", "linkedin_url"]
    value: str
    source_url: HttpUrl
    quote: str | None


class CompanyIntelligence(Findings):
    domain: str
    data_confidence_score: float = Field(ge=0, le=1)
    missing_information: list[str]
    extraction_status: Literal["success", "partial", "failed"]
    errors: list[str]
    website_evidence: list[Evidence]
    usage: Usage

    finding_citations: list[FindingCitation] = Field(default_factory=list)
    crawl_errors: list[str] | None = None
