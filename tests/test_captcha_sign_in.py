"""eufy's CAPTCHA in the user and reauth flows: the picture in the form, the answer back.

The fake cloud's captcha (``FakeCloud.captcha_answer``) answers the sign-in with eufy's
"needs a captcha" code until a login carries the latest captcha's id and
:data:`ANSWER`; a wrong answer gets "wrong captcha" and a new captcha. The library
fetches each captcha's picture as it does from eufy.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from anker_eufy_security import (
    CloudApiError,
    EufySecurity,
    KeyExchangeRefusedError,
    LoginChallengeError,
)
from anker_eufy_security.testing import SYNTHETIC, FakeCloud
from conftest import set_up_warm
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from test_two_step_verification import two_step

from custom_components.anker_eufy_integration import errors, runtime
from custom_components.anker_eufy_integration.const import DOMAIN

ANSWER = "WXYZ"


@pytest.fixture
def captcha_cloud(fake_cloud: FakeCloud) -> FakeCloud:
    """The fake cloud, its sign-in needing a captcha answered with :data:`ANSWER`."""
    fake_cloud.captcha_answer = ANSWER
    return fake_cloud


async def _add(hass: HomeAssistant) -> Any:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: SYNTHETIC.email, CONF_PASSWORD: SYNTHETIC.password}
    )


async def _solve(hass: HomeAssistant, result: Any, answer: str = ANSWER) -> Any:
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"captcha_answer": answer}
    )
    await hass.async_block_till_done()
    return result


async def _unload_all(hass: HomeAssistant) -> None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _picture(result: Any) -> str:
    return str(result["description_placeholders"]["captcha_image"])


async def test_an_account_is_added_by_answering_the_captcha_shown_in_the_form(
    hass: HomeAssistant,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:

    result = await _add(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "captcha"
    assert result["errors"] == {}
    assert f'src="data:image/png;base64,{captcha_cloud.captcha_image}"' in _picture(result)
    assert SYNTHETIC.email not in str(result.get("description_placeholders"))

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert captcha_cloud.captcha_answers == [("captcha-1", ANSWER)]

    await _unload_all(hass)


async def test_a_wrong_answer_shows_a_new_captcha(
    hass: HomeAssistant,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    result = await _add(hass)

    result = await _solve(hass, result, "nope")
    assert result["step_id"] == "captcha"
    assert result["errors"] == {"base": "invalid_captcha"}
    assert captcha_cloud.captcha_ids == ["captcha-1", "captcha-2"]

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert captcha_cloud.captcha_answers == [("captcha-1", "nope"), ("captcha-2", ANSWER)]

    await _unload_all(hass)


async def test_an_empty_answer_is_asked_again_without_a_sign_in(
    hass: HomeAssistant,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    result = await _add(hass)

    result = await _solve(hass, result, "  ")
    assert result["step_id"] == "captcha"
    assert result["errors"] == {"captcha_answer": "captcha_missing"}
    assert captcha_cloud.captcha_answers == []

    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_a_captcha_then_an_e_mailed_code_moves_to_the_code_form(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    two_step(monkeypatch, captcha_cloud)
    result = await _add(hass)

    result = await _solve(hass, result)
    assert result["step_id"] == "verify_code"
    assert result["errors"] == {}

    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_a_reauth_captcha_is_answered_in_the_form(
    hass: HomeAssistant,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: SYNTHETIC.password}
    )
    assert result["step_id"] == "captcha"
    assert "data:image/png;base64," in _picture(result)

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert captcha_cloud.captcha_answers == [("captcha-1", ANSWER)]
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await _unload_all(hass)


async def test_a_reconfigure_captcha_is_answered_with_the_saved_password(
    hass: HomeAssistant,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "captcha"

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert captcha_cloud.captcha_answers == [("captcha-1", ANSWER)]
    assert entry.state is ConfigEntryState.LOADED

    await _unload_all(hass)


async def test_a_captcha_without_a_picture_shows_the_form_without_one(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    """Nothing to show: the form says so and offers another picture, sending nothing."""
    fake_cloud.login_error = LoginChallengeError("captcha", captcha_id="captcha-1")
    result = await _add(hass)
    assert result["step_id"] == "captcha_no_picture"
    assert result["errors"] == {}
    assert "captcha_image" not in (result["description_placeholders"] or {})

    hass.config_entries.flow.async_abort(result["flow_id"])


@pytest.mark.parametrize(
    "image", ['data:image/png;base64,AA"><script>', "javascript:alert(1)", "https://x/y.png"]
)
async def test_a_picture_that_is_not_a_plain_data_image_is_never_shown(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    image: str,
) -> None:
    fake_cloud.login_error = LoginChallengeError(
        "captcha", captcha_id="captcha-1", captcha_image=image
    )
    result = await _add(hass)
    assert result["step_id"] == "captcha_no_picture"
    assert image not in str(result["description_placeholders"])

    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_another_picture_is_fetched_without_a_sign_in(
    hass: HomeAssistant,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    result = await _add(hass)
    logins = captcha_cloud.calls.count("login")

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"new_captcha": True}
    )
    assert result["step_id"] == "captcha"
    assert result["errors"] == {}
    assert captcha_cloud.captcha_ids == ["captcha-1", "captcha-2"]
    assert captcha_cloud.captcha_answers == []
    assert captcha_cloud.calls.count("login") == logins

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert captcha_cloud.captcha_answers == [("captcha-2", ANSWER)]

    await _unload_all(hass)


async def test_a_reauth_fetches_another_picture(
    hass: HomeAssistant,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: SYNTHETIC.password}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"new_captcha": True}
    )
    assert result["step_id"] == "captcha"
    assert captcha_cloud.captcha_ids == ["captcha-1", "captcha-2"]

    result = await _solve(hass, result)
    assert result["reason"] == "reauth_successful"
    assert captcha_cloud.captcha_answers == [("captcha-2", ANSWER)]
    await hass.async_block_till_done()

    await _unload_all(hass)


async def test_spaces_in_the_answer_are_dropped(
    hass: HomeAssistant,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    result = await _add(hass)

    result = await _solve(hass, result, " W X YZ ")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert captcha_cloud.captcha_answers == [("captcha-1", ANSWER)]

    await _unload_all(hass)


def _answers_raise(monkeypatch: pytest.MonkeyPatch, *errs: Exception) -> list[str]:
    """Make the held sign-in's next answers raise ``errs`` in turn; returns the answers."""
    queue = list(errs)
    sent: list[str] = []
    real = runtime.PendingVerification.async_answer

    async def answer(self: runtime.PendingVerification, text: str) -> None:
        sent.append(text)
        if queue:
            raise queue.pop(0)
        await real(self, text)

    monkeypatch.setattr(runtime.PendingVerification, "async_answer", answer)
    return sent


@pytest.mark.parametrize(
    ("code", "errors"),
    [(100033, {"base": "invalid_captcha"}), (100032, {})],
)
async def test_only_eufys_wrong_answer_code_marks_the_answer_wrong(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    code: int,
    errors: dict[str, str],
) -> None:
    """100033 is a wrong answer; 100032 after an answer is another scope's own captcha."""
    result = await _add(hass)
    _answers_raise(
        monkeypatch,
        LoginChallengeError("captcha", captcha_id="captcha-9", captcha_image=_png(), code=code),
    )

    result = await _solve(hass, result)
    assert result["step_id"] == "captcha"
    assert result["errors"] == errors

    hass.config_entries.flow.async_abort(result["flow_id"])


@pytest.mark.parametrize("code", [463, 4404])
async def test_an_answer_refused_for_a_lapsed_key_fetches_a_new_picture(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    code: int,
) -> None:
    result = await _add(hass)
    _answers_raise(monkeypatch, CloudApiError(code))

    result = await _solve(hass, result)
    assert result["step_id"] == "captcha"
    assert result["errors"] == {"base": "captcha_expired"}
    assert captcha_cloud.captcha_ids == ["captcha-1", "captcha-2"]

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY

    await _unload_all(hass)


async def test_a_re_key_the_library_already_retried_returns_to_the_first_form(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    result = await _add(hass)
    _answers_raise(monkeypatch, KeyExchangeRefusedError(4404, status=463))

    result = await _solve(hass, result)
    assert result["step_id"] == "user"
    assert result["errors"]["base"] != "captcha_expired"
    assert captcha_cloud.captcha_ids == ["captcha-1"]


async def test_a_failed_picture_fetch_keeps_the_picture_with_an_error(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    result = await _add(hass)
    shown = _picture(result)

    async def refuse(self: EufySecurity, *, login_id: str | None = None) -> Any:
        raise CloudApiError(500)

    monkeypatch.setattr(EufySecurity, "async_new_captcha", refuse)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"new_captcha": True}
    )
    assert result["step_id"] == "captcha"
    assert result["errors"] == {"base": errors.flow_error_key(CloudApiError(500))}
    assert _picture(result) == shown

    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_a_picture_fetch_met_with_a_code_challenge_shows_the_code_form(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    captcha_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    result = await _add(hass)

    async def code(self: EufySecurity, *, login_id: str | None = None) -> Any:
        raise LoginChallengeError("verify_code", login_id=login_id or "")

    monkeypatch.setattr(EufySecurity, "async_new_captcha", code)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"new_captcha": True}
    )
    assert result["step_id"] == "verify_code"

    hass.config_entries.flow.async_abort(result["flow_id"])


def _png() -> str:
    return "data:image/png;base64,iVBORw0KGgo="
