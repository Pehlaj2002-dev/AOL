"""Outside-world rules every tool obeys: do-not-fetch list, SSRF protection and robots.txt.

Order for every URL (and every redirect target), before any request goes to its host:
    1. do-not-fetch list   2. public address only (SSRF)   3. robots.txt   4. the GET itself
"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

ALLOWED_SCHEMES = {"http", "https"}

# Sites AOL never fetches or reads page text from (AGENTS.md rule 8): sites that forbid scraping or need a
# login (linkedin.com), and people-data brokers that list private individuals (leadiq.com, zoominfo.com,
# rocketreach.co). A host matches if it is the domain or any subdomain of it (pk.linkedin.com matches).
DO_NOT_FETCH: frozenset[str] = frozenset({"linkedin.com", "leadiq.com", "zoominfo.com", "rocketreach.co"})

ROBOTS_TIMEOUT_S = 5
MAX_ROBOTS_REDIRECTS = 5


def blocked_domain(url: str) -> str | None:
    """The do-not-fetch domain this URL falls under, or None if it may be fetched."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    for domain in DO_NOT_FETCH:
        if host == domain or host.endswith("." + domain):
            return domain
    return None


def _is_public_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


@dataclass(frozen=True)
class AddressProblem:
    """Why a URL's address may not be fetched. `blocked` = refused for safety; False = host not found."""

    blocked: bool
    reason: str


async def address_problem(url: str) -> AddressProblem | None:
    """None if the URL is http(s) and its host resolves only to public IPs; otherwise the problem.

    Call it for the first URL and again for every redirect target (SSRF protection).
    """
    parts = urlsplit(url)
    if parts.scheme not in ALLOWED_SCHEMES or not parts.hostname:
        return AddressProblem(blocked=True, reason=f"only http(s) URLs are fetched: {url}")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, None)
    except socket.gaierror:
        return AddressProblem(
            blocked=False, reason=f"DNS lookup failed: {parts.hostname} not found (site may be down or gone)"
        )
    ips = {str(info[4][0]) for info in infos}
    if not ips or not all(_is_public_ip(ip) for ip in ips):
        return AddressProblem(
            blocked=True, reason=f"{parts.hostname} resolves to a non-public address (SSRF protection)"
        )
    return None


async def is_public_url(url: str) -> bool:
    """True only for http(s) URLs whose host resolves exclusively to public IPs."""
    return await address_problem(url) is None


@dataclass(frozen=True)
class RobotsRules:
    """What one site's robots.txt says. `parser` is None when the whole site is allowed or disallowed."""

    allow_all: bool
    reason: str
    parser: RobotFileParser | None = None

    def allows(self, url: str, user_agent: str) -> bool:
        if self.parser is None:
            return self.allow_all
        return self.parser.can_fetch(user_agent, url)


async def load_robots(client: httpx.AsyncClient, origin: str) -> RobotsRules:
    """Fetch and read `origin/robots.txt` (RFC 9309).

    - 2xx: follow its rules.         - other 4xx (e.g. 404): no rules, everything allowed.
    - 401/403: disallowed (login wall). - 5xx or unreachable: disallowed (RFC 9309 section 2.3.1.3/4).
    - Redirects are followed (up to 5), and every hop must pass the public-address check.
    Call only after `is_public_url` passed for the page itself.
    """
    url = f"{origin}/robots.txt"
    for _ in range(MAX_ROBOTS_REDIRECTS + 1):
        if not await is_public_url(url):
            return RobotsRules(
                allow_all=False, reason=f"robots.txt redirected to a non-public address: {url}"
            )
        try:
            resp = await client.get(url, timeout=ROBOTS_TIMEOUT_S, follow_redirects=False)
        except httpx.HTTPError as exc:
            return RobotsRules(allow_all=False, reason=f"robots.txt unreachable ({type(exc).__name__})")
        if resp.is_redirect and "location" in resp.headers:
            url = str(resp.url.join(resp.headers["location"]))
            continue
        if resp.status_code >= 500:
            return RobotsRules(allow_all=False, reason=f"robots.txt returned {resp.status_code}")
        if resp.status_code in (401, 403):
            # RFC 9309 would allow this, but it means the site wants a login: stricter, per AGENTS.md rule 8.
            return RobotsRules(allow_all=False, reason=f"robots.txt needs a login ({resp.status_code})")
        if resp.status_code >= 400:
            return RobotsRules(allow_all=True, reason=f"no robots.txt ({resp.status_code})")
        parser = RobotFileParser()
        parser.parse(resp.text.splitlines())
        return RobotsRules(allow_all=True, reason="robots.txt rules", parser=parser)
    return RobotsRules(allow_all=False, reason="robots.txt redirected too many times")


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"
