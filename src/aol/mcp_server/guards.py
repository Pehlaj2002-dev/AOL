"""Outside-world rules every tool obeys: SSRF protection and robots.txt."""

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

ALLOWED_SCHEMES = {"http", "https"}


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


async def is_public_url(url: str) -> bool:
    """True only for http(s) URLs whose host resolves exclusively to public IPs.

    Call it for the first URL and again for every redirect target (SSRF protection).
    """
    parts = urlsplit(url)
    if parts.scheme not in ALLOWED_SCHEMES or not parts.hostname:
        return False
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, None)
    except socket.gaierror:
        return False
    ips = {str(info[4][0]) for info in infos}
    return bool(ips) and all(_is_public_ip(ip) for ip in ips)


async def robots_allows(client: httpx.AsyncClient, url: str, user_agent: str) -> bool:
    """Check robots.txt. Unreachable robots.txt = allowed; 401/403 on robots.txt = disallowed.

    Call only after `is_public_url(url)` passed: this sends a request to the URL's host.
    Redirects are not followed, so the request cannot be bounced to another host.
    TODO(day 2): cache parsed robots.txt per host for the job.
    """
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        resp = await client.get(robots_url, timeout=5, follow_redirects=False)
    except httpx.HTTPError:
        return True
    if resp.status_code in (401, 403):
        return False
    if resp.status_code >= 400:
        return True
    parser = RobotFileParser()
    parser.parse(resp.text.splitlines())
    return parser.can_fetch(user_agent, url)
