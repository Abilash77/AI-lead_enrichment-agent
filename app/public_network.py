"""Resolve, vet, and pin every HTTP connection made by the hosted crawler."""

import asyncio
import ipaddress
import socket

import httpx

from .utils import internal

PROVIDER_HOSTS = {"api.groq.com", "api.openai.com"}


class PublicNetwork(httpx.AsyncBaseTransport):
    def __init__(self, domains: tuple[str, ...]):
        self.domains = domains
        # Connections must not be reused across hostnames sharing an IP.
        self.transport = httpx.AsyncHTTPTransport(
            trust_env=False, limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        host = url.host
        if (url.scheme not in {"http", "https"} or url.username or url.password
                or url.port is not None or not (
                    (host in PROVIDER_HOSTS and url.scheme == "https")
                    or any(internal(str(url), domain) for domain in self.domains)
                )):
            raise httpx.ConnectError("Outbound host outside the permitted scope", request=request)
        try:
            async with asyncio.timeout(5):
                addresses = await asyncio.get_running_loop().getaddrinfo(
                    host, 443 if url.scheme == "https" else 80,
                    family=socket.AF_INET, type=socket.SOCK_STREAM,
                )
            ips = [ipaddress.ip_address(entry[4][0]) for entry in addresses]
        except (OSError, ValueError) as exc:
            raise httpx.ConnectError("Public DNS resolution failed", request=request) from exc
        if not ips or any(
            address.version != 4 or not address.is_global or address.is_multicast or address.is_reserved for address in ips
        ):
            raise httpx.ConnectError("DNS returned a non-public address", request=request)

        last_error = None
        for address in dict.fromkeys(ips):
            pinned = httpx.Request(
                request.method, url.copy_with(host=str(address)), headers=request.headers,
                stream=request.stream, extensions={**request.extensions, "sni_hostname": host},
            )
            try:
                return await self.transport.handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_error = exc
        raise httpx.ConnectError("Connection to the public host failed", request=request) from last_error

    async def aclose(self) -> None:
        await self.transport.aclose()
