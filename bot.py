import asyncio
import time
from dataclasses import dataclass, field
from typing import Dict

from telethon import TelegramClient, events
from telethon.tl.functions.messages import DeleteMessagesRequest

API_ID = 1234567                                  # <-- твой API_ID (число)
API_HASH = "your_api_hash_here"                   # <-- твой API_HASH
SESSION = "userbot_session"

client = TelegramClient(SESSION, API_ID, API_HASH)


# ---------- Состояния ----------

@dataclass
class MuteState:
    until: float
    partner_id: int
    message_ids: list = field(default_factory=list)


@dataclass
class NoMuteState:
    partner_id: int
    text: str
    active: bool = True
    task: asyncio.Task = None


mutes: Dict[tuple, MuteState] = {}
nomutes: Dict[tuple, NoMuteState] = {}


async def safe_delete(chat_id: int, msg_id: int):
    """Удаляет сообщение у обоих (revoke=True)."""
    try:
        await client(DeleteMessagesRequest(id=[msg_id], revoke=True))
    except Exception:
        pass


async def auto_delete_later(chat_id: int, msg_id: int, delay: int):
    await asyncio.sleep(delay)
    await safe_delete(chat_id, msg_id)


# ---------- .mute ----------

@client.on(events.NewMessage(pattern=r'^\.mute(?:\s+(\d+))?$'))
async def cmd_mute(event):
    print("MUTE CAUGHT:", event.raw_text)
    await event.delete()

    minutes = int(event.pattern_match.group(1)) if event.pattern_match.group(1) else 60
    # ограничение мута 30 дней (43200 минут)
    minutes = min(minutes, 43200)

    entity = await event.get_chat()

    if event.is_private:
        target_id = entity.id
        partner_id = entity.id
        chat_id = event.chat_id
    else:
        reply = await event.get_reply_message()
        if not reply:
            msg = await event.respond("В группе ответьте на сообщение оппонента: .mute 1000")
            asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))
            return
        target_id = reply.sender_id
        partner_id = event.sender_id
        chat_id = event.chat_id

    until = time.time() + minutes * 60
    mutes[(chat_id, target_id)] = MuteState(until=until, partner_id=partner_id)

    msg = await client.send_message(entity, f"🔇 Мут на {minutes} мин.")
    asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))


# ---------- .unmute ----------

@client.on(events.NewMessage(pattern=r'^\.unmute$'))
async def cmd_unmute(event):
    print("UNMUTE CAUGHT:", event.raw_text)
    await event.delete()

    entity = await event.get_chat()

    if event.is_private:
        target_id = entity.id
        chat_id = event.chat_id
    else:
        reply = await event.get_reply_message()
        if not reply:
            msg = await event.respond("Ответьте на сообщение оппонента: .unmute")
            asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))
            return
        target_id = reply.sender_id
        chat_id = event.chat_id

    key = (chat_id, target_id)
    if key in mutes:
        del mutes[key]
        msg = await client.send_message(entity, "🔊 Размучен.")
    else:
        msg = await client.send_message(entity, "Этот пользователь не в муте.")

    asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))


# ---------- .spam (в фоновой задаче) ----------

@client.on(events.NewMessage(pattern=r'^\.spam\s+(\d+)\s+(.+)$'))
async def cmd_spam(event):
    print("SPAM CAUGHT:", repr(event.raw_text))
    await event.delete()

    count = int(event.pattern_match.group(1))
    spam_text = event.pattern_match.group(2).strip()

    if count > 500:
        msg = await event.respond("Максимум 500 сообщений.")
        asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))
        return

    entity = await event.get_chat()

    # Запускаем спам в отдельной задаче, чтобы не блокировать другие события
    asyncio.create_task(spam_worker(entity, count, spam_text))


async def spam_worker(entity, count: int, spam_text: str):
    for i in range(count):
        try:
            await client.send_message(entity, spam_text)
        except Exception as e:
            print("SPAM ERROR:", repr(e))
            break
        await asyncio.sleep(0.05)


# ---------- .nomute ----------

@client.on(events.NewMessage(pattern=r'^\.nomute(?:\s+(.+))?$'))
async def cmd_nomute(event):
    print("NOMUTE CAUGHT:", repr(event.raw_text))
    await event.delete()

    spam_text = (event.pattern_match.group(1) or ".").strip().strip('"')
    chat_id = event.chat_id
    user_id = event.sender_id
    entity = await event.get_chat()

    if event.is_private:
        partner_id = entity.id
    else:
        reply = await event.get_reply_message()
        if not reply:
            msg = await event.respond("Ответьте на оппонента: .nomute текст")
            asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))
            return
        partner_id = reply.sender_id

    old = nomutes.get((chat_id, user_id))
    if old and old.task:
        old.active = False
        old.task.cancel()

    state = NoMuteState(partner_id=partner_id, text=spam_text, active=True)
    state.task = asyncio.create_task(nomute_worker(chat_id, user_id, state, entity))
    nomutes[(chat_id, user_id)] = state

    msg = await client.send_message(entity, "🛡️ .nomute активирован.")
    asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))


async def nomute_worker(chat_id: int, user_id: int, state: NoMuteState, entity):
    while state.active:
        mute_state = mutes.get((chat_id, user_id))
        if not mute_state or time.time() > mute_state.until:
            await asyncio.sleep(1)
            continue
        try:
            await client.send_message(entity, state.text)
        except Exception as e:
            print("nomute send error:", e)
        await asyncio.sleep(0.5)


# ---------- Удаление сообщений замученного (мгновенно) ----------

@client.on(events.NewMessage())
async def delete_muted(event):
    if not event.sender_id:
        return

    # Игнорируем команды
    if event.raw_text and event.raw_text.strip().startswith("."):
        return

    key = (event.chat_id, event.sender_id)
    state = mutes.get(key)
    if not state:
        return

    if time.time() > state.until:
        del mutes[key]
        return

    is_conversation = False

    if event.is_private:
        is_conversation = True
    else:
        if event.reply_to_msg_id:
            try:
                reply = await event.get_reply_message()
                if reply and reply.sender_id == state.partner_id:
                    is_conversation = True
            except Exception:
                pass
        if not is_conversation and event.raw_text and f"@{state.partner_id}" in event.raw_text:
            is_conversation = True

    if is_conversation:
        try:
            await event.delete()
        except Exception as e:
            print("delete error:", e)


# ---------- Запуск ----------

async def main():
    await client.start()
    me = await client.get_me()
    async for _ in client.iter_dialogs():
        pass
    print(f"Юзербот запущен как {me.first_name} (@{me.username})")
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())