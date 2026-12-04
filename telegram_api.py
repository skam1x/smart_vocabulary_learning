"""Small HTTPS client for the three Telegram Bot API methods used by v1."""

import http.client
import json
import secrets
from typing import Any


class TelegramError(Exception):
    def __init__(self, method: str, code: int, retry_after: int = 0):
        super().__init__(f"Telegram {method}: {code}")
        self.code = code
        self.retry_after = retry_after


class Telegram:
    def __init__(self, token: str):
        self._token = token

    def _post(self, method: str, body: bytes, content_type: str) -> Any:
        connection = http.client.HTTPSConnection("api.telegram.org", timeout=45)
        try:
            connection.request("POST", f"/bot{self._token}/{method}", body,
                               {"Content-Type": content_type})
            response = connection.getresponse()
            raw = response.read()
            try:
                data = json.loads(raw)
            except (ValueError, UnicodeError):
                raise TelegramError(method, response.status if response.status >= 400 else 502) from None
            if not data.get("ok"):
                raise TelegramError(method, data.get("error_code", response.status),
                                    data.get("parameters", {}).get("retry_after", 0))
            return data["result"]
        finally:
            connection.close()

    def updates(self, offset: int | None) -> list[dict]:
        params = {"timeout": 30, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        return self._post("getUpdates", json.dumps(params).encode(), "application/json")

    def send_text(self, chat: int, text: str) -> None:
        payload = json.dumps({"chat_id": chat, "text": text}).encode()
        self._post("sendMessage", payload, "application/json")

    def send_document(self, chat: int, filename: str, text: str) -> None:
        boundary = secrets.token_hex(24)
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
            f'filename="{filename}"\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n'
            f'{text}\r\n--{boundary}--\r\n'
        ).encode("utf-8")
        self._post("sendDocument", body, f"multipart/form-data; boundary={boundary}")
