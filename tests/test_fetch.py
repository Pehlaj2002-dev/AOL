"""fetch: SSRF check runs before any request (robots.txt included) and on every redirect hop."""

import httpx
import pytest
import respx

from aol.mcp_server.contracts import ToolStatus
from aol.mcp_server.tools import fetch as fetch_mod

UA = "AOL-Test/1.0"
HTML = "<html><body><article>" + "<p>Apex Logistics opened a warehouse.</p>" * 20 + "</article></body></html>"


@pytest.fixture
def public_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline stand-in for DNS: *.example.com is public, internal.test is private."""

    async def fake_is_public_url(url: str) -> bool:
        return "internal.test" not in url

    monkeypatch.setattr(fetch_mod, "is_public_url", fake_is_public_url)


async def test_private_address_is_blocked_before_any_request() -> None:
    # Real check, no DNS needed for an IP literal. No routes are mocked: any request would fail the test.
    with respx.mock(assert_all_called=False) as router:
        async with httpx.AsyncClient() as client:
            page = await fetch_mod.fetch_one(client, "http://127.0.0.1/admin", UA)
    assert page.status is ToolStatus.BLOCKED
    assert router.calls.call_count == 0


@pytest.mark.usefixtures("public_hosts")
@respx.mock
async def test_ok_page() -> None:
    respx.get("https://a.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://a.example.com/news").mock(
        return_value=httpx.Response(200, text=HTML, headers={"content-type": "text/html"})
    )
    async with httpx.AsyncClient() as client:
        page = await fetch_mod.fetch_one(client, "https://a.example.com/news", UA)
    assert page.status is ToolStatus.OK
    assert page.preview


@pytest.mark.usefixtures("public_hosts")
@respx.mock
async def test_redirect_to_private_host_is_blocked() -> None:
    respx.get("https://a.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://a.example.com/go").mock(
        return_value=httpx.Response(302, headers={"location": "http://internal.test/secret"})
    )
    internal = respx.get(url__startswith="http://internal.test/")
    async with httpx.AsyncClient() as client:
        page = await fetch_mod.fetch_one(client, "https://a.example.com/go", UA)
    assert page.status is ToolStatus.BLOCKED
    assert not internal.called  # neither robots.txt nor the page on the private host was requested


@pytest.mark.usefixtures("public_hosts")
@respx.mock
async def test_redirect_target_robots_txt_is_respected() -> None:
    respx.get("https://a.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://a.example.com/go").mock(
        return_value=httpx.Response(302, headers={"location": "https://b.example.com/page"})
    )
    respx.get("https://b.example.com/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nDisallow: /")
    )
    page_route = respx.get("https://b.example.com/page")
    async with httpx.AsyncClient() as client:
        page = await fetch_mod.fetch_one(client, "https://a.example.com/go", UA)
    assert page.status is ToolStatus.ROBOTS_DISALLOWED
    assert not page_route.called


@pytest.mark.usefixtures("public_hosts")
@respx.mock
async def test_robots_disallowed_on_first_url() -> None:
    respx.get("https://a.example.com/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nDisallow: /private")
    )
    page_route = respx.get("https://a.example.com/private/x")
    async with httpx.AsyncClient() as client:
        page = await fetch_mod.fetch_one(client, "https://a.example.com/private/x", UA)
    assert page.status is ToolStatus.ROBOTS_DISALLOWED
    assert not page_route.called


@pytest.mark.usefixtures("public_hosts")
@respx.mock
@pytest.mark.parametrize(
    ("code", "ctype", "status"),
    [
        (403, "text/html", ToolStatus.BLOCKED),
        (500, "text/html", ToolStatus.ERROR),
        (200, "application/pdf", ToolStatus.UNSUPPORTED_CONTENT),
    ],
)
async def test_http_statuses(code: int, ctype: str, status: ToolStatus) -> None:
    respx.get("https://a.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://a.example.com/x").mock(
        return_value=httpx.Response(code, text="x", headers={"content-type": ctype})
    )
    async with httpx.AsyncClient() as client:
        page = await fetch_mod.fetch_one(client, "https://a.example.com/x", UA)
    assert page.status is status


async def test_fetch_rejects_too_many_urls() -> None:
    async with httpx.AsyncClient() as client:
        result = await fetch_mod.fetch(client, [f"https://a.example.com/{i}" for i in range(6)], UA)
    assert result.status is ToolStatus.INVALID_INPUT
