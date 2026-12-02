from datetime import date
from types import SimpleNamespace

import openai
import httpx
import pytest

from salebot.newsletters.extractor import (ExtractionError, Extractor, Link, Refused, SaleInfo, describe_links,
                                           email_to_text, extract_links, parse_end_date)



class FakeCompletions:
    def __init__(self, response=None, exc=None):
        self.response, self.exc, self.calls = response, exc, []

    async def parse(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return self.response


def make(response=None, exc=None):
    comps = FakeCompletions(response, exc)
    client = SimpleNamespace(chat=SimpleNamespace(completions=comps))
    return Extractor(client, "gpt-5-mini"), comps


def resp(info, refusal=None, finish="stop"):
    msg = SimpleNamespace(parsed=info, refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)])


SALE = SaleInfo(kind="sale", confirm_link_index=None, max_discount_pct=50, categories=["מעילים"], end_date="2026-11-29",
                headline_he="סוף עונה")


async def test_extract_ok_and_request_shape():
    ex, msgs = make(resp(SALE))
    out = await ex.extract(sender="news@zara.com", subject="SALE", body="up to 50% off",
                           received=date(2026, 11, 24), brand="Zara")
    assert out.is_sale and out.max_discount_pct == 50
    call = msgs.calls[0]
    assert call["model"] == "gpt-5-mini" and call["response_format"] is SaleInfo
    system, user = call["messages"]
    assert system["role"] == "system" and "untrusted" in system["content"]
    assert "<email>" in user["content"] and "2026-11-24" in user["content"] and "Brand: Zara" in user["content"]
    assert "temperature" not in call


async def test_refusal():
    ex, _ = make(resp(None, refusal="I can't help with that."))
    with pytest.raises(Refused):
        await ex.extract(sender="", subject="", body="", received=date.today(), brand="Zara")


async def test_content_filter_is_refusal():
    ex, _ = make(exc=openai.ContentFilterFinishReasonError())
    with pytest.raises(Refused):
        await ex.extract(sender="", subject="", body="", received=date.today(), brand="Zara")


async def test_missing_parsed_output_is_retryable():
    ex, _ = make(resp(None))
    with pytest.raises(ExtractionError):
        await ex.extract(sender="", subject="", body="", received=date.today(), brand="Zara")


async def test_api_error_is_retryable():
    err = openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com"))
    ex, _ = make(exc=err)
    with pytest.raises(ExtractionError):
        await ex.extract(sender="", subject="", body="", received=date.today(), brand="Zara")


def test_email_to_text_strips_html():
    out = email_to_text("<html><body><h1>SALE</h1><p>עד 50% הנחה</p><img src=x></body></html>", None)
    assert "SALE" in out and "עד 50% הנחה" in out and "<" not in out


def test_parse_end_date():
    assert parse_end_date("2026-11-29") == date(2026, 11, 29)
    assert parse_end_date("soon") is None and parse_end_date(None) is None


CONFIRM_HTML = """<html><body>
<a href="https://www.zara.com/il/">ZARA</a>
<a href="mailto:help@zara.com">help</a>
<a href="https://click.mailjet.com/abc?u=1"><img alt="אישור הרשמה" src="x.png"></a>
<a href="https://www.zara.com/il/">ZARA again</a>
<a href="#top">top</a>
<a href="https://zara.com/unsubscribe">Unsubscribe</a>
</body></html>"""


def test_extract_links():
    links = extract_links(CONFIRM_HTML)
    assert links == [Link("ZARA", "https://www.zara.com/il/"), Link("אישור הרשמה", "https://click.mailjet.com/abc?u=1"),
                     Link("Unsubscribe", "https://zara.com/unsubscribe")]
    assert links[1].domain == "click.mailjet.com"
    assert extract_links(None) == []


def test_describe_links_shows_no_full_urls():
    text = describe_links(extract_links(CONFIRM_HTML))
    assert "[1] אישור הרשמה -> click.mailjet.com/abc" in text and "u=1" not in text
    assert describe_links([]) == "(none)"


CONFIRM = SaleInfo(kind="confirmation", confirm_link_index=1, max_discount_pct=None, categories=[], end_date=None,
                   headline_he="")


async def test_links_are_sent_and_index_kept():
    ex, comps = make(resp(CONFIRM))
    links = extract_links(CONFIRM_HTML)
    out = await ex.extract(sender="", subject="Confirm", body="", received=date.today(), brand="Zara", links=links)
    assert out.confirm_link_index == 1
    assert "<links>" in comps.calls[0]["messages"][1]["content"]


@pytest.mark.parametrize("info", [
    CONFIRM.model_copy(update={"confirm_link_index": 7}),                     # out of range
    CONFIRM.model_copy(update={"confirm_link_index": -1}),
    CONFIRM.model_copy(update={"kind": "newsletter", "confirm_link_index": 0}),  # only confirmations carry a link
])
async def test_bad_link_index_is_dropped(info):
    ex, _ = make(resp(info))
    out = await ex.extract(sender="", subject="", body="", received=date.today(), brand="Zara",
                           links=extract_links(CONFIRM_HTML))
    assert out.confirm_link_index is None


def test_is_sale_follows_kind():
    assert SALE.is_sale and not CONFIRM.is_sale
