"""What the mails say: every kind has a text and an HTML version with the same links."""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest

from tests.integration.helpers import Env, make_settings
from wikiwoowoo.db.repos import run_endings
from wikiwoowoo.worker.emails import _build_email_message
from wikiwoowoo.worker.leader import MaintenanceLeader

pytestmark = pytest.mark.integration

BASE = "https://research.example.com"
PASSWORD = "correct-horse-battery-staple"


async def _take_mail(env: Env, subject: str) -> dict[str, Any]:
    """Return the one queued mail and empty the queue."""
    mail = await env.one("DELETE FROM outbound_emails RETURNING subject, body_text, body_html")
    assert mail["subject"].startswith(subject)
    allowed = (f"{BASE}/", "https://en.wikipedia.org/")
    for link in re.findall(r'(?:href|src)="([^"]*)"', mail["body_html"]):
        assert link.startswith(allowed)
        assert link in mail["body_text"]
    return mail


def _token(mail: dict[str, Any], page: str) -> str:
    match = re.search(rf"{BASE}/{page}\?token=([\w-]+)", mail["body_text"])
    assert match is not None
    assert f'href="{match[0]}"' in mail["body_html"]
    return match[1]


async def test_account_mails(env: Env) -> None:
    account = {"email": "mail-texts@example.com", "password": PASSWORD}
    await env.client.post("/v1/auth/register", json=account)
    mail = await _take_mail(env, "Verify your WikiWooWoo email address")
    assert "Welcome" in mail["body_text"] and "Welcome" in mail["body_html"]
    verified = await env.client.post("/v1/auth/verify", json={"token": _token(mail, "verify")})
    session = {"Authorization": f"Bearer {verified.json()['access_token']}"}

    await env.client.post("/v1/auth/register", json=account)
    mail = await _take_mail(env, "You already have a WikiWooWoo account")
    assert f"{BASE}/login" in mail["body_text"]

    token_name = "<i>laptop</i>"
    created = await env.client.post(
        "/v1/tokens", json={"name": token_name, "scopes": ["runs:read"]}, headers=session
    )
    assert created.status_code == 201, created.text
    await env.client.post("/v1/auth/password-reset/request", json={"email": account["email"]})
    mail = await _take_mail(env, "Reset your WikiWooWoo password")
    assert "1 hour" in mail["body_text"] and "1 hour" in mail["body_html"]

    confirmed = await env.client.post(
        "/v1/auth/password-reset/confirm",
        json={"token": _token(mail, "reset-password"), "new_password": f"new-{PASSWORD}"},
    )
    assert confirmed.status_code == 200
    mail = await _take_mail(env, "Your WikiWooWoo password was changed")
    assert token_name in mail["body_text"]
    assert token_name not in mail["body_html"]
    assert "&lt;i&gt;laptop&lt;/i&gt;" in mail["body_html"]


def _citation(number: int, title: str, url: str) -> dict[str, Any]:
    return {
        "citation_no": number,
        "page_id": number,
        "rev_id": 1,
        "title": title,
        "url": url,
        "permalink": url,
        "passage_text": "Mars is red.",
        "evidence_label": "S1",
    }


async def _mail_of_ended_run(env: Env, *, failed: bool = False, summary: bool = True) -> Any:
    ctx, _ = await env.user("reader")
    run_id = await env.run(ctx)
    await env.execute("UPDATE runs SET question = 'Is <b>Mars</b> red?' WHERE id = %s", run_id)
    async with env.pool.connection() as conn:
        if failed:
            await run_endings.fail_run(
                conn, run_id=run_id, end_reason="timeout", error_payload={}, worker_id="w1"
            )
        else:
            await run_endings.complete_run(
                conn,
                run_id=run_id,
                end_reason="gaps_reported",
                worker_id="w1",
                answer_payload={
                    "summary": "Yes, <em>rust</em> makes it red.",
                    "gaps": [{"kind": "no_evidence", "detail": "Nothing on <u>shades</u>."}],
                },
                citations=[
                    _citation(1, "Mars", "https://en.wikipedia.org/wiki/Mars"),
                    _citation(2, "Mars", "https://en.wikipedia.org/wiki/Mars"),
                    _citation(3, "Elsewhere", "https://elsewhere.example/"),
                ],
            )
        await conn.commit()
    await env.execute("UPDATE notifications SET browser_deadline_at = now()")
    settings = env.settings.model_copy(update={"EMAIL_INCLUDE_ANSWER_SUMMARY": summary})
    leader = MaintenanceLeader(pool=env.pool, db_url=env.db_url, settings=settings)
    async with env.pool.connection() as conn:
        await leader.run_5s_jobs(conn)
        await conn.commit()
    mail = await _take_mail(env, "[WikiWooWoo] Research")
    assert f"?run={run_id}" in mail["body_text"] and f"?run={run_id}" in mail["body_html"]
    assert "Is &lt;b&gt;Mars&lt;/b&gt; red?" in mail["body_html"]
    return mail


async def test_finished_run_mail_has_summary_sources_and_gaps(env: Env) -> None:
    mail = await _mail_of_ended_run(env)
    assert "Yes, <em>rust</em> makes it red." in mail["body_text"]
    assert "Yes, &lt;em&gt;rust&lt;/em&gt; makes it red." in mail["body_html"]
    assert "Nothing on &lt;u&gt;shades&lt;/u&gt;." in mail["body_html"]
    assert mail["body_text"].count("https://en.wikipedia.org/wiki/Mars") == 1
    assert "Elsewhere" in mail["body_html"]
    assert "elsewhere.example" not in mail["body_text"] + mail["body_html"]


async def test_summary_setting_keeps_the_answer_out_of_the_mail(env: Env) -> None:
    mail = await _mail_of_ended_run(env, summary=False)
    for body in (mail["body_text"], mail["body_html"]):
        assert not re.search("rust|shades|wikipedia.org|Elsewhere", body)


async def test_failed_run_mail_says_why(env: Env) -> None:
    mail = await _mail_of_ended_run(env, failed=True)
    for body in (mail["body_text"], mail["body_html"]):
        assert "Your research run failed" in body
        assert "Reason: timed out." in body


@pytest.mark.parametrize(
    ("configured", "shown"),
    [
        ("no-reply@example.com", "WikiWooWoo <no-reply@example.com>"),
        ("Research <no-reply@example.com>", "Research <no-reply@example.com>"),
    ],
)
def test_sender_has_a_name(configured: str, shown: str) -> None:
    message = _build_email_message(
        make_settings("postgresql://unused", SMTP_FROM=configured),
        email_id=uuid.uuid4(),
        to_address="reader@example.com",
        subject="Hello",
        body_text="Hello",
    )
    assert message["From"] == shown
