from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from sqlalchemy import func, select

from app.bot import handlers
from app.bot.ui import MENU, with_business_contact
from app.core.business import DEFAULT_CONTACT_PHONE
from app.db import models as m
from app.modules import telegram_admin
from tests.conftest import login
from tests.test_bot_transport import assert_clickable_phone, context, message


def test_contact_phone_is_a_native_clickable_entity_after_emojis():
    content = with_business_contact("✅ ☕ COFFEEUP", DEFAULT_CONTACT_PHONE).as_kwargs()
    entity = content["entities"][0]
    assert entity.type == "phone_number"
    assert content["text"].encode("utf-16-le")[entity.offset * 2:(entity.offset + entity.length) * 2].decode("utf-16-le") == "+998 (99) 082-44-11"
    assert any(button.text == "📞 Aloqa" and button.style == "primary" for row in MENU.keyboard for button in row)
    assert any(button.text == "💬 Operator bilan aloqa" for row in MENU.keyboard for button in row)
    assert any(button.request_contact for row in MENU.keyboard for button in row)


async def test_settings_update_changes_bot_contact_without_resetting_admin_binding(client, seed, factory, monkeypatch):
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    async with factory.begin() as db:
        actor = await db.get(m.User, seed["admin"])
        actor.telegram_id = 5098008350
    await login(client, "admin")
    settings = (await client.get("/api/v1/settings")).json()
    assert settings["contact_phone"] == DEFAULT_CONTACT_PHONE
    settings.pop("id")
    settings["contact_phone"] = "+998 (90) 123-45-67"
    changed = await client.patch("/api/v1/settings", json=settings)
    assert changed.status_code == 200, changed.text
    assert changed.json()["contact_phone"] == "+998901234567"
    assert (await client.patch("/api/v1/settings", json=settings)).status_code == 409

    # Existing clients omitting the new field must preserve the edited phone.
    legacy = {key: changed.json()[key] for key in ("version", "bonus_percent", "referral_reward")}
    legacy["bonus_percent"] = 4
    preserved = await client.patch("/api/v1/settings", json=legacy)
    assert preserved.status_code == 200 and preserved.json()["contact_phone"] == "+998901234567"
    msg = message("📞 Aloqa")
    await handlers.on_message(msg, context(), AsyncMock(spec=Bot))
    assert_clickable_phone(msg.answer.call_args, "+998901234567")
    async with factory() as db:
        assert (await telegram_admin.principal(db, 5098008350)).id == seed["admin"]
        assert await db.scalar(select(m.Audit.id).where(m.Audit.action == "SETTINGS_UPDATED"))
    await login(client, "operator")
    assert (await client.patch("/api/v1/settings", json=legacy)).status_code == 403


@pytest.mark.parametrize("phone", [None, "", "998990824411", "+998<script>", "+012345678", "+1234567890123456"])
async def test_settings_reject_invalid_contact_phone(client, seed, phone):
    await login(client, "admin")
    payload = (await client.get("/api/v1/settings")).json()
    payload.pop("id")
    payload["contact_phone"] = phone
    assert (await client.patch("/api/v1/settings", json=payload)).status_code == 422


async def test_contact_does_not_submit_support_or_break_operator_conversation(seed, factory, monkeypatch):
    monkeypatch.setattr(handlers, "SessionFactory", factory)
    state, bot, msg = context(), AsyncMock(spec=Bot), message("📞 Aloqa")
    await handlers.on_message(msg, state, bot)
    assert_clickable_phone(msg.answer.call_args)
    msg.text = "💬 Operator bilan aloqa"
    await handlers.on_message(msg, state, bot)
    assert await state.get_state() == "support"
    assert_clickable_phone(msg.answer.call_args)
    msg.text = "📞 Aloqa"
    await handlers.on_message(msg, state, bot)
    assert await state.get_state() == "support"
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(m.Support)) == 0
    msg.text = "Buyurtmam yuzasidan savolim bor"
    await handlers.on_message(msg, state, bot)
    assert await state.get_state() is None
    assert_clickable_phone(msg.answer.call_args)
    async with factory() as db:
        assert await db.scalar(select(m.Support.text)) == msg.text
