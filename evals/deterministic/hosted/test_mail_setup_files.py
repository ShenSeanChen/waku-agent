"""DETERMINISTIC EVAL -- the file names a draft may carry, typed on /setup
(spec 031, task G8).

On hosted Waku no chat can answer a parked call yet (spec 029, group C), so
the agent's `mail_attachable` cannot change the list there. Until it can, the
person types the names on https://agent.waku.one/setup, in their own signed-in
session, where a mail cannot reach.

The page sends one JSON POST per change from its own script, so the gateway's
CSRF pair (JSON and this host's Origin) guards it like every other POST. The
tests drive the real Gateway, ControlDb, Connect and Mail. Google is never
called: changing the list reads no mail.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
from gatewaylib import APEX, FakeSpawner, FakeVendor, Harness, sign_in

from hosted.gateway import setup_page
from hosted.gateway.app import STATIC_FILES
from hosted.gateway.mail import MAX_ALLOWED_NAMES

COOKIE = "__Host-waku_session"
PATH = setup_page.MAIL_FILES_PATH
KIT = "Sean Chen · Media Kit.pdf"


@pytest.fixture
def gmail():
    fake = FakeVendor("gmail")
    fake.start()
    yield fake
    fake.stop()


def _harness(tmp_path, gmail: FakeVendor | None = None) -> Harness:
    built = Harness(tmp_path, FakeSpawner())
    if gmail is not None:
        # Gmail is offered only with the Google client this server registered.
        built.connect_clients = {"gmail": ("fake-client.apps.googleusercontent.com",
                                           "FAKE-google-client-secret")}
        built.use_connect(gmail=gmail)
    return built


def _run(harness: Harness, body):
    async def run():
        await harness.start()
        try:
            return await body()
        finally:
            await harness.stop()

    return asyncio.run(run())


async def _change(harness: Harness, cookie: str | None, payload, **kwargs):
    status, _, body = await harness.json_post(
        PATH, payload, host=APEX, cookie=f"{COOKIE}={cookie}" if cookie else None, **kwargs)
    return status, json.loads(body) if body else None


async def _page(harness: Harness, cookie: str | None) -> tuple[str, dict]:
    status, headers, body = await harness.send(
        "GET", "/setup", host=APEX, cookie=f"{COOKIE}={cookie}" if cookie else None)
    assert status == 200
    return body.decode("utf-8"), headers


def test_a_name_typed_on_the_page_is_allowed_and_can_be_removed(tmp_path, gmail):
    harness = _harness(tmp_path, gmail)

    async def body():
        tenant_id, cookie, _ = await sign_in(harness)
        added = await _change(harness, cookie, {"action": "add", "name": KIT})
        again = await _change(harness, cookie, {"action": "add", "name": KIT})
        listed = harness.store.mail_files(tenant_id)
        removed = await _change(harness, cookie, {"action": "remove", "name": KIT})
        return added, again, listed, removed, harness.store.mail_files(tenant_id)

    added, again, listed, removed, after = _run(harness, body)
    assert added == (200, {"ok": True, "names": [KIT]})
    assert again == (200, {"ok": True, "names": [KIT]})   # once, not twice
    assert listed == [KIT]
    assert removed == (200, {"ok": True, "names": []})
    assert after == []


def test_each_person_changes_only_their_own_list(tmp_path, gmail):
    harness = _harness(tmp_path, gmail)

    async def body():
        ana, ana_cookie, _ = await sign_in(harness)
        bob, _, _ = await sign_in(harness, sub="sub-bob", email="bob@example.com")
        await _change(harness, ana_cookie, {"action": "add", "name": KIT})
        return harness.store.mail_files(ana), harness.store.mail_files(bob)

    ana_names, bob_names = _run(harness, body)
    assert ana_names == [KIT]
    assert bob_names == []


def test_a_name_that_is_not_a_file_name_or_type_is_refused_in_words(tmp_path, gmail):
    harness = _harness(tmp_path, gmail)

    async def body():
        tenant_id, cookie, _ = await sign_in(harness)
        answers = (await _change(harness, cookie, {"action": "add", "name": "../kit.pdf"}),
                   await _change(harness, cookie, {"action": "add", "name": "kit.docx"}),
                   await _change(harness, cookie, {"action": "add", "name": ""}))
        return harness.store.mail_files(tenant_id), *answers

    names, path, docx, empty = _run(harness, body)
    for status, answer in (path, docx, empty):
        assert status == 400
        assert answer["ok"] is False and answer["message"]
    assert path[1]["error"] == empty[1]["error"] == "bad_name"
    assert docx[1]["error"] == "file_type"
    assert "kit.docx" in docx[1]["message"]
    assert names == []


def test_the_list_has_a_limit(tmp_path, gmail):
    harness = _harness(tmp_path, gmail)

    async def body():
        _, cookie, _ = await sign_in(harness)
        for number in range(MAX_ALLOWED_NAMES):
            assert (await _change(harness, cookie,
                                  {"action": "add", "name": f"kit-{number}.pdf"}))[0] == 200
        return await _change(harness, cookie, {"action": "add", "name": "one-more.pdf"})

    status, answer = _run(harness, body)
    assert status == 400
    assert answer["error"] == "too_many_names"


def test_only_the_persons_own_page_can_change_the_list(tmp_path, gmail):
    harness = _harness(tmp_path, gmail)

    async def body():
        tenant_id, cookie, _ = await sign_in(harness)
        answers = (
                await _change(harness, None, {"action": "add", "name": KIT}),
                # Another site's page cannot send it: the Origin is not ours.
                await harness.json_post(PATH, {"action": "add", "name": KIT}, host=APEX,
                                        cookie=f"{COOKIE}={cookie}",
                                        origin="https://evil.example"),
                # Nor a plain form on another site: it cannot send JSON.
                await harness.send("POST", PATH, host=APEX, cookie=f"{COOKIE}={cookie}",
                                   body=b"action=add&name=kit.pdf",
                                   headers={"Content-Type":
                                            "application/x-www-form-urlencoded",
                                            "Origin": f"https://{APEX}"}),
                # And a link cannot: the route is a POST.
                await harness.send("GET", f"{PATH}?action=add&name=kit.pdf", host=APEX,
                                   cookie=f"{COOKIE}={cookie}"),
                # The agent's own way, `list`, is not the page's: it shows the list.
                await _change(harness, cookie, {"action": "list"}),
                await _change(harness, cookie, ["add", KIT]))
        return harness.store.mail_files(tenant_id), *answers

    names, signed_out, cross_site, form, by_link, listing, not_object = _run(harness, body)
    assert signed_out[0] == 401
    assert cross_site[0] == form[0] == 415
    assert by_link[0] == 404
    assert listing[0] == not_object[0] == 400
    assert names == []


def test_without_gmail_on_this_server_the_route_says_so(tmp_path):
    harness = _harness(tmp_path)

    async def body():
        _, cookie, _ = await sign_in(harness)
        page, headers = await _page(harness, cookie)
        return await _change(harness, cookie, {"action": "add", "name": KIT}), page, headers

    (status, answer), page, headers = _run(harness, body)
    assert status == 503
    assert answer["error"] == setup_page.MAIL_FILES_OFF
    # And the page shows no list and runs no script.
    assert 'id="mail-files"' not in page
    assert "<script" not in page
    assert "script-src" not in headers["content-security-policy"]


def test_the_page_lists_the_names_escaped_and_runs_only_its_own_script(tmp_path, gmail):
    harness = _harness(tmp_path, gmail)
    hostile = 'a"><img src=x onerror=alert(1)>.pdf'

    async def body():
        tenant_id, cookie, _ = await sign_in(harness)
        harness.store.add_mail_file(tenant_id, KIT)
        harness.store.add_mail_file(tenant_id, hostile)
        signed_in_page = await _page(harness, cookie)
        signed_out_page = await _page(harness, None)
        return signed_in_page, signed_out_page

    (page, headers), (signed_out, _) = _run(harness, body)
    assert 'id="mail-files"' in page
    assert re.search(r'data-file="Sean Chen · Media Kit\.pdf"', page)
    assert "<img src=x" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;.pdf" in page
    assert 'id="mail-file-name"' in page
    scripts = re.findall(r"<script[^>]*>", page)
    assert scripts == ['<script src="/auth/static/setup.js" defer>']
    policy = headers["content-security-policy"]
    assert "script-src 'self'" in policy and "connect-src 'self'" in policy
    assert "unsafe-inline" not in policy
    # Native form posts stay off: the script sends JSON, so the CSRF pair holds.
    assert "form-action 'none'" in policy
    # A visitor who has not signed in sees no list and no script.
    assert 'id="mail-files"' not in signed_out
    assert "<script" not in signed_out


def test_the_script_is_served_and_posts_json_to_the_route():
    assert STATIC_FILES["setup.js"] == ("setup.js", "text/javascript")
    source = (setup_page.TEMPLATE.parent.parent / "gateway" / "static" / "setup.js").read_text(
        encoding="utf-8")
    assert setup_page.MAIL_FILES_PATH in source
    assert "application/json" in source
    assert "innerHTML" not in source        # names are the person's text: textContent only
