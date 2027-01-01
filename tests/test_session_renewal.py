"""A console session is renewed while it is used, up to a cap (#411).

It used to be one token for jwt_expiry_hours from the sign-in, renewed by
nothing, so a console left polling logged its user out exactly a day after
they signed in, mid-task.
"""
import time

from jose import jwt

from backend.core import security
from backend.core.config import get_config
from backend.core.security import COOKIE_NAME, create_session_token
from tests.test_auth_hardening import API, _login, hub  # noqa: F401

HOUR = 3600


def _claims(token):
    return jwt.get_unverified_claims(token)


def _session_at(monkeypatch, client, username, issued_ago, signed_in_ago=None, **extra):
    """Put a session cookie on `client` as if issued `issued_ago` seconds ago,
    by a sign-in `signed_in_ago` seconds ago."""
    now = int(time.time())
    monkeypatch.setattr(security, "_now", lambda: now - issued_ago)
    token = create_session_token(
        username, auth_time=None if signed_in_ago is None else now - signed_in_ago)
    monkeypatch.setattr(security, "_now", lambda: now)
    client.cookies.set(COOKIE_NAME, token, domain="testserver.local")
    return token


def _set_cookie(response):
    """The session cookie the response sets, or None."""
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{COOKIE_NAME}="):
            return header
    return None


def _token(header):
    return header.split(";", 1)[0].split("=", 1)[1]


def test_a_session_in_use_is_renewed_and_keeps_its_sign_in_time(hub, monkeypatch):
    client, *_ = hub
    old = _session_at(monkeypatch, client, "admin", issued_ago=20 * 60)
    r = client.get(f"{API}/dashboard")
    assert r.status_code == 200
    header = _set_cookie(r)
    assert header is not None and "HttpOnly" in header
    new = _claims(_token(header))
    assert new["auth_time"] == _claims(old)["auth_time"]
    assert new["exp"] > _claims(old)["exp"]
    expiry = get_config().security.jwt_expiry_hours * HOUR
    assert abs(new["exp"] - (int(time.time()) + expiry)) <= 5


def test_a_fresh_session_is_not_reissued_on_every_poll(hub, monkeypatch):
    client, *_ = hub
    _session_at(monkeypatch, client, "admin", issued_ago=60)
    r = client.get(f"{API}/dashboard")
    assert r.status_code == 200 and _set_cookie(r) is None


def test_a_session_at_its_cap_runs_out_when_it_was_going_to(hub, monkeypatch):
    client, *_ = hub
    cap = get_config().security.session_max_days * 86400
    # Signed in just under the cap ago: a new token could not outlast this one.
    old = _session_at(monkeypatch, client, "admin", issued_ago=20 * 60,
                      signed_in_ago=cap - 10 * 60)
    assert _claims(old)["exp"] <= _claims(old)["auth_time"] + cap
    r = client.get(f"{API}/dashboard")
    assert r.status_code == 200 and _set_cookie(r) is None


def test_no_renewal_reaches_past_the_cap(hub, monkeypatch):
    client, *_ = hub
    cap = get_config().security.session_max_days * 86400
    # Issued 20 h ago, it runs out in 4 h; the cap is 10 h away, so a renewal
    # gives 10 h, not 24.
    old = _session_at(monkeypatch, client, "admin", issued_ago=20 * HOUR,
                      signed_in_ago=cap - 10 * HOUR)
    assert _claims(old)["exp"] < _claims(old)["auth_time"] + cap
    r = client.get(f"{API}/dashboard")
    new = _claims(_token(_set_cookie(r)))
    assert new["exp"] == new["auth_time"] + cap


def test_a_session_from_before_this_change_is_renewed_too(hub, monkeypatch):
    """No iat or auth_time: its sign-in is worked out from its expiry."""
    client, *_ = hub
    expiry = get_config().security.jwt_expiry_hours * HOUR
    old = security.create_access_token({"sub": "admin", "type": "management"})
    client.cookies.set(COOKIE_NAME, old, domain="testserver.local")
    monkeypatch.setattr(security, "_now", lambda: int(time.time()) + 20 * 60)
    new = _claims(_token(_set_cookie(client.get(f"{API}/dashboard"))))
    assert abs(new["auth_time"] - (_claims(old)["exp"] - expiry)) <= 5


def test_an_expired_session_is_still_refused(hub, monkeypatch):
    client, *_ = hub
    expiry = get_config().security.jwt_expiry_hours * HOUR
    _session_at(monkeypatch, client, "admin", issued_ago=expiry + 60)
    r = client.get(f"{API}/dashboard")
    assert r.status_code == 401 and _set_cookie(r) is None


def test_a_disabled_account_is_not_renewed(hub, monkeypatch):
    client, db, _, sysop, _ = hub
    _session_at(monkeypatch, client, "board", issued_ago=20 * 60)
    sysop.is_active = False
    db.commit()
    r = client.get(f"{API}/dashboard")
    assert r.status_code == 403 and _set_cookie(r) is None


def test_a_sign_in_sets_a_session_with_its_sign_in_time(hub):
    client, *_ = hub
    r = _login(client, "admin")
    claims = _claims(_token(_set_cookie(r)))
    assert claims["type"] == "management" and claims["auth_time"] == claims["iat"]


def test_logging_out_a_session_due_renewal_still_clears_it(hub, monkeypatch):
    client, *_ = hub
    _session_at(monkeypatch, client, "admin", issued_ago=20 * 60)
    r = client.post(f"{API}/auth/logout")
    assert r.status_code == 200
    headers = [h for h in r.headers.get_list("set-cookie") if h.startswith(f"{COOKIE_NAME}=")]
    assert headers and ('Max-Age=0' in headers[-1] or '=""' in headers[-1])
