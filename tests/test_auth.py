"""Tests for GeneracAuth refresh + Auth0 ULP form-parser error handling."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import aiohttp
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from custom_components.generac.auth import _authorize
from custom_components.generac.auth import _exchange_code
from custom_components.generac.auth import _handle_custom_prompt
from custom_components.generac.auth import _identifier_step
from custom_components.generac.auth import _password_step
from custom_components.generac.auth import _post_login_form
from custom_components.generac.auth import _post_mfa_challenge
from custom_components.generac.auth import DPoPKey
from custom_components.generac.auth import GeneracAuth
from custom_components.generac.auth import GeneracLoginFlow
from custom_components.generac.auth import IDENTIFIER_URL
from custom_components.generac.auth import InvalidCredentialsError
from custom_components.generac.auth import InvalidGrantError
from custom_components.generac.auth import InvalidMfaCodeError
from custom_components.generac.auth import MfaRequiredError
from custom_components.generac.auth import MfaUnsupportedError
from custom_components.generac.auth import PASSWORD_URL
from custom_components.generac.auth import REQUEST_TIMEOUT
from custom_components.generac.auth import TOKEN_URL


def _acm(resp):
    """Wrap a response object as an async context manager."""
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


def _token_resp(status: int, body: dict, dpop_nonce: str | None = None):
    resp = MagicMock()
    resp.status = status
    resp.text = AsyncMock(return_value=json.dumps(body))
    resp.headers = MagicMock()
    resp.headers.get = MagicMock(return_value=dpop_nonce)
    return resp


def _make_auth(refresh_token: str = "rt-OLD") -> GeneracAuth:
    session = MagicMock()
    key = DPoPKey.generate()
    return GeneracAuth(session, refresh_token, key, email="user@example.com")


# ---------------------------------------------------------------------------
# P0: refresh-token persist callback + invalid_grant handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_persist_callback_fires_on_rotation():
    """When Auth0 rotates the refresh token, the persist callback must run."""
    auth = _make_auth(refresh_token="rt-OLD")
    auth._session.post = MagicMock(
        return_value=_acm(
            _token_resp(
                200,
                {
                    "access_token": "AT-1",
                    "expires_in": 3600,
                    "refresh_token": "rt-NEW",
                    "scope": "openid",
                    "token_type": "Bearer",
                },
            )
        )
    )

    persist_cb = AsyncMock()
    auth.set_refresh_token_persist_callback(persist_cb)

    await auth._refresh()

    assert auth._access_token == "AT-1"
    assert auth._refresh_token == "rt-NEW"
    persist_cb.assert_awaited_once_with("rt-NEW")


@pytest.mark.asyncio
async def test_refresh_persist_callback_not_called_when_rt_unchanged():
    """If the server returns the same RT (no rotation), do NOT call the persist cb."""
    auth = _make_auth(refresh_token="rt-OLD")
    auth._session.post = MagicMock(
        return_value=_acm(
            _token_resp(
                200,
                {
                    "access_token": "AT-1",
                    "expires_in": 3600,
                    "refresh_token": "rt-OLD",
                },
            )
        )
    )

    persist_cb = AsyncMock()
    auth.set_refresh_token_persist_callback(persist_cb)

    await auth._refresh()

    assert auth._refresh_token == "rt-OLD"
    persist_cb.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_persist_callback_not_called_when_omitted():
    """If the server omits refresh_token entirely, do NOT call the persist cb."""
    auth = _make_auth(refresh_token="rt-OLD")
    auth._session.post = MagicMock(
        return_value=_acm(
            _token_resp(
                200,
                {"access_token": "AT-1", "expires_in": 3600},
            )
        )
    )

    persist_cb = AsyncMock()
    auth.set_refresh_token_persist_callback(persist_cb)

    await auth._refresh()

    assert auth._refresh_token == "rt-OLD"
    persist_cb.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_invalid_grant_raises():
    """A 400 invalid_grant from the token endpoint must raise InvalidGrantError."""
    auth = _make_auth(refresh_token="rt-REVOKED")
    auth._session.post = MagicMock(
        return_value=_acm(
            _token_resp(
                400,
                {"error": "invalid_grant", "error_description": "rt revoked"},
            )
        )
    )

    with pytest.raises(InvalidGrantError):
        await auth._refresh()


@pytest.mark.asyncio
async def test_refresh_invalid_grant_403_raises():
    """Generac returns invalid_grant with HTTP 403, not the RFC-standard 400.

    Regression: the old `status == 400` guard let this fall through to a
    generic RuntimeError, so the coordinator hit its catch-all ("Unexpected
    error refreshing Generac data") instead of ConfigEntryAuthFailed — every
    entity went unavailable with no reauth prompt.
    """
    auth = _make_auth(refresh_token="rt-REVOKED")
    auth._session.post = MagicMock(
        return_value=_acm(
            _token_resp(
                403,
                {
                    "error": "invalid_grant",
                    "error_description": "Unknown or invalid refresh token.",
                },
            )
        )
    )

    with pytest.raises(InvalidGrantError):
        await auth._refresh()


@pytest.mark.asyncio
async def test_refresh_bare_403_raises_invalid_grant():
    """A 401/403 with no OAuth error body is still an auth failure -> reauth."""
    auth = _make_auth(refresh_token="rt-REVOKED")
    auth._session.post = MagicMock(
        return_value=_acm(_token_resp(403, {"raw": "Forbidden"}))
    )

    with pytest.raises(InvalidGrantError):
        await auth._refresh()


@pytest.mark.asyncio
async def test_refresh_transient_5xx_raises_runtime_error():
    """Transient 5xx stays a RuntimeError (-> UpdateFailed -> retry), not reauth."""
    auth = _make_auth(refresh_token="rt-OLD")
    auth._session.post = MagicMock(
        return_value=_acm(_token_resp(500, {"error": "server_error"}))
    )

    with pytest.raises(RuntimeError):
        await auth._refresh()


def _ulp_error_resp(status: int, code: str | None):
    """Build a fake Auth0 ULP HTML response advertising a data-error-code."""
    resp = MagicMock()
    resp.status = status
    if code is not None:
        html = (
            '<form><span class="ulp-input-error-message" '
            f'data-error-code="{code}">err</span></form>'
        )
    else:
        html = "<html><body>some other failure</body></html>"
    resp.text = AsyncMock(return_value=html)
    resp.headers = {"Location": "/dummy"}
    return resp


@pytest.mark.parametrize(
    "code",
    [
        "invalid-password",
        "invalid_credentials",
        "invalid-email-format",
        "user-not-found",
        "account-locked",
        "user-blocked",
        "too-many-attempts",
    ],
)
@pytest.mark.asyncio
async def test_post_login_form_credential_codes_raise_invalid_credentials(code):
    """Auth0 codes containing credential keywords must surface InvalidCredentialsError."""
    session = MagicMock()
    session.post = MagicMock(return_value=_acm(_ulp_error_resp(400, code)))

    with pytest.raises(InvalidCredentialsError):
        await _post_login_form(
            session,
            PASSWORD_URL,
            "state-xyz",
            {"password": "x"},
        )


@pytest.mark.asyncio
async def test_post_login_form_unknown_code_raises_runtime_error():
    """An Auth0 error code without credential keywords becomes RuntimeError."""
    session = MagicMock()
    session.post = MagicMock(return_value=_acm(_ulp_error_resp(400, "transient-503")))

    with pytest.raises(RuntimeError) as exc_info:
        await _post_login_form(
            session,
            PASSWORD_URL,
            "state-xyz",
            {"password": "x"},
        )
    assert not isinstance(exc_info.value, InvalidCredentialsError)


@pytest.mark.asyncio
async def test_post_login_form_no_code_raises_runtime_error():
    """A non-redirect with no parseable error code on non-password step becomes a plain RuntimeError."""
    session = MagicMock()
    session.post = MagicMock(return_value=_acm(_ulp_error_resp(500, None)))

    with pytest.raises(RuntimeError) as exc_info:
        await _post_login_form(
            session,
            PASSWORD_URL,
            "state-xyz",
            {"password": "x"},
        )
    assert not isinstance(exc_info.value, InvalidCredentialsError)


@pytest.mark.asyncio
async def test_post_login_form_password_400_no_code_raises_invalid_credentials():
    """Regression (issue #295): HTTP 400 on /u/login/password with no data-error-code
    (e.g. React ULP page returned for an account requiring a password reset) must
    raise InvalidCredentialsError instead of an uncaught RuntimeError."""
    session = MagicMock()
    resp = MagicMock()
    resp.status = 400
    resp.text = AsyncMock(
        return_value='\n\n\n<!DOCTYPE html><html lang=\'en\'><head><meta name="ulp-version" content="1.125.0"></head><body></body></html>'
    )
    resp.headers = {}
    session.post = MagicMock(return_value=_acm(resp))

    with pytest.raises(InvalidCredentialsError):
        await _post_login_form(
            session,
            PASSWORD_URL,
            "state-xyz",
            {"password": "x"},
        )


@pytest.mark.asyncio
async def test_post_login_form_prompt_alert_without_code_raises_invalid_credentials():
    """An HTTP 400 with a #prompt-alert banner but no data-error-code surfaces the alert text."""
    session = MagicMock()
    resp = MagicMock()
    resp.status = 400
    resp.text = AsyncMock(
        return_value='<html><body><div id="prompt-alert" role="alert"><p>Password reset required</p></div></body></html>'
    )
    resp.headers = {}
    session.post = MagicMock(return_value=_acm(resp))

    with pytest.raises(InvalidCredentialsError) as exc_info:
        await _post_login_form(
            session,
            IDENTIFIER_URL,
            "state-xyz",
            {"username": "user@example.com"},
        )
    assert "Password reset required" in str(exc_info.value)


@pytest.mark.asyncio
async def test_identifier_and_password_steps_strip_email_whitespace():
    """Leading/trailing whitespace in email must be stripped before posting to Auth0."""
    session = MagicMock()

    id_resp = MagicMock()
    id_resp.status = 302
    id_resp.headers = {"Location": "/u/login/password?state=pw-state"}

    pw_resp = MagicMock()
    pw_resp.status = 302
    pw_resp.headers = {"Location": "/authorize/resume?state=resume-state"}

    session.post = MagicMock(side_effect=[_acm(id_resp), _acm(pw_resp)])

    state1 = await _identifier_step(session, "init-state", "  user@example.com \n")
    assert state1 == "pw-state"
    id_body = session.post.call_args_list[0].kwargs["data"]
    assert "username=user%40example.com" in id_body
    assert "+" not in id_body and "%20" not in id_body

    state2 = await _password_step(
        session, "pw-state", "  user@example.com \n", " pass "
    )
    assert state2 == "resume-state"
    pw_body = session.post.call_args_list[1].kwargs["data"]
    assert "username=user%40example.com" in pw_body
    # Password whitespace is preserved verbatim
    assert "password=+pass+" in pw_body


# ---------------------------------------------------------------------------
# Silent re-login when the ~90-day refresh token expires
# ---------------------------------------------------------------------------


def _fresh_login_auth() -> GeneracAuth:
    fresh = _make_auth(refresh_token="rt-FRESH")
    fresh._access_token = "AT-FRESH"
    fresh._access_token_exp = 9e12
    return fresh


@pytest.mark.asyncio
async def test_expired_rt_relogs_in_with_stored_password(monkeypatch):
    """invalid_grant + stored password -> full login, adopt + persist new creds."""
    auth = _make_auth(refresh_token="rt-EXPIRED")
    auth._refresh = AsyncMock(side_effect=InvalidGrantError("expired"))
    fresh = _fresh_login_auth()
    login = AsyncMock(return_value=fresh)
    monkeypatch.setattr(GeneracAuth, "login", login)
    persist = AsyncMock()
    auth.enable_auto_relogin("hunter2", persist)

    assert await auth.ensure_access_token() == "AT-FRESH"

    login.assert_awaited_once_with(auth._session, "user@example.com", "hunter2")
    assert auth.refresh_token == "rt-FRESH"
    assert auth.pem_str == fresh.pem_str
    persist.assert_awaited_once_with(auth)


@pytest.mark.asyncio
async def test_expired_rt_without_password_still_raises(monkeypatch):
    """No stored password -> InvalidGrantError propagates (manual reauth)."""
    auth = _make_auth()
    auth._refresh = AsyncMock(side_effect=InvalidGrantError("expired"))
    login = AsyncMock()
    monkeypatch.setattr(GeneracAuth, "login", login)

    with pytest.raises(InvalidGrantError):
        await auth.ensure_access_token()
    login.assert_not_awaited()


@pytest.mark.asyncio
async def test_relogin_needing_mfa_falls_back_to_reauth(monkeypatch):
    """MFA can't be answered unattended: close the paused flow, raise for reauth."""
    auth = _make_auth()
    auth._refresh = AsyncMock(side_effect=InvalidGrantError("expired"))
    paused = MagicMock()
    paused.aclose = AsyncMock()
    monkeypatch.setattr(
        GeneracAuth,
        "login",
        AsyncMock(side_effect=MfaRequiredError(paused, "sms", "url", "state")),
    )
    persist = AsyncMock()
    auth.enable_auto_relogin("hunter2", persist)

    with pytest.raises(InvalidGrantError):
        await auth.ensure_access_token()
    paused.aclose.assert_awaited_once()
    persist.assert_not_awaited()


@pytest.mark.asyncio
async def test_relogin_with_changed_password_falls_back_to_reauth(monkeypatch):
    auth = _make_auth()
    auth._refresh = AsyncMock(side_effect=InvalidGrantError("expired"))
    monkeypatch.setattr(
        GeneracAuth, "login", AsyncMock(side_effect=InvalidCredentialsError("bad"))
    )
    auth.enable_auto_relogin("old-password", AsyncMock())

    with pytest.raises(InvalidGrantError):
        await auth.ensure_access_token()


# ---------------------------------------------------------------------------
# Forced refresh after a resource-server 401, timeouts, secret hygiene
# ---------------------------------------------------------------------------


def _ok_token(access_token: str, expires_in: int = 3600):
    """A 200 token response that yields to the loop, so callers interleave."""
    resp = _token_resp(200, {"access_token": access_token, "expires_in": expires_in})
    body = resp.text.return_value

    async def _text():
        await asyncio.sleep(0)
        return body

    resp.text = _text
    return _acm(resp)


@pytest.mark.asyncio
async def test_ensure_access_token_reuses_valid_token():
    """A non-expired access token is returned without a refresh."""
    auth = _make_auth()
    auth._access_token = "at-VALID"
    auth._access_token_exp = time.time() + 3600
    auth._session.post = MagicMock()

    assert await auth.ensure_access_token() == "at-VALID"
    auth._session.post.assert_not_called()


@pytest.mark.asyncio
async def test_ensure_access_token_refreshes_expired_token():
    """An expired access token is refreshed with the bounded timeout."""
    auth = _make_auth()
    auth._access_token = "at-EXPIRED"
    auth._access_token_exp = time.time() - 1
    auth._session.post = MagicMock(return_value=_ok_token("at-NEW"))

    assert await auth.ensure_access_token() == "at-NEW"
    auth._session.post.assert_called_once()
    assert auth._session.post.call_args.kwargs["timeout"] is REQUEST_TIMEOUT


@pytest.mark.asyncio
async def test_concurrent_callers_share_one_expiry_refresh():
    """Concurrent callers that see an expired token trigger one refresh."""
    auth = _make_auth()
    auth._session.post = MagicMock(return_value=_ok_token("at-NEW"))

    tokens = await asyncio.gather(*(auth.ensure_access_token() for _ in range(5)))

    assert tokens == ["at-NEW"] * 5
    auth._session.post.assert_called_once()


@pytest.mark.asyncio
async def test_force_refresh_refreshes_rejected_token():
    """force_refresh() mints a new token even if the old one looks unexpired."""
    auth = _make_auth()
    auth._access_token = "at-REJECTED"
    auth._access_token_exp = time.time() + 3600
    auth._session.post = MagicMock(return_value=_ok_token("at-NEW"))

    assert await auth.force_refresh("at-REJECTED") == "at-NEW"
    auth._session.post.assert_called_once()


@pytest.mark.asyncio
async def test_concurrent_force_refresh_shares_one_refresh():
    """Callers rejected with the same token share one refresh (no RT stampede)."""
    auth = _make_auth()
    auth._access_token = "at-REJECTED"
    auth._access_token_exp = time.time() + 3600
    auth._session.post = MagicMock(return_value=_ok_token("at-NEW"))

    tokens = await asyncio.gather(
        *(auth.force_refresh("at-REJECTED") for _ in range(5))
    )

    assert tokens == ["at-NEW"] * 5
    auth._session.post.assert_called_once()


@pytest.mark.asyncio
async def test_force_refresh_rotation_persists_once():
    """A rotated refresh token from a forced refresh is persisted exactly once."""
    auth = _make_auth(refresh_token="rt-OLD")
    auth._access_token = "at-REJECTED"
    auth._session.post = MagicMock(
        return_value=_acm(
            _token_resp(
                200,
                {
                    "access_token": "at-NEW",
                    "expires_in": 3600,
                    "refresh_token": "rt-NEW",
                },
            )
        )
    )
    persist_cb = AsyncMock()
    auth.set_refresh_token_persist_callback(persist_cb)

    await asyncio.gather(*(auth.force_refresh("at-REJECTED") for _ in range(3)))

    persist_cb.assert_awaited_once_with("rt-NEW")
    assert auth.refresh_token == "rt-NEW"


@pytest.mark.asyncio
async def test_force_refresh_invalid_grant_raises():
    """A revoked refresh token during a forced refresh raises InvalidGrantError."""
    auth = _make_auth(refresh_token="rt-REVOKED")
    auth._access_token = "at-REJECTED"
    auth._session.post = MagicMock(
        return_value=_acm(_token_resp(403, {"error": "invalid_grant"}))
    )

    with pytest.raises(InvalidGrantError):
        await auth.force_refresh("at-REJECTED")


@pytest.mark.asyncio
async def test_force_refresh_expired_rt_relogs_in_with_stored_password(monkeypatch):
    """A forced refresh that hits an expired RT re-logs in like the expiry path."""
    auth = _make_auth(refresh_token="rt-EXPIRED")
    auth._access_token = "at-REJECTED"
    auth._refresh = AsyncMock(side_effect=InvalidGrantError("expired"))
    fresh = _fresh_login_auth()
    login = AsyncMock(return_value=fresh)
    monkeypatch.setattr(GeneracAuth, "login", login)
    persist = AsyncMock()
    auth.enable_auto_relogin("hunter2", persist)

    assert await auth.force_refresh("at-REJECTED") == "AT-FRESH"

    login.assert_awaited_once_with(auth._session, "user@example.com", "hunter2")
    assert auth.refresh_token == "rt-FRESH"
    persist.assert_awaited_once_with(auth)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (403, {"error": "invalid_grant"}, InvalidGrantError),
        (500, {"error": "server_error"}, RuntimeError),
    ],
)
async def test_failed_refresh_does_not_expose_secrets(caplog, status, body, expected):
    """Neither the exception nor the logs carry the refresh token or DPoP key."""
    caplog.set_level(logging.DEBUG)
    auth = _make_auth(refresh_token="rt-SECRET-VALUE")
    auth._session.post = MagicMock(return_value=_acm(_token_resp(status, body)))

    with pytest.raises(expected) as exc_info:
        await auth.ensure_access_token()

    pem_body = auth.pem_str.splitlines()[1]
    for text in (str(exc_info.value), caplog.text):
        assert "rt-SECRET-VALUE" not in text
        assert pem_body not in text


async def test_login_session_has_bounded_timeout():
    """The isolated login session bounds every universal-login request."""
    flow = GeneracLoginFlow(MagicMock(), "user@example.com", "pw")
    try:
        assert flow._login_session.timeout is REQUEST_TIMEOUT
    finally:
        await flow.aclose()


async def test_login_flow_reuses_open_connector_without_closing_it():
    """GeneracLoginFlow borrows an open connector without owning or closing it."""
    api_session = aiohttp.ClientSession()
    try:
        flow = GeneracLoginFlow(api_session, "user@example.com", "pw")
        try:
            assert flow._login_session is not None
            assert flow._login_session.connector is api_session.connector
            assert flow._login_session.connector_owner is False
        finally:
            await flow.aclose()
        assert flow._login_session is None
        assert not api_session.closed
        assert api_session.connector is not None
        assert not api_session.connector.closed
    finally:
        await api_session.close()


async def test_login_flow_falls_back_when_connector_closed():
    """GeneracLoginFlow creates its own connector if the caller's session is closed."""
    api_session = aiohttp.ClientSession()
    await api_session.close()
    flow = GeneracLoginFlow(api_session, "user@example.com", "pw")
    try:
        assert flow._login_session is not None
        assert flow._login_session.connector is not api_session.connector
        assert flow._login_session.connector_owner is True
        assert flow._login_session.connector is not None
        assert not flow._login_session.connector.closed
    finally:
        await flow.aclose()


# ---------------------------------------------------------------------------
# DPoPKey PEM loading + proof claims (nonce, ath)
# ---------------------------------------------------------------------------


def _decode_jwt_payload(jwt: str) -> dict:
    payload_b64 = jwt.split(".")[1]
    padding = "=" * (-len(payload_b64) % 4)
    return json.loads(base64.urlsafe_b64decode(payload_b64 + padding))


def test_dpop_key_pem_roundtrip_and_non_ec_rejection():
    """DPoPKey round-trips via PEM and rejects non-EC private keys."""
    key = DPoPKey.generate()
    loaded = DPoPKey.from_pem_str(key.to_pem_str())
    assert loaded.thumbprint == key.thumbprint
    assert loaded.jwk == key.jwk

    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_pem = rsa_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    with pytest.raises(ValueError, match="expected EC private key"):
        DPoPKey.from_pem(rsa_pem)


def test_dpop_key_sign_proof_includes_nonce_and_ath():
    """sign_proof embeds nonce and SHA-256 access-token hash (ath) when supplied."""
    key = DPoPKey.generate()
    jwt = key.sign_proof(
        "post",
        TOKEN_URL,
        nonce="server-nonce-1",
        access_token="access-token-xyz",
    )
    payload = _decode_jwt_payload(jwt)
    expected_ath = (
        base64.urlsafe_b64encode(hashlib.sha256(b"access-token-xyz").digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert payload["htm"] == "POST"
    assert payload["htu"] == TOKEN_URL
    assert payload["nonce"] == "server-nonce-1"
    assert payload["ath"] == expected_ath


def test_generac_auth_from_storage_and_email_property():
    """from_storage reconstructs GeneracAuth and exposes email."""
    key = DPoPKey.generate()
    session = MagicMock()
    auth = GeneracAuth.from_storage(
        session, "stored-rt", key.to_pem_str(), email="owner@example.com"
    )
    assert auth.refresh_token == "stored-rt"
    assert auth.pem_str == key.to_pem_str()
    assert auth.email == "owner@example.com"


# ---------------------------------------------------------------------------
# Helpers for universal-login step + GeneracLoginFlow tests
# ---------------------------------------------------------------------------


def _redirect_resp(
    location: str, status: int = 302, set_cookies: list[str] | None = None
):
    resp = MagicMock()
    resp.status = status
    headers = MagicMock()
    headers.__getitem__.side_effect = {"Location": location}.__getitem__
    headers.getall.return_value = set_cookies or []
    resp.headers = headers
    return resp


def _html_resp(status: int, body: str):
    resp = MagicMock()
    resp.status = status
    resp.text = AsyncMock(return_value=body)
    resp.headers = {}
    return resp


def _raw_token_resp(status: int, text: str, dpop_nonce: str | None = None):
    resp = MagicMock()
    resp.status = status
    resp.text = AsyncMock(return_value=text)
    resp.headers = MagicMock()
    resp.headers.get = MagicMock(return_value=dpop_nonce)
    return resp


async def _make_mock_flow(
    email: str = "user@example.com", password: str = "pw"
) -> tuple[GeneracLoginFlow, MagicMock]:
    """Create a GeneracLoginFlow with its real session closed and replaced by a mock."""
    flow = GeneracLoginFlow(MagicMock(), email, password)
    await flow.aclose()
    login_session = MagicMock()
    login_session.closed = False
    login_session.close = AsyncMock()
    login_session.cookie_jar = []
    flow._login_session = login_session
    return flow, login_session


# ---------------------------------------------------------------------------
# _authorize, _identifier_step, _password_step, _post_mfa_challenge
# ---------------------------------------------------------------------------


async def test_authorize_success_and_error_paths():
    """_authorize extracts login state on 302 and raises RuntimeError on bad responses."""
    key = DPoPKey.generate()
    session = MagicMock()
    cookie = MagicMock()
    cookie.key = "auth0"
    session.cookie_jar = [cookie]
    session.get = MagicMock(
        return_value=_acm(
            _redirect_resp(
                "/u/login/identifier?state=login-s1",
                set_cookies=["auth0=abc; Path=/"],
            )
        )
    )
    assert await _authorize(session, key, "init-s", "pkce-chal") == "login-s1"

    session.get = MagicMock(return_value=_acm(_html_resp(500, "boom")))
    with pytest.raises(RuntimeError, match="step=authorize: expected 302/303"):
        await _authorize(session, key, "init-s", "pkce-chal")

    session.get = MagicMock(return_value=_acm(_redirect_resp("/u/login/identifier")))
    with pytest.raises(RuntimeError, match="step=authorize: no state in redirect"):
        await _authorize(session, key, "init-s", "pkce-chal")


async def test_identifier_and_password_step_bounce_backs_raise_invalid_credentials():
    """Bounce-back redirects at identifier or password step raise InvalidCredentialsError."""
    session = MagicMock()
    session.post = MagicMock(
        return_value=_acm(_redirect_resp("/u/login/identifier?state=retry"))
    )
    with pytest.raises(InvalidCredentialsError, match="email not recognized"):
        await _identifier_step(session, "init-s", "unknown@example.com")

    session.post = MagicMock(
        return_value=_acm(_redirect_resp("/u/login/password?state=retry"))
    )
    with pytest.raises(InvalidCredentialsError, match="step=password: rejected"):
        await _password_step(session, "pw-s", "user@example.com", "wrong")


async def test_post_mfa_challenge_success_and_rejection():
    """_post_mfa_challenge returns Location on 302 and raises InvalidMfaCodeError on 200."""
    url = "https://auth.ecobee.com/u/mfa-sms-challenge"
    session = MagicMock()

    session.post = MagicMock(
        return_value=_acm(_redirect_resp("/authorize/resume?state=ok-s"))
    )
    loc = await _post_mfa_challenge(session, url, "mfa-s", "123456")
    assert loc == "/authorize/resume?state=ok-s"

    session.post = MagicMock(
        return_value=_acm(
            _html_resp(200, '<span data-error-code="invalid-code">bad</span>')
        )
    )
    with pytest.raises(InvalidMfaCodeError, match="invalid-code"):
        await _post_mfa_challenge(session, url, "mfa-s", "000000")

    session.post = MagicMock(
        return_value=_acm(_html_resp(200, "<html>try again</html>"))
    )
    with pytest.raises(InvalidMfaCodeError, match="status=200"):
        await _post_mfa_challenge(session, url, "mfa-s", "000000")


# ---------------------------------------------------------------------------
# _handle_custom_prompt
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("loc", "get_resp", "post_loc", "expected_state"),
    [
        (
            "/u/custom-prompt/p1?state=st-1",
            _html_resp(
                200,
                '<script id="__NEXT_DATA__">{"props":{"pageProps":{"prompt":{"name":"tos"}}}}</script>',
            ),
            "/authorize/resume?state=res-1",
            "res-1",
        ),
        (
            "https://auth.ecobee.com/u/custom-prompt/p1?state=st-2",
            _html_resp(200, '<script id="__NEXT_DATA__">{invalid-json</script>'),
            "/authorize/resume?state=res-2",
            "res-2",
        ),
        (
            "/u/custom-prompt/p2?state=st-3",
            _html_resp(
                200,
                '<script>window.universal_login_context = {"prompt": "forms"};</script>',
            ),
            "/u/custom-prompt/p3?state=chained-3",
            "chained-3",
        ),
        (
            "/u/custom-prompt/p2?state=st-4",
            _html_resp(
                200,
                "<script>window.universal_login_context = {not-json};</script>",
            ),
            "/authorize/resume?state=res-4",
            "res-4",
        ),
        (
            "/u/custom-prompt/p2?state=st-5",
            _html_resp(200, "<html><body>plain prompt</body></html>"),
            "/authorize/resume?state=res-5",
            "res-5",
        ),
        (
            "/u/custom-prompt/p2?state=st-6",
            _html_resp(404, "not found"),
            "/authorize/resume?state=res-6",
            "res-6",
        ),
    ],
)
async def test_handle_custom_prompt_success_variants(
    loc, get_resp, post_loc, expected_state
):
    """_handle_custom_prompt logs embedded prompt metadata and follows resume/chained redirects."""
    session = MagicMock()
    session.get = MagicMock(return_value=_acm(get_resp))
    session.post = MagicMock(return_value=_acm(_redirect_resp(post_loc)))

    assert await _handle_custom_prompt(session, loc) == expected_state


async def test_handle_custom_prompt_error_paths():
    """_handle_custom_prompt rejects missing state, interactive 200s, and bad targets."""
    session = MagicMock()

    with pytest.raises(RuntimeError, match="step=custom-prompt: no state in url"):
        await _handle_custom_prompt(session, "/u/custom-prompt/p1")

    session.get = MagicMock(return_value=_acm(_html_resp(200, "<html></html>")))

    session.post = MagicMock(return_value=_acm(_html_resp(200, "verify email")))
    with pytest.raises(RuntimeError, match="requires interactive action"):
        await _handle_custom_prompt(session, "/u/custom-prompt/p1?state=st-1")

    session.post = MagicMock(return_value=_acm(_redirect_resp("/authorize/resume")))
    with pytest.raises(RuntimeError, match="step=custom-prompt: no state in loc"):
        await _handle_custom_prompt(session, "/u/custom-prompt/p1?state=st-1")

    session.post = MagicMock(return_value=_acm(_redirect_resp("/u/custom-prompt/p2")))
    with pytest.raises(RuntimeError, match="chained prompt has no state"):
        await _handle_custom_prompt(session, "/u/custom-prompt/p1?state=st-1")

    session.post = MagicMock(return_value=_acm(_redirect_resp("/unexpected/dest")))
    with pytest.raises(RuntimeError, match="unexpected redirect target"):
        await _handle_custom_prompt(session, "/u/custom-prompt/p1?state=st-1")


# ---------------------------------------------------------------------------
# _exchange_code
# ---------------------------------------------------------------------------


async def test_exchange_code_direct_dpop_nonce_and_error_paths():
    """_exchange_code handles direct 200, DPoP nonce retry, non-JSON error, and hard failure."""
    key = DPoPKey.generate()
    session = MagicMock()

    session.post = MagicMock(
        return_value=_acm(
            _token_resp(200, {"access_token": "at-1", "refresh_token": "rt-1"})
        )
    )
    assert await _exchange_code(session, key, "code-1", "ver-1") == {
        "access_token": "at-1",
        "refresh_token": "rt-1",
    }

    session.post = MagicMock(
        side_effect=[
            _acm(_token_resp(400, {"error": "use_dpop_nonce"}, dpop_nonce="n-1")),
            _acm(_token_resp(200, {"access_token": "at-2", "refresh_token": "rt-2"})),
        ]
    )
    payload = await _exchange_code(session, key, "code-2", "ver-2")
    assert payload["access_token"] == "at-2"
    retry_dpop = session.post.call_args_list[1].kwargs["headers"]["DPoP"]
    assert _decode_jwt_payload(retry_dpop)["nonce"] == "n-1"

    session.post = MagicMock(
        return_value=_acm(_raw_token_resp(502, "<html>Bad Gateway</html>"))
    )
    with pytest.raises(RuntimeError, match="code exchange failed: 502"):
        await _exchange_code(session, key, "code-3", "ver-3")


# ---------------------------------------------------------------------------
# GeneracLoginFlow — full start(), _drive_resume(), MFA, _finish(), aclose()
# ---------------------------------------------------------------------------


async def test_login_flow_full_start_with_custom_prompt_and_finish():
    """GeneracLoginFlow.start() completes login through a custom prompt and closes session."""
    flow, login_session = await _make_mock_flow(email="  owner@example.com  ")
    assert flow.mfa_type is None

    login_session.get = MagicMock(
        side_effect=[
            _acm(_redirect_resp("/u/login/identifier?state=id-s")),
            _acm(_redirect_resp("/u/custom-prompt/tos?state=cp-s")),
            _acm(_html_resp(200, "<html>consent</html>")),
            _acm(
                _redirect_resp(
                    "com.generac.mobilelink.auth0://auth.ecobee.com/cb?code=auth-code"
                )
            ),
        ]
    )
    login_session.post = MagicMock(
        side_effect=[
            _acm(_redirect_resp("/u/login/password?state=pw-s")),
            _acm(_redirect_resp("/authorize/resume?state=res-s1")),
            _acm(_redirect_resp("/authorize/resume?state=res-s2")),
            _acm(
                _token_resp(
                    200,
                    {
                        "access_token": "AT-LOGIN",
                        "refresh_token": "RT-LOGIN",
                        "expires_in": 7200,
                        "scope": "openid",
                        "token_type": "Bearer",
                    },
                )
            ),
        ]
    )

    auth = await flow.start()
    assert auth.email == "owner@example.com"
    assert auth.refresh_token == "RT-LOGIN"
    assert auth._access_token == "AT-LOGIN"
    assert flow._login_session is None
    login_session.close.assert_awaited_once()


async def test_login_flow_drive_resume_error_branches():
    """_drive_resume covers non-302, missing code/state, unsupported MFA, bad scheme, loop bound."""
    flow, login_session = await _make_mock_flow()
    try:
        login_session.get = MagicMock(return_value=_acm(_html_resp(500, "err")))
        with pytest.raises(RuntimeError, match="step=resume: expected 302/303"):
            await flow._drive_resume("s1")

        login_session.get = MagicMock(
            return_value=_acm(
                _redirect_resp("com.generac.mobilelink.auth0://auth.ecobee.com/cb")
            )
        )
        with pytest.raises(RuntimeError, match="step=resume: no code in redirect"):
            await flow._drive_resume("s1")

        login_session.get = MagicMock(
            return_value=_acm(_redirect_resp("/u/mfa-sms-challenge"))
        )
        with pytest.raises(RuntimeError, match="mfa challenge without state"):
            await flow._drive_resume("s1")

        login_session.get = MagicMock(
            return_value=_acm(_redirect_resp("/u/mfa-push-challenge?state=push-s"))
        )
        with pytest.raises(MfaUnsupportedError, match="unsupported MFA factor"):
            await flow._drive_resume("s1")

        login_session.get = MagicMock(
            return_value=_acm(_redirect_resp("https://other.example/unknown"))
        )
        with pytest.raises(RuntimeError, match="step=resume: unexpected scheme"):
            await flow._drive_resume("s1")

        # 3 consecutive custom prompts exhaust the loop bound.
        login_session.get = MagicMock(
            side_effect=[
                _acm(_redirect_resp("/u/custom-prompt/p1?state=cp1")),
                _acm(_html_resp(200, "<html>p1</html>")),
                _acm(_redirect_resp("/u/custom-prompt/p2?state=cp2")),
                _acm(_html_resp(200, "<html>p2</html>")),
                _acm(_redirect_resp("/u/custom-prompt/p3?state=cp3")),
                _acm(_html_resp(200, "<html>p3</html>")),
            ]
        )
        login_session.post = MagicMock(
            side_effect=[
                _acm(_redirect_resp("/authorize/resume?state=r2")),
                _acm(_redirect_resp("/authorize/resume?state=r3")),
                _acm(_redirect_resp("/authorize/resume?state=r4")),
            ]
        )
        with pytest.raises(RuntimeError, match="3 consecutive custom prompts"):
            await flow._drive_resume("r1")
    finally:
        await flow.aclose()


@pytest.mark.parametrize(
    ("path", "expected_type"),
    [
        ("/u/mfa-sms-challenge?state=mfa-s", "sms"),
        ("/u/mfa-otp-challenge?state=mfa-s", "otp"),
        ("/u/mfa-email-challenge?state=mfa-s", "email"),
    ],
)
async def test_login_flow_mfa_pause_and_submit_direct_callback(path, expected_type):
    """MFA pause records factor type and submit_mfa_code finishes on direct app callback."""
    flow, login_session = await _make_mock_flow()
    login_session.get = MagicMock(return_value=_acm(_redirect_resp(path)))

    with pytest.raises(MfaRequiredError) as exc_info:
        await flow._drive_resume("res-s")
    assert exc_info.value.flow is flow
    assert flow.mfa_type == expected_type
    assert flow._login_session is login_session

    login_session.post = MagicMock(
        side_effect=[
            _acm(
                _redirect_resp(
                    "com.generac.mobilelink.auth0://auth.ecobee.com/cb?code=mfa-ok"
                )
            ),
            _acm(
                _token_resp(
                    200,
                    {
                        "access_token": "AT-MFA",
                        "refresh_token": "RT-MFA",
                        "expires_in": 3600,
                    },
                )
            ),
        ]
    )
    auth = await flow.submit_mfa_code("654321")
    assert auth.refresh_token == "RT-MFA"
    assert flow._login_session is None
    login_session.close.assert_awaited_once()


async def test_login_flow_submit_mfa_code_resume_and_error_branches():
    """submit_mfa_code handles missing challenge, retries, resume, and error redirects."""
    flow, login_session = await _make_mock_flow()
    try:
        with pytest.raises(RuntimeError, match="without a pending challenge"):
            await flow.submit_mfa_code("123456")

        # Pause on OTP challenge.
        login_session.get = MagicMock(
            return_value=_acm(_redirect_resp("/u/mfa-otp-challenge?state=otp-s"))
        )
        with pytest.raises(MfaRequiredError):
            await flow._drive_resume("res-s")

        # Bounced back to challenge screen -> InvalidMfaCodeError.
        login_session.post = MagicMock(
            return_value=_acm(_redirect_resp("/u/mfa-otp-challenge?state=otp-s2"))
        )
        with pytest.raises(InvalidMfaCodeError, match="challenge re-presented"):
            await flow.submit_mfa_code("000000")

        # App callback missing code -> RuntimeError.
        login_session.post = MagicMock(
            return_value=_acm(
                _redirect_resp("com.generac.mobilelink.auth0://auth.ecobee.com/cb")
            )
        )
        with pytest.raises(RuntimeError, match="step=mfa-submit: no code"):
            await flow.submit_mfa_code("123456")

        # Follow-on unsupported MFA factor -> MfaUnsupportedError.
        login_session.post = MagicMock(
            return_value=_acm(_redirect_resp("/u/mfa-webauthn-challenge?state=wa-s"))
        )
        with pytest.raises(MfaUnsupportedError, match="unsupported follow-on factor"):
            await flow.submit_mfa_code("123456")

        # /authorize/resume missing state -> RuntimeError.
        login_session.post = MagicMock(
            return_value=_acm(_redirect_resp("/authorize/resume"))
        )
        with pytest.raises(RuntimeError, match="step=mfa-submit: no state"):
            await flow.submit_mfa_code("123456")

        # Unexpected redirect target -> RuntimeError.
        login_session.post = MagicMock(
            return_value=_acm(_redirect_resp("/u/something-unexpected"))
        )
        with pytest.raises(RuntimeError, match="step=mfa-submit: unexpected redirect"):
            await flow.submit_mfa_code("123456")

        # /authorize/resume with state -> re-enters _drive_resume and finishes.
        login_session.post = MagicMock(
            side_effect=[
                _acm(_redirect_resp("/authorize/resume?state=post-mfa-s")),
                _acm(
                    _token_resp(
                        200,
                        {
                            "access_token": "AT-RESUME",
                            "refresh_token": "RT-RESUME",
                            "expires_in": 3600,
                        },
                    )
                ),
            ]
        )
        login_session.get = MagicMock(
            return_value=_acm(
                _redirect_resp(
                    "com.generac.mobilelink.auth0://auth.ecobee.com/cb?code=post-mfa"
                )
            )
        )
        auth = await flow.submit_mfa_code("123456")
        assert auth.refresh_token == "RT-RESUME"
    finally:
        await flow.aclose()


async def test_login_flow_finish_missing_refresh_token_and_aclose_swallows_error():
    """_finish rejects missing refresh_token and aclose swallows session.close errors."""
    flow, login_session = await _make_mock_flow()
    login_session.post = MagicMock(
        return_value=_acm(_token_resp(200, {"access_token": "AT-ONLY"}))
    )
    with pytest.raises(RuntimeError, match="no refresh_token returned"):
        await flow._finish("code-1")

    login_session.close = AsyncMock(side_effect=RuntimeError("close failed"))
    await flow.aclose()
    assert flow._login_session is None
    login_session.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# GeneracAuth.login(), _relogin() persist error, _refresh() edge branches
# ---------------------------------------------------------------------------


async def test_generac_auth_login_success_mfa_and_failure_cleanup(monkeypatch):
    """GeneracAuth.login returns auth, keeps session open on MFA, and closes on errors."""
    expected_auth = _make_auth(refresh_token="rt-OK")

    monkeypatch.setattr(
        GeneracLoginFlow, "start", AsyncMock(return_value=expected_auth)
    )
    # Close the real login session created during GeneracLoginFlow.__init__.
    created_flows: list[GeneracLoginFlow] = []
    orig_init = GeneracLoginFlow.__init__

    def _track_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        created_flows.append(self)

    monkeypatch.setattr(GeneracLoginFlow, "__init__", _track_init)

    try:
        result = await GeneracAuth.login(MagicMock(), "user@example.com", "pw")
        assert result is expected_auth
    finally:
        for f in created_flows:
            await f.aclose()
        created_flows.clear()

    # MFA pause: flow is NOT closed by GeneracAuth.login().
    async def _raise_mfa(self):
        raise MfaRequiredError(self, "sms", "https://auth.ecobee.com/u/mfa", "mfa-s")

    monkeypatch.setattr(GeneracLoginFlow, "start", _raise_mfa)
    with pytest.raises(MfaRequiredError) as exc_info:
        await GeneracAuth.login(MagicMock(), "user@example.com", "pw")
    assert exc_info.value.flow._login_session is not None
    assert not exc_info.value.flow._login_session.closed
    await exc_info.value.flow.aclose()
    created_flows.clear()

    # Hard failure: flow IS closed by GeneracAuth.login().
    monkeypatch.setattr(
        GeneracLoginFlow,
        "start",
        AsyncMock(side_effect=InvalidCredentialsError("bad pw")),
    )
    with pytest.raises(InvalidCredentialsError):
        await GeneracAuth.login(MagicMock(), "user@example.com", "wrong")
    assert len(created_flows) == 1
    assert created_flows[0]._login_session is None


async def test_relogin_persist_callback_exception_is_swallowed(monkeypatch, caplog):
    """A failing _relogin_cb logs an exception without breaking the fresh token return."""
    auth = _make_auth(refresh_token="rt-EXPIRED")
    auth._refresh = AsyncMock(side_effect=InvalidGrantError("expired"))
    fresh = _fresh_login_auth()
    monkeypatch.setattr(GeneracAuth, "login", AsyncMock(return_value=fresh))
    auth.enable_auto_relogin("hunter2", AsyncMock(side_effect=RuntimeError("db err")))

    assert await auth.ensure_access_token() == "AT-FRESH"
    assert auth.refresh_token == "rt-FRESH"
    assert "persisting the new credentials failed" in caplog.text


async def test_refresh_dpop_nonce_retry_non_json_and_persist_edge_cases(caplog):
    """_refresh handles use_dpop_nonce + nonce2, non-JSON error, failing/missing persist cb."""
    # 1. 400 use_dpop_nonce -> retries with nonce, updates _dpop_nonce to nonce2.
    auth = _make_auth(refresh_token="rt-OLD")
    auth._session.post = MagicMock(
        side_effect=[
            _acm(_token_resp(400, {"error": "use_dpop_nonce"}, dpop_nonce="nonce-1")),
            _acm(
                _token_resp(
                    200,
                    {
                        "access_token": "AT-NONCE",
                        "expires_in": 3600,
                        "refresh_token": "rt-ROTATED-1",
                    },
                    dpop_nonce="nonce-2",
                )
            ),
        ]
    )
    auth.set_refresh_token_persist_callback(
        AsyncMock(side_effect=RuntimeError("persist boom"))
    )
    await auth._refresh()
    assert auth._access_token == "AT-NONCE"
    assert auth.refresh_token == "rt-ROTATED-1"
    assert auth._dpop_nonce == "nonce-2"
    retry_dpop = auth._session.post.call_args_list[1].kwargs["headers"]["DPoP"]
    assert _decode_jwt_payload(retry_dpop)["nonce"] == "nonce-1"
    assert "persist callback failed" in caplog.text

    # 2. Rotated RT with no persist callback registered logs warning and adopts RT.
    caplog.clear()
    auth.set_refresh_token_persist_callback(None)
    auth._session.post = MagicMock(
        return_value=_acm(
            _token_resp(
                200,
                {
                    "access_token": "AT-NO-CB",
                    "expires_in": 3600,
                    "refresh_token": "rt-ROTATED-2",
                },
            )
        )
    )
    await auth._refresh()
    assert auth.refresh_token == "rt-ROTATED-2"
    assert "no persist callback registered" in caplog.text

    # 3. Non-JSON error body falls back to {"raw": text} and raises RuntimeError.
    auth._session.post = MagicMock(
        return_value=_acm(_raw_token_resp(502, "<html>Bad Gateway</html>"))
    )
    with pytest.raises(RuntimeError, match="token refresh failed: 502"):
        await auth._refresh()
