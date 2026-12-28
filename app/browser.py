import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from time import monotonic
from urllib.parse import urlsplit

import httpx
from protego import Protego
from playwright.async_api import BrowserContext, Error as PlaywrightError, Route

from .config import Settings
from .utils import canonical, internal

USER_AGENT = "LeadEnrichmentBot/1.0"
REDIRECTS = {301, 302, 303, 307, 308}
MAX_BODY_BYTES = 5_000_000


class FetchError(Exception):
    pass


def retry_delay(value: str) -> float:
    try:
        return max(0, float(value))
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            return max(0, (when - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0


class Website:
    def __init__(self, domain: str, client: httpx.AsyncClient, settings: Settings):
        self.domain = domain
        self.client = client
        self.settings = settings
        self.rules: dict[str, Protego | bool | str] = {}
        self.lock = asyncio.Lock()
        self.robots_lock = asyncio.Lock()
        self.last_request = float("-inf")
        self.throttled = False
        self.rate_delay = settings.delay

    async def request(self, url: str) -> httpx.Response:
        async with self.lock:
            await asyncio.sleep(max(0, self.rate_delay - (monotonic() - self.last_request)))
            if self.throttled:
                raise FetchError("Domain was rate limited")
            self.last_request = monotonic()
            return await self._request(url)

    async def _request(self, url: str) -> httpx.Response:
        try:
            async with asyncio.timeout(self.settings.timeout):
                async with self.client.stream("GET", url) as response:
                    content = bytearray()
                    if response.status_code == 200:
                        async for chunk in response.aiter_bytes(65536):
                            content.extend(chunk)
                            if len(content) > MAX_BODY_BYTES:
                                raise FetchError("Response exceeded 5 MB")
                    if response.status_code == 429:
                        self.throttled = True
                        delay = retry_delay(response.headers.get("retry-after", ""))
                        raise FetchError(f"HTTP 429, stopping domain (Retry-After {delay:g}s)")
                    headers = httpx.Headers(response.headers)
                    for name in ("content-encoding", "content-length", "transfer-encoding"):
                        headers.pop(name, None)
                    return httpx.Response(response.status_code, headers=headers,
                                          content=bytes(content), request=response.request)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise FetchError(f"{type(exc).__name__}: {exc}") from exc

    async def allowed(self, url: str) -> None:
        async with self.robots_lock:
            await self._check_robots(url)

    async def _check_robots(self, url: str) -> None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.rules:
            try:
                response = await self.request(origin + "/robots.txt")
                for _ in range(5):
                    if response.status_code not in REDIRECTS:
                        break
                    location = response.headers.get("location")
                    destination = canonical(location, str(response.url)) if location else None
                    if not destination or not internal(destination, self.domain):
                        raise FetchError("robots.txt redirects outside the company domain")
                    response = await self.request(destination)
                if response.status_code == 200:
                    rules = Protego.parse(response.text)
                elif response.status_code in {404, 410}:
                    rules = True
                else:
                    raise FetchError(f"robots.txt returned HTTP {response.status_code}")
                if isinstance(rules, Protego):
                    rate = rules.request_rate(USER_AGENT)
                    self.rate_delay = max(self.rate_delay, rules.crawl_delay(USER_AGENT) or 0,
                                          rate.seconds / rate.requests if rate and rate.requests else 0)
                self.rules[origin] = rules
            except FetchError as exc:
                self.rules[origin] = str(exc)
        rules = self.rules[origin]
        if isinstance(rules, str):
            raise FetchError(rules)
        if rules is not True and not rules.can_fetch(url, USER_AGENT):
            raise FetchError("Disallowed by robots.txt")

    async def fetch(self, url: str, visited: set[str]) -> httpx.Response:
        for _ in range(6):
            if not internal(url, self.domain):
                raise FetchError("Redirect outside the company domain")
            if url in visited:
                raise FetchError("Redirect reached an already visited URL")
            visited.add(url)
            await self.allowed(url)
            response = await self.request(url)
            if response.status_code in REDIRECTS:
                location = response.headers.get("location")
                destination = canonical(location, url) if location else None
                if not destination:
                    raise FetchError("Invalid redirect destination")
                url = destination
                continue
            if response.status_code != 200:
                raise FetchError(f"HTTP {response.status_code}")
            if response.headers.get("cf-mitigated") == "challenge":
                raise FetchError("Browser challenge detected")
            if "html" not in response.headers.get("content-type", "").lower():
                raise FetchError("Response is not HTML")
            return response
        raise FetchError("Redirect limit exceeded")


async def render(context: BrowserContext, response: httpx.Response, website: Website) -> str:
    url = str(response.url)
    page = await context.new_page()
    provided_document = False
    assets = 0

    async def route_request(route: Route) -> None:
        nonlocal provided_document, assets
        request = route.request
        if request.is_navigation_request():
            if request.url == url and not provided_document and request.frame == page.main_frame:
                provided_document = True
                security_headers = {key: response.headers[key] for key in
                                    ("content-security-policy", "x-content-type-options")
                                    if key in response.headers}
                await route.fulfill(body=response.text, headers=security_headers,
                                    content_type="text/html; charset=utf-8")
                return
        elif (assets < 5 and request.method == "GET" and request.resource_type in {"script", "stylesheet", "xhr", "fetch"}
              and internal(request.url, website.domain)):
            assets += 1
            try:
                if not website.throttled:
                    await website.allowed(request.url)
                    asset = await website.request(request.url)
                    if asset.status_code == 200:
                        await route.fulfill(body=asset.content, content_type=asset.headers.get("content-type"))
                        return
            except (FetchError, PlaywrightError):
                pass
        await route.abort()

    try:
        await context.route("**/*", route_request)
        await page.goto(url, wait_until="commit", timeout=website.settings.timeout * 1000)
        await page.locator("body").wait_for(state="attached", timeout=website.settings.timeout * 1000)
        try:
            await page.wait_for_load_state("domcontentloaded",
                                           timeout=min(website.settings.timeout, 6) * 1000)
        except PlaywrightError:
            pass
        await page.wait_for_timeout(600)
        return await page.content()
    finally:
        await page.close()
        await context.unroute("**/*", route_request)
