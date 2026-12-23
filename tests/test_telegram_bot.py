import base64
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from editorial_assistant.collectors.base import Candidate
from editorial_assistant.collectors.article import ArticleUnavailable
from editorial_assistant.collectors.yandex import YandexSearch
from editorial_assistant.editorial.orchestrator import Orchestrator
from editorial_assistant.editorial.source import AlternativeSource
from editorial_assistant.editorial.store import EditorialStore
from editorial_assistant.models.routing import ModelChoice, Models
from editorial_assistant.telegram.bot import EditorBot
from editorial_assistant.telegram.env import load_env
from test_editorial_workflow import RecordedAnalysis, RecordedIllustrator, RecordedWriter


ROOT = Path(__file__).resolve().parents[1]


class ImmediateExecutor:
    def submit(self, function, *args, **kwargs):
        function(*args, **kwargs)

    def shutdown(self):
        pass


class FakeTelegram:
    def __init__(self):
        self.messages = []
        self.documents = []
        self.answers = []

    def message(self, editor, text, keyboard=None, *, reply=False):
        self.messages.append((editor, text, keyboard, reply))
        return len(self.messages)

    def document(self, *packet):
        self.documents.append(packet)

    def answer(self, callback_id, text=""):
        self.answers.append((callback_id, text))

    def typing(self, chat):
        pass

    def button(self, name):
        for _, _, keyboard, _ in reversed(self.messages):
            for row in keyboard or []:
                for button in row:
                    if button["text"] == name:
                        return button["callback_data"]
        raise AssertionError(f"Нет кнопки {name}")


class SearchFixture:
    def __init__(self):
        self.queries = []

    def collect(self, query):
        self.queries.append(query)
        return [
            Candidate("https://example.org/a", "Первая новость"),
            Candidate("https://example.org/b", "Вторая новость"),
            Candidate("https://example.org/a?utm_source=x", "Повтор"),
        ]


class ArticleFixture:
    def load(self, url):
        return "Проверочный текст источника о событии."


class BotTest(unittest.TestCase):
    def test_runtime_settings_are_literal_and_exported_values_win(self):
        fixture = self.path.parent / "test-settings.txt"
        fixture.write_text(
            'EDITORIAL_BOT_ID=42\nEDITORIAL_SEARCH_QUERY="этикет: театр"\n'
            "OPENROUTER_API_KEY=\nEDITORIAL_EDITOR_IDS=17,18 # test\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"EDITORIAL_BOT_ID": "99"}, clear=True):
            load_env(fixture)
            self.assertEqual(os.environ["EDITORIAL_BOT_ID"], "99")
            self.assertEqual(os.environ["EDITORIAL_SEARCH_QUERY"], "этикет: театр")
            self.assertEqual(os.environ["EDITORIAL_EDITOR_IDS"], "17,18")
            self.assertEqual(os.environ["OPENROUTER_API_KEY"], "")

    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.path = Path(storage.name) / "bot.sqlite3"
        self.telegram = FakeTelegram()
        self.search = SearchFixture()
        self.writer = RecordedWriter()
        self.illustrator = RecordedIllustrator()
        model_routes = {
            "analysis": ModelChoice("analysis", "sample"), "text": ModelChoice("text", "sample"),
            "image": ModelChoice("image", "sample"),
        }
        models = Models(model_routes, {"analysis": RecordedAnalysis(), "text": self.writer},
                        {"image": self.illustrator})
        channels = json.loads((ROOT / "examples/channels.json").read_text(encoding="utf-8"))
        channels["channels"]["telegram_main"]["destination"] = {"chat_id": -1001234567890}
        self.workflow = Orchestrator(models, channels)
        self.counter = 100
        self.restart()

    def restart(self):
        self.store = EditorialStore(self.path)
        self.bot = EditorBot(self.telegram, self.store, self.workflow, {"fixture": self.search}, [42], "этикет", article_loader=ArticleFixture())
        self.bot.close()
        self.bot.executor = ImmediateExecutor()

    def send(self, text, reply=None, actor=42, update_id=None):
        self.counter += 1
        self.bot.handle({"update_id": update_id or self.counter, "message": {
            "chat": {"id": actor, "type": "private"}, "from": {"id": actor},
            "text": text, "reply_to_message": {"message_id": reply},
        }})

    def click(self, label, *, token=None, actor=42):
        self.counter += 1
        self.bot.handle({"update_id": self.counter, "callback_query": {
            "id": str(self.counter), "data": token or self.telegram.button(label),
            "message": {"chat": {"id": actor, "type": "private"}}, "from": {"id": actor},
        }})

    def test_editor_workflow_persists_and_enqueues_exact_approved_version(self):
        self.workflow.channels["channels"]["telegram_second"] = {
            "type": "telegram", "label": "Второй канал", "destination": {"chat_id": -1001234567891},
        }
        self.workflow.channels["presets"]["two_telegram"] = {
            "label": "Два Telegram", "channels": ["telegram_main", "telegram_second"],
        }
        self.send("/start")
        self.click("Запустить поиск")
        self.assertEqual(self.search.queries, ["этикет"])
        self.assertEqual(len(self.store.latest()), 2)
        self.click("Выбрать")
        self.restart()
        self.click("Выбрать")
        self.click("Два Telegram")
        self.assertEqual(self.store.event(2)["version"], 1)
        request = self.writer.requests[-1][1]
        self.assertEqual(request["brief"], "Факты для подготовки выпуска.")
        self.assertTrue(request["source_url"].startswith("https://example.org/"))
        self.assertNotIn("comments", request)
        self.assertEqual(len(self.telegram.documents), 1)
        self.click("Согласовать")
        obsolete = self.telegram.button("Подтвердить версию")
        self.click("Заменить текст вручную")
        self.click("Второй канал · Пост")
        self.send("Текст редактора", reply=len(self.telegram.messages))
        self.assertEqual(self.store.draft(2, 2).release["materials"]["telegram_second"]["content"], "Текст редактора")
        self.assertEqual(len(self.illustrator.requests), 1)
        self.click("", token=obsolete)
        self.assertTrue("устарела" in self.telegram.messages[-1][1])
        self.assertFalse(self.store.query("SELECT * FROM deliveries"))

        self.click("Замечание к рисунку")
        self.send("Измени перспективу.", reply=len(self.telegram.messages))
        self.assertEqual(self.store.event(2)["version"], 3)
        self.assertEqual(len(self.writer.requests), 1)
        self.assertEqual(len(self.illustrator.requests), 2)
        self.click("Согласовать")
        self.click("Подтвердить версию")
        self.click("Подтвердить версию")
        deliveries = self.store.query("SELECT * FROM deliveries")
        self.assertEqual({row["channel"] for row in deliveries}, {"telegram_main", "telegram_second"})
        self.assertEqual({row["version"] for row in deliveries}, {3})
        self.assertEqual({row["fingerprint"] for row in deliveries}, {self.store.draft(2, 3).fingerprint})
        self.restart()
        self.send("/drafts")
        self.click("Открыть #2")
        self.assertIn("Второй канал — ожидает доставки", self.telegram.messages[-1][1])
        self.click("История версий")
        self.click("Версия 1")
        self.assertEqual(self.store.event(2)["state"], "approved")
        self.send("/draft 2 2")
        self.assertTrue(any("Выпуск v2" in text for _, text, _, _ in self.telegram.messages))
        self.send("/search ещё один поиск")
        self.assertNotIn(2, [event["id"] for event in self.store.latest()])

    def test_telegram_demo_is_isolated_and_never_publishes(self):
        with patch("editorial_assistant.demo.TelegramDemoSession.start") as start:
            self.send("/demo")
            session = self.bot.demo_sessions[42]
            session.bot.executor.shutdown()
            session.bot.executor = ImmediateExecutor()
        session.start(self.counter)
        self.assertEqual(len(self.store.query("SELECT * FROM batches")), 0)
        self.assertEqual(len(session.bot.store.latest()), 3)
        self.click("Выбрать")
        self.click("Учебный Telegram")
        self.click("Согласовать")
        self.click("Подтвердить версию")
        with patch.object(self.telegram, "photo", create=True) as photo:
            self.click("Опубликовать: Учебный Telegram")
        photo.assert_not_called()
        self.assertEqual(session.bot.store.query("SELECT state FROM deliveries")[0]["state"], "published")
        self.assertFalse(self.store.query("SELECT * FROM deliveries"))
        self.send("/news")
        self.assertIn("/demo_exit", self.telegram.messages[-1][1])
        self.send("/demo_exit")
        self.assertNotIn(42, self.bot.demo_sessions)
        self.assertFalse(self.search.queries)

    def test_defer_returns_after_restart_for_a_new_search(self):
        self.send("/search первая подборка", update_id=400)
        self.click("Отложить")
        self.restart()
        self.send("/search первая подборка", update_id=400)
        self.assertEqual(len(self.search.queries), 1)
        self.assertEqual([event["id"] for event in self.store.latest()], [1])
        self.send("/search новая подборка", update_id=401)
        self.assertEqual([event["id"] for event in self.store.latest()], [2, 1])
        self.click("Пропустить")
        self.send("/search третья подборка", update_id=402)
        self.assertEqual([event["id"] for event in self.store.latest()], [2])

    def test_only_configured_presets_and_stale_buttons_are_rejected(self):
        self.workflow.channels["channels"]["vk_main"] = {
            "type": "vk", "label": "VK", "destination": {"owner_id": -123},
        }
        self.workflow.channels["presets"]["telegram_and_vk"] = {
            "label": "Telegram + VK", "channels": ["telegram_main", "vk_main"],
        }
        self.send("/search")
        with patch.dict(os.environ, {"VK_COMMUNITY_TOKEN": "fixture"}):
            self.click("Выбрать")
            stale = self.telegram.button("Telegram + VK")
        with patch.dict(os.environ, {"VK_COMMUNITY_TOKEN": ""}):
            self.click("Выбрать")
            labels = [button["text"] for row in self.telegram.messages[-1][2] for button in row]
            self.assertEqual(labels, ["Telegram"])
            self.click("", token=stale)
            self.assertIn("не настроены", self.telegram.messages[-1][1])
            self.assertFalse(self.store.query("SELECT * FROM drafts"))

    def test_refresh_brief_rechecks_same_materials_and_rejects_old_action(self):
        self.send("/search")
        self.click("Выбрать")
        self.click("Telegram")
        original = self.store.draft(2, 1)
        token = self.telegram.button("Обновить справку и проверить")
        with patch.object(self.bot.article_loader, "load", return_value="Обновлённая статья") as load:
            with patch.object(self.workflow, "analyze", return_value="Новая справка") as analyze:
                self.click("Обновить справку и проверить")
        load.assert_called_once_with(original.release["source"]["url"])
        analyze.assert_called_once_with(original.release["source"], "Обновлённая статья")
        refreshed = self.store.draft(2, 2)
        self.assertEqual(refreshed.brief, "Новая справка")
        self.assertEqual(refreshed.parent_revision, 1)
        self.assertEqual(refreshed.release["materials"], original.release["materials"])
        self.assertEqual(refreshed.illustration, original.illustration)
        self.assertEqual(json.loads(refreshed.feedback_json), {"research_refresh": "live_article"})
        self.assertEqual(len(self.writer.requests), 1)
        self.assertEqual(len(self.illustrator.requests), 1)
        self.assertEqual(refreshed.review.verdict, "PASS")
        self.click("", token=token)
        self.assertIn("устарела", self.telegram.messages[-1][1])
        self.assertEqual(self.store.event(2)["version"], 2)
        self.assertFalse(self.store.query("SELECT * FROM deliveries"))

    def test_unavailable_source_uses_verified_alternative_and_keeps_provenance(self):
        self.send("/search")
        self.click("Выбрать")
        original = self.store.event(2)
        with patch.object(self.bot.article_loader, "load", side_effect=ArticleUnavailable("Недоступно")):
            with patch.object(self.bot, "alternative_sources") as alternatives:
                alternatives.find.return_value = AlternativeSource(
                    Candidate("https://other.example.org/same", "Другой источник"), "Загруженный текст", "Совпадает цитата.",
                )
                self.click("Telegram")
        draft = self.store.draft(2, 1)
        self.assertEqual(draft.release["source"]["url"], "https://other.example.org/same")
        self.assertEqual(draft.release["source"]["original_url"], original["url"])
        self.assertEqual(self.writer.requests[-1][1]["source_url"], "https://other.example.org/same")
        self.assertIn("Исходная ссылка подборки", "\n".join(item[1] for item in self.telegram.messages))
        self.assertEqual(self.store.event(2)["state"], "draft")

    def test_unavailable_source_without_matching_alternative_keeps_event_open(self):
        self.send("/search")
        self.click("Выбрать")
        with patch.object(self.bot.article_loader, "load", side_effect=ArticleUnavailable("Недоступно")):
            with patch.object(self.bot, "alternative_sources") as alternatives:
                alternatives.find.return_value = None
                self.click("Telegram")
        self.assertEqual(self.store.event(2)["state"], "new")
        self.assertEqual(self.store.event(2)["version"], 0)
        self.assertFalse(self.writer.requests)
        self.assertIn("Выпуск не создан", self.telegram.messages[-1][1])
        self.assertTrue(self.telegram.button("Уточнить факты"))

    def test_refresh_legacy_brief_uses_saved_source_if_live_page_unavailable(self):
        self.send("/search")
        self.click("Выбрать")
        legacy = ("Материал источника\nСохранённая страница\n\nДополнение редактора\n"
                  "Факт редактора\n\nСправка исследователя\nСтарая справка")
        with patch.object(self.workflow, "analyze", return_value=legacy):
            self.click("Telegram")
        with patch.object(self.bot.article_loader, "load", side_effect=ArticleUnavailable("Страница недоступна")):
            with patch.object(self.workflow, "analyze", return_value="Свежая справка") as analyze:
                self.click("Обновить справку и проверить")
        analyze.assert_called_once_with(self.store.draft(2, 1).release["source"], "Сохранённая страница")
        refreshed = self.store.draft(2, 2)
        self.assertEqual(refreshed.brief, "Свежая справка\n\nФакты редактора\nФакт редактора")
        self.assertEqual(json.loads(refreshed.feedback_json), {"research_refresh": "saved_article"})
        self.assertTrue(any("сохранённому тексту" in message[1] for message in self.telegram.messages))
        with patch.object(self.bot.article_loader, "load", side_effect=ArticleUnavailable("Страница недоступна")):
            with patch.object(self.workflow, "analyze", return_value="Повторная справка") as analyze:
                self.click("Обновить справку и проверить")
        analyze.assert_called_once_with(refreshed.release["source"], "Сохранённая страница")
        self.assertEqual(self.store.draft(2, 3).brief, "Повторная справка\n\nФакты редактора\nФакт редактора")

    def test_access_and_unmatched_reply(self):
        self.send("/search секретная тема", actor=43)
        self.assertEqual(self.search.queries, [])
        self.send("/search")
        token = self.telegram.button("Выбрать")
        self.click("", token=token, actor=43)
        self.assertEqual(self.telegram.answers[-1][1], "Доступ закрыт.")
        self.click("Выбрать")
        self.send("Это не ответ на приглашение", reply=9_999)
        self.assertEqual(self.store.event(2)["facts"], "")

    def test_next_search_prioritizes_candidates_not_yet_shown(self):
        hits = [Candidate(f"https://example.org/{index}", str(index)) for index in range(5)]
        first = self.store.new_batch(900, "topic", hits)
        self.assertEqual([event["id"] for event in self.store.latest(first)], [1, 2, 3])
        second = self.store.new_batch(901, "topic", hits)
        self.assertEqual([event["id"] for event in self.store.latest(second)], [4, 5, 1])

    def test_yandex_adapter_uses_link_and_title_from_search_response(self):
        payload = {"rawData": base64.b64encode(
            b"<response><results><doc><url>https://example.org/news</url>"
            b"<title>A <hlword>news</hlword> item</title><passages><passage>Short <hlword>news</hlword> summary.</passage></passages></doc></results></response>"
        ).decode()}
        with patch("editorial_assistant.collectors.yandex.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value = json.dumps(payload).encode()
            results = YandexSearch("test-key", "folder").collect("topic")
        self.assertEqual(results, [Candidate("https://example.org/news", "A news item", annotation="Short news summary.")])
        request = opener.return_value.open.call_args.args[0]
        self.assertIn("topic date:>=", json.loads(request.data)["query"]["queryText"])
