import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

from telethon import TelegramClient, events
from telethon.errors import FloodWaitError
from telethon.tl.functions.messages import DeleteMessagesRequest

# ---------- Конфиг ----------

API_ID = int(os.getenv("API_ID", "1234567"))               # <-- вставьте свой API_ID
API_HASH = os.getenv("API_HASH", "your_api_hash")          # <-- вставьте свой API_HASH
SESSION = "userbot_session"

# ID пользователей, которым разрешены команды.
# Узнать свой ID: @userinfobot в Telegram
ALLOWED_USERS = {
    123456789,  # <-- замените на свой user_id
}

# ID чатов, где разрешены команды. Пустое множество = разрешено везде.
ALLOWED_CHATS = set()

MUTES_FILE = Path("mutes.json")

client = TelegramClient(SESSION, API_ID, API_HASH)


# ---------- Состояния ----------

@dataclass
class MuteState:
    until: Optional[float]      # None = бессрочно
    partner_id: int
    owner_id: int
    message_ids: list = field(default_factory=list)


@dataclass
class NoMuteState:
    partner_id: int
    text: str
    active: bool = True
    task: asyncio.Task = None


mutes: Dict[tuple, MuteState] = {}
nomutes: Dict[tuple, NoMuteState] = {}


# ---------- Персистентность мутов ----------

def save_mutes():
    data = {}
    for (chat_id, user_id), st in mutes.items():
        data[f"{chat_id}:{user_id}"] = {
            "until": st.until,
            "partner_id": st.partner_id,
            "owner_id": st.owner_id,
        }
    try:
        MUTES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print("save_mutes error:", e)


def load_mutes():
    if not MUTES_FILE.exists():
        return
    try:
        data = json.loads(MUTES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return
    now = time.time()
    for key, val in data.items():
        try:
            chat_s, user_s = key.split(":")
            chat_id, user_id = int(chat_s), int(user_s)
            until = val.get("until")
            if until is not None and until < now:
                continue
            mutes[(chat_id, user_id)] = MuteState(
                until=until,
                partner_id=val["partner_id"],
                owner_id=val["owner_id"],
            )
        except Exception:
            continue


# ---------- Вспомогательное ----------

def is_allowed(event) -> bool:
    if ALLOWED_USERS and event.sender_id not in ALLOWED_USERS:
        return False
    if ALLOWED_CHATS and event.chat_id not in ALLOWED_CHATS:
        return False
    return True


async def safe_delete(chat_id: int, msg_id: int):
    try:
        await client(DeleteMessagesRequest(id=[msg_id], revoke=True))
    except Exception:
        pass


async def auto_delete_later(chat_id: int, msg_id: int, delay: float):
    await asyncio.sleep(delay)
    await safe_delete(chat_id, msg_id)


# ---------- .mute ----------

@client.on(events.NewMessage(pattern=r'^\.mute(?:\s+(\d+))?$'))
async def cmd_mute(event):
    if not is_allowed(event):
        return

    print("MUTE CAUGHT:", event.raw_text)
    await event.delete()

    raw = event.pattern_match.group(1)
    minutes = int(raw) if raw else None

    entity = await event.get_chat()

    if event.is_private:
        target_id = entity.id
        partner_id = entity.id
        owner_id = event.sender_id
        chat_id = event.chat_id
    else:
        reply = await event.get_reply_message()
        if not reply:
            msg = await event.respond("В группе ответьте на сообщение оппонента: .mute 1000")
            asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))
            return
        target_id = reply.sender_id
        partner_id = event.sender_id
        owner_id = event.sender_id
        chat_id = event.chat_id

    if minutes is None:
        until = None
        label = "бессрочно"
    else:
        minutes = min(minutes, 43200)
        until = time.time() + minutes * 60
        label = f"{minutes} мин."

    mutes[(chat_id, target_id)] = MuteState(
        until=until,
        partner_id=partner_id,
        owner_id=owner_id,
    )
    save_mutes()

    msg = await client.send_message(entity, f"🔇 Мут {label}.")
    asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))


# ---------- .unmute ----------

@client.on(events.NewMessage(pattern=r'^\.unmute$'))
async def cmd_unmute(event):
    if not is_allowed(event):
        return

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
    state = mutes.get(key)

    if not state:
        msg = await client.send_message(entity, "Этот пользователь не в муте.")
    elif event.sender_id != state.owner_id:
        msg = await client.send_message(
            entity, "Снять ограничение может только тот, кто его поставил."
        )
    else:
        del mutes[key]
        save_mutes()
        msg = await client.send_message(entity, "🔊 Размучен.")

    asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))


# ---------- .spam ----------

@client.on(events.NewMessage(pattern=r'^\.spam\s+(\d+)\s+(.+)$'))
async def cmd_spam(event):
    if not is_allowed(event):
        return

    print("SPAM CAUGHT:", repr(event.raw_text))
    await event.delete()

    count = int(event.pattern_match.group(1))
    spam_text = event.pattern_match.group(2).strip()

    if count > 500:
        msg = await event.respond("Максимум 500 сообщений.")
        asyncio.create_task(auto_delete_later(event.chat_id, msg.id, 2))
        return

    entity = await event.get_chat()
    asyncio.create_task(spam_worker(entity, count, spam_text))


async def spam_worker(entity, count: int, spam_text: str):
    for _ in range(count):
        try:
            await client.send_message(entity, spam_text)
        except FloodWaitError as e:
            print(f"SPAM FloodWait {e.seconds}s")
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            print("SPAM ERROR:", repr(e))
            break
        await asyncio.sleep(0.05)


# ---------- .nomute ----------

@client.on(events.NewMessage(pattern=r'^\.nomute(?:\s+(.+))?$'))
async def cmd_nomute(event):
    if not is_allowed(event):
        return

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
        if not mute_state:
            await asyncio.sleep(1)
            continue
        if mute_state.until is not None and time.time() > mute_state.until:
            await asyncio.sleep(1)
            continue
        try:
            await client.send_message(entity, state.text)
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            print("nomute send error:", e)
        await asyncio.sleep(0.5)


# ---------- Удаление сообщений замученного ----------

@client.on(events.NewMessage())
async def delete_muted(event):
    if not event.sender_id:
        return

    # Не трогаем свои исходящие сообщения и команды разрешённых пользователей
    if event.out or event.sender_id in ALLOWED_USERS:
        return

    key = (event.chat_id, event.sender_id)
    state = mutes.get(key)
    if not state:
        return

    if state.until is not None and time.time() > state.until:
        del mutes[key]
        save_mutes()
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
    load_mutes()
    await client.start()
    me = await client.get_me()
    async for _ in client.iter_dialogs():
        pass
    print(f"Юзербот запущен как {me.first_name} (@{me.username})")
    print(f"Разрешённые пользователи: {ALLOWED_USERS or 'все'}")
    print(f"Загружено мутом: {len(mutes)}")
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
