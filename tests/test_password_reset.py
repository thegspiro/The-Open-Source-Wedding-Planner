"""Password reset links, closing sign-ups, and sessions tied to the password."""

import ssl
from email.mime.text import MIMEText

import pytest
from itsdangerous import TimestampSigner

import email_service
import password_reset
from models import User, db

NEW_PASSWORD = "BrandNewPass1"


@pytest.fixture
def mail(app, monkeypatch):
    """Email configured, with messages collected instead of sent."""
    monkeypatch.setenv("SMTP_USER", "sender@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    monkeypatch.setitem(app.config, "APP_URL", "https://wedding.example.com/")
    sent = []
    monkeypatch.setattr(password_reset, "_send_in_background", sent.append)
    return sent


def _body(message):
    return message.get_payload(decode=True).decode()


def _token(user_id):
    return password_reset.make_reset_token(db.session.get(User, user_id))


def _reset(client, token, password=NEW_PASSWORD, confirm=None):
    return client.post(f"/reset-password/{token}",
                       data={"new_password": password, "confirm_password": confirm or password})


def _login(client, password):
    return client.post("/login", data={"email": "test@example.com", "password": password})


def test_the_emailed_link_sets_a_new_password(client, seed_data, mail):
    client.post("/forgot-password", data={"email": " Test@Example.com "})
    assert [m["To"] for m in mail] == ["test@example.com"]
    link = next(line for line in _body(mail[0]).splitlines() if line.startswith("https://"))
    path = link.removeprefix("https://wedding.example.com")
    assert client.get(path).status_code == 200

    assert _reset(client, path.rsplit("/", 1)[1]).headers["Location"].endswith("/login")
    assert _login(client, "TestPassword1!").status_code == 200  # old one refused
    assert _login(client, NEW_PASSWORD).status_code == 302


def test_the_link_ignores_a_forged_host_header(client, seed_data, mail):
    client.post("/forgot-password", data={"email": "test@example.com"},
                headers={"Host": "evil.example", "X-Forwarded-Host": "evil.example"})
    assert all("evil.example" not in _body(m) for m in mail)


def test_unknown_and_known_addresses_get_the_same_answer(client, seed_data, mail):
    pages = [client.post("/forgot-password", data={"email": email}, follow_redirects=True).data
             for email in ("nobody@example.com", "test@example.com")]
    assert pages[0] == pages[1]
    assert len(mail) == 1


def test_one_account_is_not_flooded_with_email(client, seed_data, mail):
    for _ in range(6):
        client.post("/forgot-password", data={"email": "test@example.com"})
    assert len(mail) == 3


@pytest.mark.parametrize("app_url", ["", "javascript:alert(1)", "wedding.example.com"])
def test_nothing_is_sent_without_a_usable_app_url(app, client, seed_data, mail, monkeypatch, app_url):
    monkeypatch.setitem(app.config, "APP_URL", app_url)
    page = client.post("/forgot-password", data={"email": "test@example.com"}).get_data(as_text=True)
    assert "can't send reset emails" in page or "can&#39;t send reset emails" in page
    assert mail == []


def test_a_link_works_only_once(client, seed_data):
    token = _token(seed_data["user_id"])
    assert _reset(client, token).status_code == 302
    assert client.get(f"/reset-password/{token}").status_code == 400
    assert _reset(client, token, "AnotherPass12").status_code == 400
    assert _login(client, NEW_PASSWORD).status_code == 302


def test_a_link_expires_after_an_hour(client, seed_data, monkeypatch):
    now = TimestampSigner("x").get_timestamp()
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: now - 3601)
    token = _token(seed_data["user_id"])
    monkeypatch.undo()
    assert client.get(f"/reset-password/{token}").status_code == 400


def test_tampered_and_foreign_tokens_are_refused(app, client, seed_data):
    token = _token(seed_data["user_id"])
    other = password_reset.URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="something-else")
    for bad in (token[:-2] + "xx", "junk", other.dumps([seed_data["user_id"], "x"])):
        assert client.get(f"/reset-password/{bad}").status_code == 400


@pytest.mark.parametrize("password,confirm", [("short", "short"), (NEW_PASSWORD, "Different123")])
def test_a_bad_new_password_changes_nothing(client, seed_data, password, confirm):
    assert _reset(client, _token(seed_data["user_id"]), password, confirm).status_code == 200
    assert _login(client, "TestPassword1!").status_code == 302


def test_the_reset_page_is_not_cached(client, seed_data):
    assert client.get(f"/reset-password/{_token(seed_data['user_id'])}").headers["Cache-Control"] == "no-store"


def test_reset_needs_a_csrf_token(client, seed_data):
    response = client.post(f"/reset-password/{_token(seed_data['user_id'])}", csrf=False,
                           data={"new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD})
    assert response.status_code == 403


def test_the_command_prints_a_working_link(app, client, seed_data):
    runner = app.test_cli_runner()
    result = runner.invoke(args=["reset-password", "Test@example.com"])
    assert result.exit_code == 0, result.output
    path = next(line for line in result.output.splitlines() if line.startswith("/reset-password/"))
    assert client.get(path).status_code == 200
    assert runner.invoke(args=["reset-password", "nobody@example.com"]).exit_code != 0


def test_a_reset_signs_out_other_devices(app, client, seed_data):
    _login(client, "TestPassword1!")
    assert client.get("/settings").status_code == 200
    assert _reset(app.test_client(), _token(seed_data["user_id"])).status_code == 302
    assert client.get("/settings").status_code == 302


def test_changing_the_password_keeps_this_device_and_signs_out_others(app, client, seed_data):
    other = app.test_client()
    for device in (client, other):
        _login(device, "TestPassword1!")
    client.post("/password", data={"current_password": "TestPassword1!", "new_password": NEW_PASSWORD,
                                   "confirm_password": NEW_PASSWORD})
    assert client.get("/settings").status_code == 200
    assert other.get("/settings").status_code == 302


def test_a_session_from_before_the_update_has_to_log_in_again(client, seed_data):
    with client.session_transaction(link_password=False) as sess:
        sess["user_id"] = seed_data["user_id"]
    response = client.get("/settings")
    assert response.status_code == 302 and "/login" in response.headers["Location"]
    _login(client, "TestPassword1!")
    assert client.get("/settings").status_code == 200


def test_reset_links_are_only_sent_to_a_trusted_mail_server(app, monkeypatch):
    contexts = []

    class Server:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context=None):
            contexts.append(context)

        def login(self, *args):
            pass

        def send_message(self, msg):
            pass

    class RunNow:
        def __init__(self, target, args, kwargs, daemon):
            self.start = lambda: target(*args, **kwargs)

    monkeypatch.setenv("SMTP_USER", "sender@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    monkeypatch.setattr(email_service.smtplib, "SMTP", Server)
    monkeypatch.setattr(password_reset.threading, "Thread", RunNow)
    password_reset._send_in_background(MIMEText("link"))
    assert contexts[0].verify_mode == ssl.CERT_REQUIRED and contexts[0].check_hostname


def _sign_up(client, email="new@example.com"):
    return client.post("/register", data={"name": "New", "email": email, "password": NEW_PASSWORD,
                                          "confirm_password": NEW_PASSWORD, "user_type": "self"})


def test_closed_sign_ups_refuse_new_accounts_and_hide_the_links(app, client, seed_data, monkeypatch):
    monkeypatch.setitem(app.config, "ALLOW_REGISTRATION", False)
    assert client.get("/register").status_code == 403
    assert _sign_up(client).status_code == 403
    assert User.query.count() == 1
    assert 'href="/register"' not in client.get("/login").get_data(as_text=True)


def test_the_first_account_can_be_created_while_closed(app, client, database, monkeypatch):
    monkeypatch.setitem(app.config, "ALLOW_REGISTRATION", False)
    assert _sign_up(client).status_code == 302
    assert _sign_up(app.test_client(), "second@example.com").status_code == 403


def test_sign_ups_are_open_by_default(app, client, seed_data):
    assert app.config["ALLOW_REGISTRATION"] is True
    assert 'href="/register"' in client.get("/login").get_data(as_text=True)
    assert _sign_up(client).status_code == 302
