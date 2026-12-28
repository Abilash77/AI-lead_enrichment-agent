import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import trafilatura
from bs4 import BeautifulSoup
from pydantic import EmailStr, TypeAdapter, ValidationError

from .schemas import Evidence
from .utils import canonical

EMAILS = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,63}\b")
EMAIL = TypeAdapter(EmailStr)


@dataclass(slots=True)
class Extracted:
    evidence: Evidence
    links: dict[str, str]


def clean(text: str) -> str:
    return " ".join(text.split())


def unique_lines(text: str) -> str:
    lines = {}
    for line in text.splitlines():
        if normalized := clean(line):
            lines.setdefault(normalized.casefold(), normalized)
    return "\n".join(lines.values())


def extract(html: str, url: str, max_chars: int) -> Extracted:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select(
        "script, style, svg, noscript, template, [hidden], [aria-hidden=true], "
        "[role=dialog], [id*=cookie-banner], [class*=cookie-banner], "
        "[style*='display:none'], [style*='display: none']"
    ):
        tag.decompose()
    links = {}
    addresses = list(EMAILS.findall(soup.get_text(" ", strip=True)))
    for tag in soup.select("a[href]"):
        href = tag["href"]
        if href.lower().startswith("mailto:"):
            addresses.extend(EMAILS.findall(unquote(href.split("?", 1)[0])))
        elif target := canonical(href, url):
            links.setdefault(target, clean(tag.get_text(" ", strip=True))[:150])
    emails = {}
    for address in addresses:
        try:
            valid = EMAIL.validate_python(address)
            emails.setdefault(valid.casefold(), valid)
        except ValidationError:
            continue
    title = clean(soup.title.get_text(" ", strip=True))[:300] if soup.title else ""
    meta = soup.find("meta", attrs={"name": "description"})
    description = clean(meta.get("content", ""))[:600] if meta else ""
    for tag in soup.select("nav, footer, [role=navigation], [role=banner], script"):
        tag.decompose()
    body = soup.body or soup
    headings = list(dict.fromkeys(clean(tag.get_text(" ", strip=True))[:240]
                                  for tag in body.select("h1,h2,h3")))
    fallback = unique_lines(body.get_text("\n", strip=True))
    article = unique_lines(trafilatura.extract(str(body), include_comments=False,
                                               include_tables=True, favor_recall=True) or "")
    if len(article) < min(400, len(fallback)):
        article = fallback
    linkedin = [target for target in links
                if urlsplit(target).hostname in {"www.linkedin.com", "linkedin.com"}
                and urlsplit(target).path.startswith("/in/")]
    return Extracted(Evidence.model_validate({
        "url": url, "title": title, "description": description,
        "headings": headings[:24], "text": article[:max_chars],
        "emails": list(emails.values())[:50], "linkedin_urls": linkedin[:40],
    }), links)
