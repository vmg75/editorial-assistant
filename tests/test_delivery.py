import json
import os
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

from editorial_assistant.editorial.delivery import DeliveryError, VKPublisher
from editorial_assistant.telegram.api import Telegram, TelegramError
import test_telegram_bot as fixtures


class DeliveryAPITest(unittest.TestCase):
    def test_vk_posts_as_group_with_text_and_no_attachments(self):
        remote = MagicMock()
        remote.__enter__.return_value = remote
        remote.read.return_value = b'{"response":{"post_id":12}}'
        with patch.dict(os.environ, {"VK_COMMUNITY_TOKEN": "fixture"}), \
                patch("editorial_assistant.editorial.delivery.urlopen", return_value=remote) as call:
            self.assertEqual(VKPublisher().post(-12345, "Новость"), 12)
        params = parse_qs(call.call_args.args[0].data.decode())
        self.assertEqual(params["owner_id"], ["-12345"])
        self.assertEqual(params["from_group"], ["1"])
        self.assertEqual(params["message"], ["Новость"])
        self.assertNotIn("attachments", params)

    def test_telegram_photo_uses_photo_form_field(self):
        remote = MagicMock()
        remote.__enter__.return_value = remote
        remote.read.return_value = b'{"ok":true,"result":{"message_id":42}}'
        with patch("editorial_assistant.telegram.api.api_opener") as opener:
            opener.return_value.open.return_value = remote
            self.assertEqual(Telegram("fixture").photo(-100123, "cover.png", "image/png", b"picture", "Caption"), 42)
        request = opener.return_value.open.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/sendPhoto"))
        self.assertIn(b'name="photo"; filename="cover.png"', request.data)
        self.assertIn(b"picture", request.data)
        self.assertIn(b"Caption", request.data)

    def test_rich_post_uploads_image_with_full_text_in_one_request(self):
        remote = MagicMock()
        remote.__enter__.return_value = remote
        remote.read.return_value = b'{"ok":true,"result":{"message_id":43}}'
        text = "Полный текст новости.\n\n" * 80
        with patch("editorial_assistant.telegram.api.api_opener") as opener:
            opener.return_value.open.return_value = remote
            self.assertEqual(Telegram("fixture").rich_post(-100123, text,
                photo=("cover.png", "image/png", b"picture")), 43)
        request = opener.return_value.open.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/sendRichMessage"))
        self.assertIn(b'name="cover"; filename="cover.png"', request.data)
        payload = request.data.split(b'name="rich_message"\r\n\r\n', 1)[1].split(b"\r\n--", 1)[0]
        self.assertEqual(json.loads(payload)["blocks"], [
            {"type": "photo", "photo": {"type": "photo", "media": "attach://cover"}},
            {"type": "paragraph", "text": text},
        ])


class DeliveryTest(unittest.TestCase):
    restart = fixtures.BotTest.restart
    send = fixtures.BotTest.send
    click = fixtures.BotTest.click

    def setUp(self):
        fixtures.BotTest.setUp(self)
        self.workflow.channels["channels"]["telegram_main"]["destination"] = {"chat_id": -1001234567890}
        self.workflow.channels["channels"]["vk_main"] = {
            "type": "vk", "label": "VK", "destination": {"owner_id": -12345},
        }
        self.workflow.channels["presets"]["telegram_and_vk"] = {
            "label": "Telegram + VK", "channels": ["telegram_main", "vk_main"],
        }
        self.workflow.channels["presets"]["vk"] = {"label": "VK", "channels": ["vk_main"]}
        self.photos = []
        self.rich = []
        self.posts = []
        self.telegram.photo = self.photo
        self.telegram.rich_post = self.rich_post
        self.bot.publisher.vk = self

    def photo(self, chat, name, mime, data, caption):
        self.photos.append((chat, data, caption))
        return 71

    def post(self, owner_id, content):
        self.posts.append((owner_id, content))
        return 21

    def configured(self):
        return True

    def rich_post(self, chat, text, *, photo=None):
        self.rich.append((chat, text, photo))
        return 72

    def approve(self, preset):
        self.send("/search")
        self.click("Выбрать")
        self.click(preset)
        self.click("Согласовать")
        self.click("Подтвердить версию")
        self.assertFalse(self.photos)
        self.assertFalse(self.posts)
        return self.store.draft(2, 1)

    def test_combined_delivery_and_repeated_click(self):
        draft = self.approve("Telegram + VK")
        token = self.telegram.button("Опубликовать на всех доступных площадках")
        first_message = len(self.telegram.messages)
        first_documents = len(self.telegram.documents)
        self.click("", token=token)
        self.click("", token=token)
        self.assertEqual(self.photos, [(-1001234567890, draft.illustration.content,
                                         draft.release["materials"]["telegram_main"]["content"])])
        self.assertEqual(self.posts, [(-12345, draft.release["materials"]["vk_main"]["content"])])
        rows = self.store.delivery_status(2, 1)
        self.assertEqual([row["state"] for row in rows], ["published", "published"])
        self.assertEqual(json.loads(rows[0]["receipt"])["links"], ["https://t.me/c/1234567890/71"])
        self.assertEqual(json.loads(rows[1]["receipt"])["links"], ["https://vk.ru/wall-12345_21"])
        self.assertIn("Telegram — опубликовано", self.telegram.messages[-1][1])
        self.assertIn("VK — опубликовано", self.telegram.messages[-1][1])
        self.assertEqual(len(self.telegram.documents), first_documents)
        self.assertFalse(any("Проверка" in message[1] for message in self.telegram.messages[first_message:]))

    def test_vk_only_has_no_image(self):
        draft = self.approve("VK")
        self.assertIsNone(draft.illustration)
        self.click("Опубликовать: VK")
        self.assertEqual(len(self.posts), 1)
        self.assertFalse(self.photos)

    def test_unknown_vk_result_does_not_retry_or_resend_telegram(self):
        self.approve("Telegram + VK")
        def fail(owner, content):
            self.posts.append((owner, content))
            raise DeliveryError("Ответ VK не получен.", uncertain=True)

        self.bot.publisher.vk.post = fail
        token = self.telegram.button("Опубликовать на всех доступных площадках")
        self.click("", token=token)
        self.click("", token=token)
        self.assertEqual(len(self.photos), 1)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual([row["state"] for row in self.store.delivery_status(2, 1)],
                         ["published", "uncertain"])

    def test_long_telegram_text_and_image_are_one_post(self):
        self.send("/search")
        self.click("Выбрать")
        self.click("Telegram")
        self.click("Заменить текст вручную")
        self.click("Telegram · Пост")
        self.send("т" * 1500, reply=len(self.telegram.messages))
        self.click("Согласовать")
        self.click("Подтвердить версию")
        token = self.telegram.button("Опубликовать: Telegram")
        self.click("", token=token)
        self.click("", token=token)
        draft = self.store.draft(2, 2)
        self.assertFalse(self.photos)
        self.assertEqual(self.rich, [(-1001234567890, "т" * 1500,
                                      ("cover.png", "image/png", draft.illustration.content))])
        self.assertFalse(any(message[0] == -1001234567890 for message in self.telegram.messages))
        row = self.store.delivery_status(2, 2)[0]
        self.assertEqual(row["state"], "published")
        self.assertEqual(json.loads(row["receipt"])["links"], ["https://t.me/c/1234567890/72"])

    def test_rich_post_failure_never_falls_back_to_separate_messages(self):
        self.send("/search")
        self.click("Выбрать")
        self.click("Telegram")
        self.click("Заменить текст вручную")
        self.click("Telegram · Пост")
        self.send("т" * 1500, reply=len(self.telegram.messages))
        self.click("Согласовать")
        self.click("Подтвердить версию")
        with patch.object(self.telegram, "rich_post", side_effect=TelegramError(400)) as rich_post:
            self.click("Опубликовать: Telegram")
        rich_post.assert_called_once()
        self.assertFalse(self.photos)
        self.assertFalse(any(message[0] == -1001234567890 for message in self.telegram.messages))
        self.assertEqual(self.store.delivery_status(2, 2)[0]["state"], "failed")
