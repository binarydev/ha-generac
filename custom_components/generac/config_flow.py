"""Config flow for the Generac MobileLink integration.

Auth model (v2):
    user submits email + password
    -> we run the full Auth0/DPoP login flow inside the flow
    -> if the account has a one-time code factor (SMS / authenticator /
       email), Auth0 pauses the login at an MFA challenge; we surface a
       factor-specific step (async_step_mfa_sms / async_step_mfa_otp /
       async_step_mfa_email, or async_step_mfa as fallback) to collect
       the code and resume
    -> we persist (email, refresh_token, dpop_pem) in entry.data
    -> entry.unique_id = email

Reauth: when the refresh token gets invalidated server-side, the
coordinator raises ConfigEntryAuthFailed and HA invokes
async_step_reauth here. We collect a fresh password (email is locked to
the entry's unique_id) and overwrite the credentials in place.

The optional MFA round-trip keeps a live GeneracLoginFlow (with its open
login session) on this handler between steps. HA reuses one handler
instance for the lifetime of a flow, so the paused flow survives until
the user submits the code. async_remove closes the session if the flow
is abandoned.
"""
import asyncio
import logging
import time

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback

from .auth import GeneracAuth
from .auth import GeneracLoginFlow
from .auth import InvalidCredentialsError
from .auth import InvalidMfaCodeError
from .auth import MfaRequiredError
from .auth import MfaUnsupportedError
from .const import CONF_ACTIVE_SCAN_INTERVAL
from .const import CONF_DPOP_PEM
from .const import CONF_EXERCISE_INTERVAL_DAYS
from .const import CONF_FUEL_BURN_RATE
from .const import CONF_MFA_CODE
from .const import CONF_OPTIONS
from .const import CONF_PASSWORD
from .const import CONF_REFRESH_TOKEN
from .const import CONF_REMEMBER_PASSWORD
from .const import CONF_SCAN_INTERVAL
from .const import CONF_SERVICE_INTERVAL_HOURS
from .const import CONF_TOKEN_ISSUED_AT
from .const import CONF_USERNAME
from .const import DEFAULT_ACTIVE_SCAN_INTERVAL
from .const import DEFAULT_FUEL_BURN_RATE
from .const import DEFAULT_SCAN_INTERVAL
from .const import DOMAIN
from .utils import async_client_session
from .utils import entry_options
from .utils import safe_float
from .utils import safe_int_option

_LOGGER: logging.Logger = logging.getLogger(__package__)

_MIN_SCAN_INTERVAL_SECONDS = 10
_MAX_FLOAT_OPTION_VALUE = 1000.0
_SCAN_INTERVAL_VALIDATOR = vol.All(
    vol.Coerce(int), vol.Range(min=_MIN_SCAN_INTERVAL_SECONDS)
)

# Map the MFA factor detected by GeneracLoginFlow to a dedicated config flow
# step so each factor has a fully translated prompt without interpolating
# English noun phrases into other languages.
_MFA_STEP_BY_TYPE: dict[str, str] = {
    "sms": "mfa_sms",
    "otp": "mfa_otp",
    "email": "mfa_email",
}
# Credential from the retired cookie flow. Reauth and reconfigure drop it
# instead of merging it into the new entry data.
_RETIRED_AUTH_KEYS = frozenset({"session_cookie"})


def _map_runtime_error(msg: str) -> str:
    """Map a tagged RuntimeError message from auth.py to a translation key.

    auth.py tags every RuntimeError with `step=<name>` — peel it off so the
    user sees WHERE the chain broke instead of a generic redirect failure.
    """
    if "step=authorize" in msg:
        return "auth0_step_authorize"
    if "step=login_form" in msg:
        return "auth0_step_login_form"
    if "step=resume" in msg or "step=mfa-submit" in msg:
        return "auth0_step_resume"
    if "code exchange" in msg.lower() or "use_dpop_nonce" in msg.lower():
        return "code_exchange"
    if "redirect" in msg.lower() or "no state" in msg.lower():
        return "auth0_redirect"
    return "internal"


class GeneracFlowHandler(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow for generac."""

    VERSION = 1

    def __init__(self):
        self._reauth_entry: config_entries.ConfigEntry | None = None
        # State carried across the optional MFA round-trip.
        self._login_flow: GeneracLoginFlow | None = None
        self._mfa_origin: str | None = None
        self._pending_email: str | None = None
        self._pending_scan_interval: int | None = None
        self._pending_active_scan_interval: int | None = None

    @staticmethod
    def _entry_data(auth: GeneracAuth, email: str, password: str | None) -> dict:
        data = {
            CONF_USERNAME: email,
            CONF_REFRESH_TOKEN: auth.refresh_token,
            CONF_DPOP_PEM: auth.pem_str,
            CONF_TOKEN_ISSUED_AT: time.time(),
        }
        if password:
            data[CONF_PASSWORD] = password
        return data

    @staticmethod
    def _merge_entry_data(entry: config_entries.ConfigEntry, entry_data: dict) -> dict:
        """Overlay fresh credentials, dropping retired keys and a stored password on opt-out."""
        data = {
            key: value
            for key, value in entry.data.items()
            if key not in _RETIRED_AUTH_KEYS
        }
        data.update(entry_data)
        if CONF_PASSWORD not in entry_data:
            data.pop(CONF_PASSWORD, None)
        return data

    def _reload_if_setup_failed(self, entry: config_entries.ConfigEntry) -> None:
        """Force a reload when the entry isn't currently loaded.

        The reload after a credential update normally rides on the update
        listener registered in async_setup_entry. But that listener is only
        registered once setup *succeeds*. When the initial setup failed — the
        exact situation reauth/reconfigure exists to recover from (e.g. a
        v1->v2 upgrade whose entry.data has no refresh token / DPoP key, which
        raises ConfigEntryAuthFailed before the listener is wired up) — no
        listener exists, so writing fresh credentials would never take effect
        until a full HA restart. In that case reload explicitly.

        When the entry IS loaded the listener is present and will reload on
        the data change, so we must NOT schedule a second reload here or the
        two would race and surface as "failed to unload".
        """
        if entry.state is not ConfigEntryState.LOADED:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)

    async def _try_login(
        self, email: str, password: str, remember: bool = False
    ) -> tuple[dict | None, str | None]:
        """Run the full login flow. Returns (entry_data, error_key).

        Raises MfaRequiredError when Auth0 demands a one-time code — the
        caller branches into async_step_mfa with the carried flow.
        """
        try:
            session = await async_client_session(self.hass)
            auth = await GeneracAuth.login(session, email, password)
        except MfaRequiredError:
            # Not an error — let the calling step pause for the code.
            raise
        except InvalidCredentialsError as ex:
            _LOGGER.warning("Login rejected by Auth0: %s", ex)
            return None, "auth"
        except aiohttp.ClientConnectorError as ex:
            _LOGGER.error("Cannot reach auth.ecobee.com: %s", ex)
            return None, "auth0_unreachable"
        except asyncio.TimeoutError as ex:
            _LOGGER.error("Timeout reaching auth.ecobee.com: %s", ex)
            return None, "auth0_unreachable"
        except MfaUnsupportedError as ex:
            _LOGGER.error("Unsupported MFA factor: %s", ex)
            return None, "mfa_unsupported"
        except RuntimeError as ex:
            _LOGGER.error("Login flow failed: %s", ex, exc_info=True)
            return None, _map_runtime_error(str(ex))
        except Exception as ex:  # noqa: BLE001
            _LOGGER.error("Unexpected error during login: %s", ex, exc_info=True)
            return None, "internal"

        return self._entry_data(auth, email, password if remember else None), None

    async def async_step_user(self, user_input=None):
        """Handle a flow initialized by the user."""
        errors: dict[str, str] = {}

        if user_input is not None:
            email = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            remember = user_input.get(CONF_REMEMBER_PASSWORD, False)

            try:
                entry_data, error = await self._try_login(email, password, remember)
            except MfaRequiredError as ex:
                self._login_flow = ex.flow
                self._mfa_origin = "user"
                self._pending_email = email
                return await self.async_step_mfa()

            if error is None:
                return await self._finish_user(entry_data)
            errors["base"] = error

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME): str,
                    vol.Required(CONF_PASSWORD): str,
                    vol.Optional(CONF_REMEMBER_PASSWORD, default=False): bool,
                }
            ),
            errors=errors,
        )

    async def _finish_user(self, entry_data: dict):
        """Terminal action for a fresh user-initiated setup."""
        email = entry_data[CONF_USERNAME]
        await self.async_set_unique_id(email)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=email, data=entry_data)

    async def async_step_reconfigure(self, user_input=None):
        """Handle reconfiguration of an existing entry."""
        errors: dict[str, str] = {}
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])

        if user_input is not None:
            email = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            scan_interval = user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            active_scan_interval = user_input.get(
                CONF_ACTIVE_SCAN_INTERVAL, DEFAULT_ACTIVE_SCAN_INTERVAL
            )
            remember = user_input.get(CONF_REMEMBER_PASSWORD, False)

            try:
                entry_data, error = await self._try_login(email, password, remember)
            except MfaRequiredError as ex:
                self._login_flow = ex.flow
                self._mfa_origin = "reconfigure"
                self._pending_email = email
                self._pending_scan_interval = int(scan_interval)
                self._pending_active_scan_interval = int(active_scan_interval)
                return await self.async_step_mfa()

            if error is None:
                self._pending_scan_interval = int(scan_interval)
                self._pending_active_scan_interval = int(active_scan_interval)
                return await self._finish_reconfigure(entry_data)
            errors["base"] = error

        default_email = entry.data.get(CONF_USERNAME, "") if entry else ""
        default_scan_interval = (
            safe_int_option(
                entry_options(entry),
                CONF_SCAN_INTERVAL,
                DEFAULT_SCAN_INTERVAL,
                min_value=_MIN_SCAN_INTERVAL_SECONDS,
            )
            if entry
            else DEFAULT_SCAN_INTERVAL
        )
        default_active_scan_interval = (
            safe_int_option(
                entry_options(entry),
                CONF_ACTIVE_SCAN_INTERVAL,
                DEFAULT_ACTIVE_SCAN_INTERVAL,
                min_value=_MIN_SCAN_INTERVAL_SECONDS,
            )
            if entry
            else DEFAULT_ACTIVE_SCAN_INTERVAL
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME, default=default_email): str,
                    vol.Required(CONF_PASSWORD): str,
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=default_scan_interval
                    ): _SCAN_INTERVAL_VALIDATOR,
                    vol.Required(
                        CONF_ACTIVE_SCAN_INTERVAL, default=default_active_scan_interval
                    ): _SCAN_INTERVAL_VALIDATOR,
                    vol.Optional(
                        CONF_REMEMBER_PASSWORD,
                        default=bool(entry and entry.data.get(CONF_PASSWORD)),
                    ): bool,
                }
            ),
            errors=errors,
        )

    async def _finish_reconfigure(self, entry_data: dict):
        """Terminal action for a reconfigure: persist creds + scan intervals."""
        # Re-fetch the entry at finish time rather than caching it across the
        # (possible) MFA round-trip — the registry can change underneath us.
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None:
            # The entry was removed while the user was paused (e.g. on the
            # MFA form). Nothing left to update — abort cleanly instead of
            # dereferencing None.
            return self.async_abort(reason="entry_not_found")
        # Persist polling intervals into entry.options so the coordinator
        # picks them up the same way the OptionsFlow does.
        new_options = {
            **entry_options(entry),
            CONF_SCAN_INTERVAL: int(self._pending_scan_interval),
            CONF_ACTIVE_SCAN_INTERVAL: int(self._pending_active_scan_interval),
        }
        # Update the stored data/options. When the entry is already loaded the
        # update listener registered in async_setup_entry reloads it exactly
        # once on this change. When the initial setup failed there is no such
        # listener, so reload explicitly — otherwise the freshly-stored
        # credentials sit unused until a full HA restart (issue #283). Calling
        # async_update_reload_and_abort unconditionally would double-reload in
        # the loaded case (helper schedules + listener fires) and race the
        # unload, surfacing as "failed to unload".
        self.hass.config_entries.async_update_entry(
            entry,
            data=self._merge_entry_data(entry, entry_data),
            options=new_options,
        )
        self._reload_if_setup_failed(entry)
        return self.async_abort(reason="reconfigure_successful")

    async def async_step_reauth(self, entry_data):
        """Trigger a reauth flow when the stored RT has been invalidated."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Collect fresh credentials to mint new tokens."""
        errors: dict[str, str] = {}
        entry = self._reauth_entry
        assert entry is not None
        # Older config entries may not have stored email under CONF_USERNAME,
        # so fall back to the entry title (which we set to the email at
        # create time).
        default_email = (entry.data.get(CONF_USERNAME) or entry.title or "").strip()

        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            # Reauth is bound to the entry's existing email; users who
            # need a different account must remove and re-add the
            # integration. This prevents silently rebinding the entry
            # (and all its entities) to a different Generac account.
            email = default_email
            remember = user_input.get(CONF_REMEMBER_PASSWORD, False)

            try:
                entry_data, error = await self._try_login(email, password, remember)
            except MfaRequiredError as ex:
                self._login_flow = ex.flow
                self._mfa_origin = "reauth"
                self._pending_email = email
                return await self.async_step_mfa()

            if error is None:
                return await self._finish_reauth(entry_data)
            errors["base"] = error

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PASSWORD): str,
                    vol.Optional(
                        CONF_REMEMBER_PASSWORD,
                        default=bool(entry.data.get(CONF_PASSWORD)),
                    ): bool,
                }
            ),
            description_placeholders={"username": default_email},
            errors=errors,
        )

    async def _finish_reauth(self, entry_data: dict):
        """Terminal action for a reauth: overwrite creds in place."""
        entry = self._reauth_entry
        assert entry is not None
        # Update the stored credentials. When the entry is already loaded the
        # update listener reloads it on this change; when the initial setup
        # failed (no listener) reload explicitly so the new tokens take effect
        # without a full HA restart (issue #283). An unconditional explicit
        # reload here would race the listener-driven one in the loaded case and
        # surface as "failed to unload".
        self.hass.config_entries.async_update_entry(
            entry, data=self._merge_entry_data(entry, entry_data)
        )
        self._reload_if_setup_failed(entry)
        return self.async_abort(reason="reauth_successful")

    async def async_step_mfa(self, user_input=None):
        """Collect and submit a one-time MFA code (generic fallback step)."""
        return await self._async_handle_mfa(user_input)

    async def async_step_mfa_sms(self, user_input=None):
        """Collect and submit a one-time SMS MFA code."""
        return await self._async_handle_mfa(user_input)

    async def async_step_mfa_otp(self, user_input=None):
        """Collect and submit a one-time authenticator-app MFA code."""
        return await self._async_handle_mfa(user_input)

    async def async_step_mfa_email(self, user_input=None):
        """Collect and submit a one-time email MFA code."""
        return await self._async_handle_mfa(user_input)

    async def _async_handle_mfa(self, user_input=None):
        """Collect and submit the one-time MFA code (SMS / app / email).

        Shared by all three origins (user / reconfigure / reauth); on
        success it dispatches to the matching terminal action via
        self._mfa_origin.
        """
        errors: dict[str, str] = {}
        flow = self._login_flow
        assert flow is not None

        if user_input is not None:
            code = user_input[CONF_MFA_CODE].strip()
            try:
                auth = await flow.submit_mfa_code(code)
            except InvalidMfaCodeError as ex:
                # Wrong/expired code — let the user try again with the same
                # (still open) flow.
                _LOGGER.warning("MFA code rejected: %s", ex)
                errors["base"] = "mfa_invalid"
            except MfaRequiredError as ex:
                # Auth0 chained a second factor; keep the (same) flow and
                # re-prompt — a fresh code was sent for the new factor.
                self._login_flow = ex.flow
                flow = ex.flow
            except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
                # Any transient transport failure (connection reset, server
                # disconnect, timeout, …) — keep the paused flow so the user
                # can retry without restarting and re-requesting a code.
                _LOGGER.error("Network error during MFA submit: %s", ex)
                errors["base"] = "auth0_unreachable"
            except MfaUnsupportedError as ex:
                _LOGGER.error("Unsupported follow-on MFA factor: %s", ex)
                await self._discard_login_flow()
                return self.async_abort(reason="mfa_unsupported")
            except Exception as ex:  # noqa: BLE001
                # Any other failure is terminal for this attempt: drop the
                # flow and abort so the user starts over cleanly.
                _LOGGER.error("MFA submit failed: %s", ex, exc_info=True)
                await self._discard_login_flow()
                return self.async_abort(reason="mfa_failed")
            else:
                # No password is stored for MFA accounts: an unattended
                # re-login would stall on the same challenge. They get the
                # expiry Repairs warning instead.
                entry_data = self._entry_data(auth, self._pending_email, None)
                self._login_flow = None
                return await self._finish_origin(entry_data)

        step_id = _MFA_STEP_BY_TYPE.get(flow.mfa_type, "mfa")
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({vol.Required(CONF_MFA_CODE): str}),
            errors=errors,
        )

    async def _finish_origin(self, entry_data: dict):
        """Dispatch the post-MFA terminal action for the originating step."""
        origin = self._mfa_origin
        if origin == "user":
            return await self._finish_user(entry_data)
        if origin == "reconfigure":
            return await self._finish_reconfigure(entry_data)
        if origin == "reauth":
            return await self._finish_reauth(entry_data)
        raise RuntimeError(f"unknown mfa origin {origin!r}")

    async def _discard_login_flow(self) -> None:
        """Drop and close the paused login flow (idempotent)."""
        flow = self._login_flow
        self._login_flow = None
        if flow is not None:
            await flow.aclose()

    @callback
    def async_remove(self) -> None:
        """Close the login session if the flow is abandoned mid-MFA.

        HA calls this synchronously when the flow is removed, so an async
        override would never run. Schedule the close instead; aclose() is
        idempotent and never raises.
        """
        flow = self._login_flow
        self._login_flow = None
        if flow is not None:
            self.hass.async_create_task(flow.aclose())

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return GeneracOptionsFlowHandler(config_entry)


def _option_validator(key: str, option_type: type):
    """Build a Voluptuous validator for an integration option."""
    if key in (CONF_SCAN_INTERVAL, CONF_ACTIVE_SCAN_INTERVAL):
        return _SCAN_INTERVAL_VALIDATOR
    if key == CONF_FUEL_BURN_RATE:
        return vol.All(
            vol.Coerce(float),
            vol.Range(min=0.0, max=_MAX_FLOAT_OPTION_VALUE, min_included=False),
        )
    if option_type is float:
        return vol.All(
            vol.Coerce(float),
            vol.Range(min=0.0, max=_MAX_FLOAT_OPTION_VALUE),
        )
    if key in (CONF_SERVICE_INTERVAL_HOURS, CONF_EXERCISE_INTERVAL_DAYS):
        return vol.All(vol.Coerce(int), vol.Range(min=0))
    return option_type


class GeneracOptionsFlowHandler(config_entries.OptionsFlow):
    """Config flow options handler for generac."""

    def __init__(self, config_entry):
        self.options = dict(entry_options(config_entry))

    @staticmethod
    def _option_default(key: str, opt: dict, current: dict):
        """Return a safe form default for an option key."""
        if key in (CONF_SCAN_INTERVAL, CONF_ACTIVE_SCAN_INTERVAL):
            return safe_int_option(
                current, key, opt["default"], min_value=_MIN_SCAN_INTERVAL_SECONDS
            )
        if key in (CONF_SERVICE_INTERVAL_HOURS, CONF_EXERCISE_INTERVAL_DAYS):
            return safe_int_option(current, key, opt["default"], min_value=0)
        if key == CONF_FUEL_BURN_RATE:
            rate = safe_float(current.get(key, opt["default"]), key)
            return (
                rate
                if rate is not None and 0.0 < rate <= _MAX_FLOAT_OPTION_VALUE
                else DEFAULT_FUEL_BURN_RATE
            )
        if opt["type"] is float:
            val = safe_float(current.get(key, opt["default"]), key)
            return (
                val
                if val is not None and 0.0 <= val <= _MAX_FLOAT_OPTION_VALUE
                else opt["default"]
            )
        if opt["type"] is bool:
            val = current.get(key, opt["default"])
            return val if isinstance(val, bool) else opt["default"]
        return current.get(key, opt["default"])

    async def async_step_init(self, user_input=None):  # pylint: disable=unused-argument
        return await self.async_step_user()

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            self.options.update(user_input)
            return self.async_create_entry(title="", data=self.options)

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        k, default=self._option_default(k, v, self.options)
                    ): _option_validator(k, v["type"])
                    for k, v in CONF_OPTIONS.items()
                }
            ),
        )
