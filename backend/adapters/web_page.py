"""Read public text pages over address-pinned, bounded HTTP connections."""

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.robotparser import RobotFileParser

import httpx

from backend.adapters.search import load_fixture, web_url

MAX_PAGE_BYTES = 1024 * 1024
MAX_ROBOTS_BYTES = 64 * 1024
MAX_PAGE_TEXT = 24000
USER_AGENT = "MASE-Research/0.1"
REDIRECTS = {301, 302, 303, 307, 308}
IP = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str, int], Awaitable[list[str]]]


class PageReadError(Exception):
    """A stable, non-sensitive reason for skipping a source."""


@dataclass(frozen=True)
class Page:
    url: str
    text: str


class MockPageReader:
    async def read(self, url: str) -> Page:
        for page in load_fixture().pages:
            if page.url == url:
                return Page(url, page.text)
        raise PageReadError("unavailable")


async def _resolve(host: str, port: int) -> list[str]:
    records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(record[4][0] for record in records))


def _is_public(address: IP) -> bool:
    if not address.is_global or address.is_multicast or address.is_reserved or address.is_loopback:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        return (address in ipaddress.IPv6Network("2000::/3") and address.sixtofour is None
                and address.teredo is None and not address.is_site_local)
    # Azure's platform virtual IP is reachable from some hosts despite its public allocation.
    return address != ipaddress.IPv4Address("168.63.129.16")


@dataclass(frozen=True)
class _Download:
    status: int
    headers: httpx.Headers
    body: bytes


class PublicPageReader:
    def __init__(self, timeout: float, *, resolver: Resolver = _resolve,
                 transport: httpx.AsyncBaseTransport | None = None):
        self._timeout = timeout
        self._resolve = resolver
        self._transport = transport

    async def _address(self, url: httpx.URL) -> IP:
        host = url.raw_host.decode("ascii")
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            if (not re.fullmatch(r"[a-z0-9.-]+", host, re.I) or "." not in host.rstrip(".")
                    or host.rstrip(".").endswith((".localhost", ".local", ".internal", ".home.arpa"))):
                raise PageReadError("blocked_destination") from None
            addresses = [ipaddress.ip_address(record) for record in await self._resolve(
                host, url.port or (443 if url.scheme == "https" else 80),
            )]
        else:
            addresses = [literal]
        if not addresses or any(not _is_public(address) for address in addresses):
            raise PageReadError("blocked_destination")
        return min(addresses, key=lambda address: address.version)

    async def _get(self, url: httpx.URL, limit: int) -> _Download:
        address = await self._address(url)
        pinned = url.copy_with(host=str(address))
        headers = {"Host": url.netloc.decode("ascii"), "User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
        # Each request has a fresh pool. An IP shared by two hosts must never reuse another host's TLS session.
        async with httpx.AsyncClient(timeout=self._timeout, trust_env=False, follow_redirects=False,
                                    transport=self._transport) as client:
            async with client.stream("GET", pinned, headers=headers,
                                     extensions={"sni_hostname": url.raw_host.decode("ascii")}) as response:
                if response.status_code != 200:
                    return _Download(response.status_code, response.headers, b"")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise PageReadError("unsupported_encoding")
                length = response.headers.get("content-length", "")
                if length.isdigit() and (len(length) > 9 or int(length) > limit):
                    raise PageReadError("too_large")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=16384):
                    if len(body) + len(chunk) > limit:
                        raise PageReadError("too_large")
                    body.extend(chunk)
                return _Download(response.status_code, response.headers, bytes(body))

    async def _check_robots(self, url: httpx.URL) -> None:
        robots_url = url.copy_with(path="/robots.txt", query=None)
        result = await self._get(robots_url, MAX_ROBOTS_BYTES)
        if result.status in {404, 410}:
            return
        if result.status != 200:
            raise PageReadError("robots_unavailable")
        lines = result.body.decode("utf-8-sig", errors="replace").splitlines()
        robots = RobotFileParser()
        robots.parse(lines)
        # urllib's parser treats '*' literally in paths on some supported Python versions.
        # Reject unsupported restrictions conservatively rather than reading a disallowed page.
        for line in lines:
            directive, _, rule = line.partition(":")
            if directive.strip().lower() == "disallow" and re.search(r"[*$]", rule.split("#", 1)[0]):
                raise PageReadError("robots_restricted")
        if not robots.can_fetch(USER_AGENT, str(url)):
            raise PageReadError("robots_restricted")

    async def read(self, url: str) -> Page:
        try:
            current = httpx.URL(web_url(url))
            async with asyncio.timeout(self._timeout):
                for _ in range(4):
                    await self._check_robots(current)
                    result = await self._get(current, MAX_PAGE_BYTES)
                    if result.status not in REDIRECTS:
                        return _extract_page(current, result)
                    location = result.headers.get("location")
                    if not location:
                        raise PageReadError("invalid_redirect")
                    current = httpx.URL(web_url(str(current.join(location))))
                raise PageReadError("redirect_limit")
        except (TimeoutError, httpx.TimeoutException):
            raise PageReadError("timeout") from None
        except (httpx.InvalidURL, ValueError):
            raise PageReadError("invalid_url") from None
        except (OSError, httpx.HTTPError):
            raise PageReadError("unavailable") from None


BLOCKS = {"article", "main", "section", "p", "li", "div", "pre", "br", "tr", "blockquote",
          "h1", "h2", "h3", "h4", "h5", "h6"}
HIDDEN = {"head", "script", "style", "template", "nav", "footer", "header", "aside", "form", "svg", "noscript"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, bool]] = []
        self.full: list[str] = []
        self.main: list[str] = []
        self.restricted = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "meta" and (attributes.get("name") or "").lower() in {"robots", "mase-research"}:
            self.restricted |= _no_snippets(attributes.get("content") or "")
        if tag not in VOID:
            hidden = (tag in HIDDEN or "hidden" in attributes or (attributes.get("aria-hidden") or "").lower() == "true"
                      or bool(self.stack and self.stack[-1][1]))
            if len(self.stack) >= 256:
                raise PageReadError("invalid_html")
            self.stack.append((tag, hidden))
        if tag in BLOCKS:
            self.handle_data("\n\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in BLOCKS:
            self.handle_data("\n\n")
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        if self.stack and self.stack[-1][1]:
            return
        self.full.append(data)
        if any(tag in {"main", "article"} for tag, _ in self.stack):
            self.main.append(data)


def _no_snippets(value: str) -> bool:
    return re.search(r"\b(?:nosnippet|max-snippet\s*:\s*0)\b", value, re.I) is not None


def _extract_page(url: httpx.URL, response: _Download) -> Page:
    if response.status != 200:
        raise PageReadError("unavailable")
    mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if mime not in {"text/html", "application/xhtml+xml", "text/plain"}:
        raise PageReadError("unsupported_type")
    if _no_snippets(response.headers.get("x-robots-tag", "")):
        raise PageReadError("snippet_restricted")
    content = httpx.Response(200, headers=response.headers, content=response.body).text.replace("\x00", "")
    if mime != "text/plain":
        if re.search(r'["\']isAccessibleForFree["\']\s*:\s*(?:false|["\']false["\'])', content, re.I):
            raise PageReadError("access_restricted")
        parser = _VisibleText()
        parser.feed(content)
        parser.close()
        if parser.restricted:
            raise PageReadError("snippet_restricted")
        content = "".join(parser.main or parser.full)
    cleaned = "\n\n".join(part for block in re.split(r"\n\s*\n", content)
                          if (part := " ".join(block.split())))[:MAX_PAGE_TEXT].strip()
    if not cleaned:
        raise PageReadError("empty")
    return Page(str(url), cleaned)
