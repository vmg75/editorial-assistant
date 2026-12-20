import json
from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import patch

from editorial_assistant.configure import preview_prompt
from editorial_assistant.editorial.agents import EditorialAgents
from editorial_assistant.editorial.profile import load_guidance
from editorial_assistant.models.base import ModelError


class SequenceModels:
    def __init__(self, answers):
        self.answers = iter(answers)
        self.calls = []

    def complete(self, task, instruction, material):
        self.calls.append((task, instruction, material))
        return next(self.answers)


class ModelFormatTest(unittest.TestCase):
    def test_research_and_review_receive_current_editorial_date_on_each_call(self):
        models = SequenceModels(["Справка", '{"verdict":"PASS","notes":""}'])
        agents = EditorialAgents(models)
        with patch("editorial_assistant.editorial.agents.datetime") as clock:
            clock.now.side_effect = [datetime(2026, 12, 20, 23, 59), datetime(2026, 12, 21, 0, 1)]
            agents.research({"url": "https://example.org"}, "Дата публикации 04.12.2026")
            agents.review("Старая текущая дата 09.05.2026", {})
        self.assertIn("Europe/Moscow): 2026-12-20", models.calls[0][1])
        self.assertIn("Europe/Moscow): 2026-12-21", models.calls[1][1])
        self.assertIn("используй дату редакции", models.calls[1][1])
        self.assertIn("09.05.2026", models.calls[1][2])

    def test_preview_matches_the_writer_for_a_legacy_revision(self):
        root = Path(__file__).resolve().parents[1] / "examples"
        registry = json.loads((root / "channels-expanded.json").read_text(encoding="utf-8"))
        guidance = load_guidance(root / "editorial", registry)
        models = SequenceModels(['{"telegram_digest":{"content":"Текст"}}'])
        data = {
            "brief": "Материал источника\nИсходная страница\n\nДополнение редактора\n"
                     "Факт редактора\n\nСправка исследователя\nКороткая справка",
            "source_url": "https://example.org/article",
            "previous": {"telegram_digest": {"content": "Предыдущий текст"}},
            "comments": {"telegram_digest": "Сократить [ссылку](https://t.me/demo/3)\nи финал."},
        }
        preview = preview_prompt(guidance, "telegram_digest", "author", data)
        EditorialAgents(models, guidance).write(
            data["brief"], {"telegram_digest": ["content"]}, data["previous"], data["comments"],
            source_url=data["source_url"],
        )
        self.assertEqual(models.calls[0], ("text", preview["system"], preview["user"]))
        self.assertNotIn("Основной Telegram-канал", preview["system"])
        self.assertNotIn("t.me", preview["user"])
        self.assertNotIn("Исходная страница", preview["user"])
        self.assertEqual(json.loads(preview["user"])["brief"], "Короткая справка\n\nФакты редактора\nФакт редактора")
        self.assertEqual(json.loads(preview["user"])["comments"]["telegram_digest"], "Сократить ссылку\nи финал.")

    def test_markdown_json_and_review(self):
        models = SequenceModels(['```json\n{"telegram": {"content": "Текст"}}\n```',
                                 '```json\n{"verdict":"PASS","notes":""}\n```'])
        agents = EditorialAgents(models)
        self.assertEqual(agents.write("brief", {"telegram": ["content"]}, {}, {}),
                         {"telegram": {"content": "Текст"}})
        self.assertEqual(agents.review("brief", {}).verdict, "PASS")

    def test_retry_malformed_result_then_fail_closed(self):
        valid = json.dumps({"telegram": {"content": "Текст"}}, ensure_ascii=False)
        models = SequenceModels(['{"telegram":{"content":[]}}', valid])
        self.assertEqual(EditorialAgents(models).write("brief", {"telegram": ["content"]}, {}, {}),
                         {"telegram": {"content": "Текст"}})
        self.assertEqual(len(models.calls), 2)
        self.assertIn("Предыдущий ответ", models.calls[1][1])
        models = SequenceModels(['{}', '{}'])
        with self.assertRaises(ModelError):
            EditorialAgents(models).write("brief", {"telegram": ["content"]}, {}, {})
