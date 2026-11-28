"""eufy's CAPTCHA in the user and reauth flows: the picture in the form, the answer back.

The fake cloud answers the sign-in with eufy's "needs a captcha" code until a login
carries the shown captcha's id and :data:`ANSWER`; a wrong answer gets "captcha error"
and a new captcha. The library fetches each captcha's picture as it does from eufy.
"""

from __future__ import annotations

import json

from collections.abc import Callable
from typing import Any

import pytest
from anker_eufy_security import CloudApiError, EufySecurity, LoginChallengeError
from anker_eufy_security.cloud import const as cloud_const
from anker_eufy_security.testing import SYNTHETIC, FakeCloud
from anker_eufy_security.testing.cloud import _ANSWER_ATTR, _HttpAnswer, _Refusal
from conftest import set_up_warm
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.anker_eufy_integration.const import DOMAIN

ANSWER = "WXYZ"
# A 1x1 PNG, base64: what eufy's captcha endpoint carries as ``item``.
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def _coded_answer(code: int) -> CloudApiError:
    """eufy's HTTP 200 login answer carrying ``code``.

    ``FakeCloud.refusal`` declines a code the library accepts as an answer (the captcha
    codes are), so the answer is attached as the fake attaches its own: the library
    then reads it as eufy's answer and fetches the captcha picture.
    """
    error = CloudApiError(code, "captcha", endpoint=cloud_const.LOGIN_PATH)
    setattr(error, _ANSWER_ATTR, _HttpAnswer(200, json.dumps({"code": code, "msg": "captcha"})))
    return error


class Captcha:
    """A fake cloud whose login wants a captcha until it carries the right answer."""

    def __init__(self, cloud: FakeCloud, *, then_code: bool = False) -> None:
        self.cloud = cloud
        self.issued = 0
        self.answers: list[tuple[str, str]] = []
        self.solved = False
        self.then_code = then_code

    @property
    def current(self) -> str:
        return f"cap-{self.issued}"

    async def answer(self, real: Callable[..., Any], path: str, payload: Any) -> Any:
        if path == cloud_const.CAPTCHA_PATH:
            self.issued += 1
            return {"captcha_id": self.current, "item": PNG}
        if path == cloud_const.SEND_VERIFY_CODE_PATH:
            return None
        result = await real(path, payload)
        if path != cloud_const.LOGIN_PATH or self.solved:
            return result
        given = (str(payload.get("captcha_id") or ""), str(payload.get("answer") or ""))
        if given[0]:
            self.answers.append(given)
        if given == (self.current, ANSWER):
            self.solved = True
            if self.then_code:
                return {**result, "fa_info": {"info": "use verify code for 2fa", "step": 26052}}
            return result
        code = (
            cloud_const.CloudCode.LOGIN_CAPTCHA_ERROR
            if given[0]
            else cloud_const.CloudCode.LOGIN_NEED_CAPTCHA
        )
        raise _Refusal(_coded_answer(int(code)))


def captcha(monkeypatch: pytest.MonkeyPatch, cloud: FakeCloud, **kwargs: Any) -> Captcha:
    fake = Captcha(cloud, **kwargs)
    real = cloud._answer

    async def answer(path: str, payload: Any) -> Any:
        return await fake.answer(real, path, payload)

    monkeypatch.setattr(cloud, "_answer", answer)
    return fake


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
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)

    result = await _add(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "captcha"
    assert result["errors"] == {}
    assert f'src="data:image/png;base64,{PNG}"' in _picture(result)
    assert SYNTHETIC.email not in str(result.get("description_placeholders"))

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", ANSWER)]

    await _unload_all(hass)


async def test_a_wrong_answer_shows_a_new_captcha(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)

    result = await _solve(hass, result, "nope")
    assert result["step_id"] == "captcha"
    assert result["errors"] == {"base": "invalid_captcha"}
    assert fake.current == "cap-2"

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", "nope"), ("cap-2", ANSWER)]

    await _unload_all(hass)


async def test_an_empty_answer_is_asked_again_without_a_sign_in(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)

    result = await _solve(hass, result, "  ")
    assert result["step_id"] == "captcha"
    assert result["errors"] == {"captcha_answer": "invalid_captcha"}
    assert fake.answers == []

    await hass.config_entries.flow.async_abort(result["flow_id"])


async def test_a_captcha_then_an_e_mailed_code_moves_to_the_code_form(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    captcha(monkeypatch, fake_cloud, then_code=True)
    result = await _add(hass)

    result = await _solve(hass, result)
    assert result["step_id"] == "verify_code"
    assert result["errors"] == {}

    await hass.config_entries.flow.async_abort(result["flow_id"])


async def test_a_reauth_captcha_is_answered_in_the_form(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: SYNTHETIC.password}
    )
    assert result["step_id"] == "captcha"
    assert "data:image/png;base64," in _picture(result)

    result = await _solve(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert fake.answers == [("cap-1", ANSWER)]
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await _unload_all(hass)


async def test_a_captcha_without_a_picture_still_sends_the_user_to_the_eufy_app(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    """Nothing to show: the old message stands."""
    fake_cloud.login_error = LoginChallengeError("captcha")
    result = await _add(hass)
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "login_challenge"}


@pytest.mark.parametrize(
    "image", ['data:image/png;base64,AA"><script>', "javascript:alert(1)", "https://x/y.png"]
)
async def test_a_picture_that_is_not_a_plain_data_image_is_never_shown(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    image: str,
) -> None:
    fake_cloud.login_error = LoginChallengeError("captcha", captcha_id="cap-1", captcha_image=image)
    result = await _add(hass)
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "login_challenge"}
