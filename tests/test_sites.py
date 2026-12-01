import httpx
import pytest

from salebot import sites
from salebot.sites import site_name_from_html


def test_site_name_from_html():
    assert site_name_from_html('<meta property="og:site_name" content=" GUCCI ">') == "GUCCI"
    assert site_name_from_html("<title>x</title>") is None
    assert site_name_from_html(f'<meta property="og:site_name" content="{"x" * 80}">') is None


def _patch(monkeypatch, handler):
    monkeypatch.setattr(sites, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_200_with_site_name(monkeypatch):
    _patch(monkeypatch, lambda req: httpx.Response(
        200, headers={"content-type": "text/html"}, text='<meta property="og:site_name" content="Castro">'))
    assert await sites.check_site("castro.com") == sites.SiteInfo("castro.com", "Castro")


async def test_bot_block_403_still_exists(monkeypatch):
    _patch(monkeypatch, lambda req: httpx.Response(403))
    assert await sites.check_site("zara.com") == sites.SiteInfo("zara.com", None)


async def test_stalling_server_still_exists(monkeypatch):
    def handler(req):
        raise httpx.ReadTimeout("stalled", request=req)
    _patch(monkeypatch, handler)
    assert await sites.check_site("gucci.com") == sites.SiteInfo("gucci.com", None)


async def test_bare_domain_down_but_www_works(monkeypatch):
    def handler(req):
        if req.url.host == "shop.co.il":
            raise httpx.ConnectError("refused", request=req)
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<html></html>")
    _patch(monkeypatch, handler)
    assert await sites.check_site("shop.co.il") == sites.SiteInfo("shop.co.il", None)


async def test_no_such_site(monkeypatch):
    def handler(req):
        raise httpx.ConnectError("name not known", request=req)
    _patch(monkeypatch, handler)
    assert await sites.check_site("nope.co.il") is None
