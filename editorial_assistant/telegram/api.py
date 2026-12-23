import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request
from uuid import uuid4

from ..models.api import api_opener


class TelegramError(RuntimeError):
    def __init__(self, status=0, delay=0):
        self.status = status
        self.delay = delay
        super().__init__(f"Ошибка Telegram API ({status or 'сеть'}).")


class Telegram:
    def __init__(self, token):
        self.url = "https://api.telegram.org/bot" + token

    def call(self, method, payload, *, timeout=15, attachment=None, attachment_field="document"):
        content_type = "application/json"
        if attachment is None:
            body = json.dumps(payload).encode()
        else:
            filename, mime, content = attachment
            boundary = uuid4().hex
            form = [
                f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                for key, value in payload.items()
            ]
            form.append(
                (f'--{boundary}\r\nContent-Disposition: form-data; name="{attachment_field}"; '
                 f'filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n').encode()
            )
            body = b"".join([*form, content, f"\r\n--{boundary}--\r\n".encode()])
            content_type = f"multipart/form-data; boundary={boundary}"
        request = Request(
            f"{self.url}/{method}", data=body, headers={"Content-Type": content_type}
        )
        try:
            proxy = os.environ.get("EDITORIAL_TELEGRAM_SOCKS_PROXY", "")
            with api_opener(proxy).open(request, timeout=timeout) as response:
                result = json.load(response)
        except HTTPError as error:
            status = error.code
            try:
                delay = json.load(error).get("parameters", {}).get("retry_after", 0)
            except (ValueError, OSError):
                delay = 0
            finally:
                error.close()
            raise TelegramError(status, delay) from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise TelegramError() from None
        if not result.get("ok"):
            raise TelegramError(result.get("error_code", 0), result.get("parameters", {}).get("retry_after", 0))
        return result["result"]

    def updates(self, offset):
        return self.call(
            "getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
            timeout=35,
        )

    def answer(self, callback_id, text=""):
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    def typing(self, chat):
        self.call("sendChatAction", {"chat_id": chat, "action": "typing"})

    def set_commands(self):
        commands = [("start", "Открыть меню"), ("help", "Все команды"),
                    ("search", "Поиск публикаций"), ("news", "Резонансные зарубежные новости"),
                    ("experts", "Посты экспертов"), ("popular", "Резонансные события"),
                    ("add", "Добавить ссылку"), ("latest", "Текущая подборка"),
                    ("drafts", "Черновики и согласованные выпуски"),
                    ("draft", "Открыть выпуск"), ("cancel", "Отменить ввод")]
        commands.append(("schedule", "Настроить автоматический сбор"))
        self.call("setMyCommands", {"commands": [{"command": name, "description": description}
                                                   for name, description in commands]})

    def message(self, chat, text, keyboard=None, *, reply=False):
        payload = {
            "chat_id": chat, "text": text, "link_preview_options": {"is_disabled": True},
        }
        if reply:
            payload["reply_markup"] = {"force_reply": True}
        elif keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", payload)["message_id"]

    def document(self, chat, filename, mime, data, caption):
        # A document preserves the exact image bytes considered at approval.
        self.call("sendDocument", {"chat_id": chat, "caption": caption}, attachment=(filename, mime, data))

    def photo(self, chat, filename, mime, data, caption=""):
        return self.call("sendPhoto", {"chat_id": chat, "caption": caption},
                         attachment=(filename, mime, data), attachment_field="photo", timeout=60)["message_id"]

    def rich_post(self, chat, text, *, photo=None):
        blocks = []
        if photo:
            blocks.append({"type": "photo", "photo": {"type": "photo", "media": "attach://cover"}})
        blocks.append({"type": "paragraph", "text": text})
        rich_message = {"blocks": blocks}
        if photo:
            rich_message = json.dumps(rich_message, ensure_ascii=False)
        return self.call("sendRichMessage", {"chat_id": chat, "rich_message": rich_message},
                         attachment=photo, attachment_field="cover", timeout=60)["message_id"]
