"""A console session is renewed while it is used, up to a cap (#411).

It used to be one token for jwt_expiry_hours from the sign-in, renewed by
nothing, so a console left polling logged its user out exactly a day after
they signed in, mid-task.
"""
import time

import pytest

from jose import jwt

from backend.core import security
from backend.core.config import get_config
from backend.core.security import COOKIE_NAME, create_session_token
from tests.test_auth_hardening import API, PASSWORD, _login, hub  # noqa: F401

HOUR = 3600


def _claims(token):
    return jwt.get_unverified_claims(token)


def _session_at(monkeypatch, client, user, issued_ago, signed_in_ago=None):
    """Put a session cookie on `client` for `user` as if issued `issued_ago`
    seconds ago, by a sign-in `signed_in_ago` seconds ago."""
    now = int(time.time())
    monkeypatch.setattr(security, "_now", lambda: now - issued_ago)
    token = create_session_token(
        user, auth_time=None if signed_in_ago is None else now - signed_in_ago)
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


def _account_from_before_this_change(db, user):
    """The migration leaves existing accounts with no session generation,
    matching the tokens they hold."""
    user.session_generation = None
    db.commit()


def test_a_session_in_use_is_renewed_and_keeps_its_sign_in_time(hub, monkeypatch):
    client, _, admin, *_ = hub
    old = _session_at(monkeypatch, client, admin, issued_ago=20 * 60)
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
    client, _, admin, *_ = hub
    _session_at(monkeypatch, client, admin, issued_ago=60)
    r = client.get(f"{API}/dashboard")
    assert r.status_code == 200 and _set_cookie(r) is None


def test_a_session_at_its_cap_runs_out_when_it_was_going_to(hub, monkeypatch):
    client, _, admin, *_ = hub
    cap = get_config().security.session_max_days * 86400
    # Signed in just under the cap ago: a new token could not outlast this one.
    old = _session_at(monkeypatch, client, admin, issued_ago=20 * 60,
                      signed_in_ago=cap - 10 * 60)
    assert _claims(old)["exp"] <= _claims(old)["auth_time"] + cap
    r = client.get(f"{API}/dashboard")
    assert r.status_code == 200 and _set_cookie(r) is None


def test_no_renewal_reaches_past_the_cap(hub, monkeypatch):
    client, _, admin, *_ = hub
    cap = get_config().security.session_max_days * 86400
    # Issued 20 h ago, it runs out in 4 h; the cap is 10 h away, so a renewal
    # gives 10 h, not 24.
    old = _session_at(monkeypatch, client, admin, issued_ago=20 * HOUR,
                      signed_in_ago=cap - 10 * HOUR)
    assert _claims(old)["exp"] < _claims(old)["auth_time"] + cap
    r = client.get(f"{API}/dashboard")
    new = _claims(_token(_set_cookie(r)))
    assert new["exp"] == new["auth_time"] + cap


def test_a_session_from_before_this_change_is_renewed_too(hub, monkeypatch):
    """No iat or auth_time: its sign-in is worked out from its expiry."""
    client, db, admin, *_ = hub
    _account_from_before_this_change(db, admin)
    expiry = get_config().security.jwt_expiry_hours * HOUR
    old = security.create_access_token({"sub": "admin", "type": "management"})
    client.cookies.set(COOKIE_NAME, old, domain="testserver.local")
    monkeypatch.setattr(security, "_now", lambda: int(time.time()) + 20 * 60)
    new = _claims(_token(_set_cookie(client.get(f"{API}/dashboard"))))
    assert abs(new["auth_time"] - (_claims(old)["exp"] - expiry)) <= 5


def test_an_expired_session_is_still_refused(hub, monkeypatch):
    client, _, admin, *_ = hub
    expiry = get_config().security.jwt_expiry_hours * HOUR
    _session_at(monkeypatch, client, admin, issued_ago=expiry + 60)
    r = client.get(f"{API}/dashboard")
    assert r.status_code == 401 and _set_cookie(r) is None


def test_a_disabled_account_is_not_renewed(hub, monkeypatch):
    client, db, _, sysop, _ = hub
    _session_at(monkeypatch, client, sysop, issued_ago=20 * 60)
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
    client, _, admin, *_ = hub
    _session_at(monkeypatch, client, admin, issued_ago=20 * 60)
    r = client.post(f"{API}/auth/logout")
    assert r.status_code == 200
    headers = [h for h in r.headers.get_list("set-cookie") if h.startswith(f"{COOKIE_NAME}=")]
    assert headers and ('Max-Age=0' in headers[-1] or '=""' in headers[-1])


# -- #412 review: what a renewal must not do -------------------------------

def test_a_renewal_in_flight_cannot_bring_back_a_logged_out_session(hub, monkeypatch):
    """F1: a poll renewed the session while another tab logged out; its cookie
    arrived after the logout's delete."""
    client, _, admin, *_ = hub
    _session_at(monkeypatch, client, admin, issued_ago=20 * 60)
    renewed = _token(_set_cookie(client.get(f"{API}/dashboard")))
    assert client.post(f"{API}/auth/logout").status_code == 200
    client.cookies.set(COOKIE_NAME, renewed, domain="testserver.local")
    r = client.get(f"{API}/auth/me")
    assert r.status_code == 401 and _set_cookie(r) is None


def test_logging_out_ends_only_that_session(hub, monkeypatch):
    client, _, admin, *_ = hub
    other = _session_at(monkeypatch, client, admin, issued_ago=60)
    _session_at(monkeypatch, client, admin, issued_ago=60)
    assert client.post(f"{API}/auth/logout").status_code == 200
    client.cookies.set(COOKIE_NAME, other, domain="testserver.local")
    assert client.get(f"{API}/auth/me").status_code == 200


def test_a_session_from_before_this_change_can_be_logged_out(hub, monkeypatch):
    client, db, admin, *_ = hub
    _account_from_before_this_change(db, admin)
    old = security.create_access_token({"sub": "admin", "type": "management"})
    client.cookies.set(COOKIE_NAME, old, domain="testserver.local")
    monkeypatch.setattr(security, "_now", lambda: int(time.time()) + 20 * 60)
    renewed = _token(_set_cookie(client.get(f"{API}/dashboard")))
    assert client.post(f"{API}/auth/logout").status_code == 200
    for token in (old, renewed):
        client.cookies.set(COOKIE_NAME, token, domain="testserver.local")
        assert client.get(f"{API}/auth/me").status_code == 401


@pytest.mark.parametrize("change", [
    {"password": "A-brand-new-passphrase-9"},
    {"username": "renamed"},
    {"is_active": False},
])
def test_an_admins_change_to_an_account_ends_its_sessions(hub, monkeypatch, change):
    """F2: the account's sessions renewed for up to 14 days after it changed.
    A disabled account enabled again doesn't get them back."""
    client, _, admin, sysop, _ = hub
    victim = _session_at(monkeypatch, client, sysop, issued_ago=60)
    _session_at(monkeypatch, client, admin, issued_ago=60)
    assert client.put(f"{API}/users/{sysop.id}", json=change).status_code == 200
    if change.get("is_active") is False:
        assert client.put(f"{API}/users/{sysop.id}", json={"is_active": True}).status_code == 200
    client.cookies.set(COOKIE_NAME, victim, domain="testserver.local")
    r = client.get(f"{API}/auth/me")
    assert r.status_code == 401 and _set_cookie(r) is None


def test_an_admins_change_of_role_keeps_the_sessions(hub, monkeypatch):
    client, _, admin, sysop, _ = hub
    kept = _session_at(monkeypatch, client, sysop, issued_ago=60)
    _session_at(monkeypatch, client, admin, issued_ago=60)
    assert client.put(f"{API}/users/{sysop.id}", json={"full_name": "X"}).status_code == 200
    client.cookies.set(COOKIE_NAME, kept, domain="testserver.local")
    assert client.get(f"{API}/auth/me").status_code == 200


def test_a_renamed_accounts_old_name_given_to_another_is_not_theirs(hub, monkeypatch):
    """F2: a cookie names its account by username."""
    client, _, admin, sysop, _ = hub
    old_name = sysop.username
    victim = _session_at(monkeypatch, client, sysop, issued_ago=60)
    _session_at(monkeypatch, client, admin, issued_ago=60)
    assert client.put(f"{API}/users/{sysop.id}", json={"username": "renamed"}).status_code == 200
    assert client.put(f"{API}/users/{admin.id}", json={"username": old_name}).status_code == 200
    client.cookies.set(COOKIE_NAME, victim, domain="testserver.local")
    assert client.get(f"{API}/auth/me").status_code == 401


def test_removing_a_provider_sign_in_ends_its_sessions(hub, monkeypatch):
    client, db, admin, sysop, _ = hub
    sysop.idp_subject = "subject-1"
    db.commit()
    victim = _session_at(monkeypatch, client, sysop, issued_ago=60)
    _session_at(monkeypatch, client, admin, issued_ago=60)
    r = client.post(f"{API}/users/{sysop.id}/unlink")
    assert r.status_code == 200, r.text
    client.cookies.set(COOKIE_NAME, victim, domain="testserver.local")
    assert client.get(f"{API}/auth/me").status_code == 401


def test_changing_your_own_password_ends_your_other_sessions_not_this_one(hub, monkeypatch):
    client, _, admin, *_ = hub
    other = _session_at(monkeypatch, client, admin, issued_ago=60)
    _session_at(monkeypatch, client, admin, issued_ago=60)
    new = "A-brand-new-passphrase-9"
    r = client.post(f"{API}/auth/change-password",
                    json={"current_password": PASSWORD, "new_password": new,
                          "confirm_password": new})
    assert r.status_code == 200, r.text
    assert client.get(f"{API}/auth/me").status_code == 200
    client.cookies.set(COOKIE_NAME, other, domain="testserver.local")
    assert client.get(f"{API}/auth/me").status_code == 401


def test_a_session_past_a_lowered_cap_is_refused(hub, monkeypatch):
    """F3: a token issued under a longer lifetime outlived the cap."""
    client, _, admin, *_ = hub
    _session_at(monkeypatch, client, admin, issued_ago=60, signed_in_ago=30 * HOUR)
    monkeypatch.setattr(get_config().security, "session_max_days", 1)
    r = client.get(f"{API}/auth/me")
    assert r.status_code == 401 and _set_cookie(r) is None


def test_a_token_with_malformed_times_is_refused(hub):
    client, *_ = hub
    bad = security.create_access_token({"sub": "admin", "type": "management",
                                        "auth_time": "yesterday"})
    client.cookies.set(COOKIE_NAME, bad, domain="testserver.local")
    assert client.get(f"{API}/auth/me").status_code == 401


def test_an_account_from_before_this_change_gets_a_generation_at_its_first_change(hub, monkeypatch):
    client, db, admin, sysop, _ = hub
    _account_from_before_this_change(db, sysop)
    old = security.create_access_token({"sub": "board", "type": "management"})
    _session_at(monkeypatch, client, admin, issued_ago=60)
    r = client.put(f"{API}/users/{sysop.id}", json={"password": "A-brand-new-passphrase-9"})
    assert r.status_code == 200
    client.cookies.set(COOKIE_NAME, old, domain="testserver.local")
    assert client.get(f"{API}/auth/me").status_code == 401


def test_logging_out_with_a_cookie_that_ran_out_in_transit_still_ends_the_session(hub, monkeypatch):
    """F5: logout sent the original cookie just before it expired, and a
    poll's renewal of it (same sid, still valid) was on its way."""
    client, _, admin, *_ = hub
    expiry = get_config().security.jwt_expiry_hours * HOUR
    original = _session_at(monkeypatch, client, admin, issued_ago=expiry + 60)
    claims = _claims(original)
    assert claims["exp"] < time.time()
    renewed = create_session_token(admin, auth_time=claims["auth_time"], sid=claims["sid"])
    assert client.post(f"{API}/auth/logout").status_code == 200
    client.cookies.set(COOKIE_NAME, renewed, domain="testserver.local")
    assert client.get(f"{API}/auth/me").status_code == 401


def test_a_logout_the_hub_cannot_record_still_clears_the_cookie_and_says_so(hub, monkeypatch):
    """F4: a locked or full database made logout fail before the cookie went."""
    from sqlalchemy.exc import OperationalError

    import backend.api.management.auth as auth_api

    def locked(*_a, **_k):
        raise OperationalError("DELETE", {}, Exception("database is locked"))

    client, _, admin, *_ = hub
    _session_at(monkeypatch, client, admin, issued_ago=60)
    monkeypatch.setattr(auth_api, "revoke_session", locked)
    r = client.post(f"{API}/auth/logout")
    assert r.status_code == 503 and "may still work elsewhere" in r.json()["detail"]
    headers = [h for h in r.headers.get_list("set-cookie") if h.startswith(f"{COOKIE_NAME}=")]
    assert headers and ('Max-Age=0' in headers[-1] or '=""' in headers[-1])


def test_logging_out_with_a_forged_cookie_records_nothing(hub):
    from backend.models.database import RevokedSession
    client, db, *_ = hub
    forged = jwt.encode({"sub": "admin", "type": "management", "sid": "x", "exp": 1},
                        "not-the-secret", algorithm="HS256")
    client.cookies.set(COOKIE_NAME, forged, domain="testserver.local")
    assert client.post(f"{API}/auth/logout").status_code == 200
    assert db.query(RevokedSession).count() == 0
