"""Run the personal Telegram vocabulary bot, version 1.0."""

import http.client
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from telegram_api import Telegram, TelegramError
from vocabulary import handle_message, open_database


def owner_message(update: dict, owner: int) -> dict | None:
    message = update.get("message", {})
    chat = message.get("chat", {})
    if (chat.get("type") == "private" and chat.get("id") == owner
            and message.get("from", {}).get("id") == owner):
        return message
    return None


def flush_outbox(db: sqlite3.Connection, api: Telegram, owner: int) -> None:
    while row := db.execute("SELECT * FROM outbox ORDER BY id LIMIT 1").fetchone():
        if row["filename"]:
            api.send_document(owner, row["filename"], row["body"])
        else:
            api.send_text(owner, row["body"])
        with db:
            db.execute("DELETE FROM outbox WHERE id = ?", (row["id"],))


def run(api: Telegram, owner: int | None, db: sqlite3.Connection | None) -> None:
    offset = None
    delay = 1
    pairing = f"/start {secrets.token_hex(4)}" if owner is None else None
    if pairing:
        print(f"Отправь боту в личный чат: {pairing}", flush=True)
    else:
        logging.info("Бот v1.0 запущен.")
    while True:
        try:
            if db is not None and owner is not None:
                flush_outbox(db, api, owner)
            updates = api.updates(offset)
            for update in updates:
                if owner is None:
                    msg = update.get("message", {})
                    chat = msg.get("chat", {})
                    if (chat.get("type") == "private" and msg.get("text") == pairing
                            and msg.get("from", {}).get("id") == chat.get("id")):
                        print(f"Твой TELEGRAM_OWNER_ID: {chat['id']}")
                        return
                elif db is not None and (msg := owner_message(update, owner)):
                    # The pairing command can be replayed on the first regular launch.
                    if not re.fullmatch(r"/start [a-f0-9]{8}", msg.get("text", "")):
                        handle_message(db, msg["message_id"], msg.get("text", ""))
                offset = update["update_id"] + 1
            if not updates:
                offset = None  # The poll already acknowledged the previous batch.
            delay = 1
        except TelegramError as exc:
            if exc.code < 500 and exc.code != 429:
                raise SystemExit(f"{exc}. Проверь токен, доступ к чату и отсутствие "
                                 "второго процесса или webhook.") from None
            wait = max(delay, exc.retry_after)
            logging.warning("%s. Повтор через %s с.", exc, wait)
            time.sleep(wait)
            delay = min(delay * 2, 60)
        except (OSError, http.client.HTTPException) as exc:
            logging.warning("Ошибка соединения (%s). Повтор через %s с.", type(exc).__name__, delay)
            time.sleep(delay)
            delay = min(delay * 2, 60)


def main() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise SystemExit("Задай TELEGRAM_BOT_TOKEN из @BotFather.")
    owner_text = os.environ.get("TELEGRAM_OWNER_ID", "").strip()
    api = Telegram(token)
    if not owner_text:
        run(api, None, None)
        return
    if not re.fullmatch(r"[1-9][0-9]{0,15}", owner_text):
        raise SystemExit("TELEGRAM_OWNER_ID должен быть положительным числовым ID.")
    owner = int(owner_text)
    data_home = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    path = data_home / "VocabularyBot" / f"{token.split(':')[0]}-{owner}.sqlite3"
    logging.info("Файл словаря: %s", path)
    with closing(open_database(path)) as db:
        run(api, owner, db)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        main()
    except KeyboardInterrupt:
        pass
