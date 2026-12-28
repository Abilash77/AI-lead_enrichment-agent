import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from playwright.async_api import Browser, Error as PlaywrightError

from .browser import FetchError, USER_AGENT, Website, render
from .config import Settings
from .extractor import extract
from .schemas import Evidence
from .utils import internal

LOG = logging.getLogger(__name__)
KEYWORDS = {
    "about": 12, "company": 10, "team": 11, "leadership": 12, "founders": 12,
    "contact": 10, "pricing": 7, "product": 6, "products": 6, "solutions": 6,
    "customers": 5, "enterprise": 4,
}


def priority(url: str, label: str) -> int:
    path = urlsplit(url).path.lower()
    if path.startswith(("/blog/", "/docs/", "/changelog/")) or "." in path.rsplit("/", 1)[-1]:
        return 0
    words = set(re.findall(r"[a-z]+", f"{path} {label.lower()}"))
    return max((KEYWORDS.get(word, 0) for word in words), default=0)


@dataclass(slots=True)
class Crawl:
    pages: list[Evidence] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def context(self, limit: int) -> list[Evidence]:
        selected = []
        remaining = limit - 2
        for page in self.pages:
            overhead = len(json.dumps(page.model_copy(update={"text": ""}).model_dump(mode="json"))) + 2
            if overhead >= remaining:
                continue
            text = page.text[:remaining - overhead]
            while len(json.dumps(text)) - 2 > remaining - overhead:
                text = text[:len(text) // 2]
            selected.append(page.model_copy(update={"text": text}))
            remaining -= overhead + len(json.dumps(text)) - 2
        return selected


async def crawl(domain: str, client: httpx.AsyncClient, browser: Browser | None,
                settings: Settings) -> Crawl:
    result = Crawl()
    website = Website(domain, client, settings)
    homepage = f"https://{domain}/"
    pending = {homepage: 100}
    visited: set[str] = set()
    digests: set[bytes] = set()
    context = None
    if browser:
        try:
            context = await browser.new_context(user_agent=USER_AGENT, service_workers="block",
                                                accept_downloads=False)
            await context.route_web_socket("**/*", lambda socket: socket.close())
        except PlaywrightError as exc:
            result.errors.append(f"Browser context unavailable: {type(exc).__name__}")
    try:
        for _ in range(settings.max_pages):
            if not pending or website.throttled:
                break
            url = max(pending, key=pending.__getitem__)
            pending.pop(url)
            try:
                response = await website.fetch(url, visited)
                source_url = str(response.url)
                html = response.text
                if context:
                    try:
                        html = await asyncio.wait_for(render(context, response, website),
                                                      timeout=settings.timeout + 3)
                    except (PlaywrightError, TimeoutError) as exc:
                        result.errors.append(f"{source_url}: Render {type(exc).__name__}, used HTTP HTML")
                LOG.info("domain=%s page=%s event=extracting_content", domain, source_url)
                extracted = await asyncio.to_thread(extract, html, source_url, settings.page_chars)
                page = extracted.evidence
                if not page.text and not page.description:
                    result.errors.append(f"{source_url}: No usable text")
                else:
                    digest = hashlib.sha256(page.text.casefold().encode()).digest()
                    if digest not in digests or not page.text:
                        result.pages.append(page)
                        digests.add(digest)
                if url == homepage:
                    LOG.info("domain=%s event=homepage_retrieved", domain)
                LOG.info("domain=%s event=discovering_relevant_pages", domain)
                for link, label in extracted.links.items():
                    if not internal(link, domain) or link in visited:
                        continue
                    if rank := priority(link, label):
                        pending[link] = max(rank, pending.get(link, 0))
                for seen in visited:
                    pending.pop(seen, None)
            except FetchError as exc:
                result.errors.append(f"{url}: {exc}")
                LOG.warning("domain=%s page=%s event=fetch_failed detail=%s", domain, url, exc)
    finally:
        if context:
            try:
                await context.close()
            except PlaywrightError:
                LOG.warning("domain=%s event=browser_context_close_failed", domain)
    return result
