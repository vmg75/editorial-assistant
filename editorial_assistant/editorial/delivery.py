"""Delivery of an explicitly selected, approved release."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..telegram.api import TelegramError


class DeliveryError(RuntimeError):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


class VKPublisher:
    def post(self, owner_id, content):
        token = os.environ.get("VK_COMMUNITY_TOKEN")
        if not token:
            raise DeliveryError("Не задан VK_COMMUNITY_TOKEN.")
        request = Request("https://api.vk.ru/method/wall.post", data=urlencode({
            "v": "5.199", "owner_id": owner_id, "from_group": 1, "message": content,
            "access_token": token,
        }).encode())
        try:
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
        except HTTPError as error:
            status = error.code
            error.close()
            raise DeliveryError(f"VK HTTP {status}.", uncertain=status >= 500) from None
        except (URLError, OSError, ValueError):
            raise DeliveryError("Ответ VK не получен.", uncertain=True) from None
        if not isinstance(result, dict):
            raise DeliveryError("Некорректный ответ VK.", uncertain=True)
        if "error" in result:
            code = result["error"].get("error_code") if isinstance(result["error"], dict) else None
            # Only definitive authorization/validation failures are safe to retry.
            raise DeliveryError(f"VK API: ошибка {code}.",
                                uncertain=code not in {5, 6, 7, 15, 27, 100, 214})
        response = result.get("response")
        post_id = response.get("post_id") if isinstance(response, dict) else None
        if type(post_id) is not int or post_id <= 0:
            raise DeliveryError("VK не вернул ID записи.", uncertain=True)
        return post_id


def destination_for(settings):
    destination = settings.get("destination", {})
    kind = settings.get("type")
    field = {"telegram": "chat_id", "vk": "owner_id"}.get(kind)
    if field and isinstance(destination, dict) and type(destination.get(field)) is int and destination[field] < 0:
        return {"type": kind, field: destination[field]}
    return None


def telegram_length(text):
    return len(text.encode("utf-16-le")) // 2


def telegram_parts(text, limit=4096):
    start = size = 0
    for index, char in enumerate(text):
        width = 2 if ord(char) > 0xffff else 1
        if size + width > limit:
            yield text[start:index]
            start, size = index, 0
        size += width
    if start < len(text):
        yield text[start:]


class Publisher:
    def __init__(self, telegram, store, *, vk=None):
        self.telegram = telegram
        self.store = store
        self.vk = vk or VKPublisher()

    def publish(self, event_id, version, channel, destination, fingerprint):
        draft = self.store.draft(event_id, version)
        if fingerprint != draft.fingerprint:
            raise ValueError("Содержимое выпуска изменилось.")
        content = draft.release["materials"][channel]["content"]
        if not content.strip():
            raise ValueError("Текст выпуска пуст.")
        attempt = self.store.start_delivery(event_id, version, channel, fingerprint, destination)
        receipt = {"links": []}
        try:
            if destination["type"] == "vk":
                owner = destination["owner_id"]
                post_id = self.vk.post(owner, content)
                receipt["links"].append(f"https://vk.ru/wall{owner}_{post_id}")
            else:
                self._telegram(destination["chat_id"], draft, content, receipt, attempt)
        except TelegramError as error:
            definitive = error.status in {400, 401, 403, 404, 429}
            state = "failed" if definitive and not receipt["links"] else "uncertain"
            self.store.finish_delivery(attempt, state, receipt, str(error))
        except DeliveryError as error:
            state = "uncertain" if error.uncertain or receipt["links"] else "failed"
            self.store.finish_delivery(attempt, state, receipt, str(error))
        else:
            self.store.finish_delivery(attempt, "published", receipt)

    def _telegram(self, chat_id, draft, content, receipt, attempt):
        def record(message_id):
            # Telegram's private channel URLs use the unmarked channel ID.
            chat = str(chat_id)
            receipt["links"].append(f"https://t.me/c/{chat[4:]}/{message_id}"
                                    if chat.startswith("-100") else f"Telegram message {message_id}")
            self.store.delivery_progress(attempt, receipt)

        image = draft.illustration
        if image:
            extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[image.media_type]
            # Keep a complete caption when it fits. Longer approved texts are
            # sent separately so no characters are lost or split in a sentence.
            caption = content if telegram_length(content) <= 1024 else ""
            record(self.telegram.photo(chat_id, f"cover.{extension}", image.media_type,
                                       image.content, caption))
            if caption:
                return
        for part in telegram_parts(content):
            record(self.telegram.message(chat_id, part))
