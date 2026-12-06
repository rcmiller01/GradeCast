"""Who an email says it is from (alpha plan M2.12).

Until now an email sent with no sender address set came from ``noreply@impressable.app``: an old name,
on a domain nobody has checked GradeCast may send for, so a mail service would refuse it or file it as
spam. The sending address is the owner's to choose (plan decision 11). With none set there is none:
a real mail service sends nothing and says why, and sign-up, whose confirm link goes by email, is not
offered. Writing emails to the log (``console``, the default) needs no address and works as before.
"""
import asyncio
import logging

import pytest

from app.services import email_service

ADDRESS = "hello@gradecast.example"


@pytest.fixture(autouse=True)
def no_mail_settings(monkeypatch):
    for name in ("EMAIL_BACKEND", "EMAIL_FROM_ADDRESS", "EMAIL_FROM_NAME", "SMTP_USERNAME", "SMTP_PASSWORD"):
        monkeypatch.delenv(name, raising=False)


class FakeSmtp:
    sent = []

    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def starttls(self):
        pass

    def send_message(self, message):
        FakeSmtp.sent.append(message)


def send(**kwargs):
    return asyncio.run(email_service.send_email("tester@example.com", "Your comic is ready to check", "<p>hi</p>", "hi", **kwargs))


def test_there_is_no_sender_address_unless_one_is_set():
    assert email_service.get_email_config()["from_address"] == ""
    assert email_service.sender_problem() is None                      # writing to the log needs none


@pytest.mark.parametrize("backend", ["smtp", "sendgrid", "ses"])
def test_a_real_mail_service_with_no_sender_sends_nothing_and_says_why(monkeypatch, caplog, backend):
    monkeypatch.setenv("EMAIL_BACKEND", backend)
    monkeypatch.setattr(email_service.smtplib, "SMTP", lambda *a, **k: pytest.fail("a connection was opened"))
    assert "EMAIL_FROM_ADDRESS" in email_service.sender_problem()
    with caplog.at_level(logging.ERROR):
        assert send() is False
    assert "EMAIL_FROM_ADDRESS" in caplog.text
    assert "tester@example.com" not in caplog.text                     # the error names the setting, not a person


def test_with_a_sender_set_the_email_comes_from_it_under_the_gradecast_name(monkeypatch):
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.setenv("EMAIL_FROM_ADDRESS", ADDRESS)
    monkeypatch.setattr(email_service.smtplib, "SMTP", FakeSmtp)
    FakeSmtp.sent.clear()
    assert email_service.sender_problem() is None
    assert send() is True
    assert FakeSmtp.sent[0]["From"] == f"GradeCast <{ADDRESS}>"


def test_writing_to_the_log_still_works_with_no_sender(caplog):
    with caplog.at_level(logging.INFO):
        assert send() is True
