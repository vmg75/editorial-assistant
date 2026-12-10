import json
import unittest

from editorial_assistant.editorial.agents import EditorialAgents
from editorial_assistant.models.base import ModelError


class SequenceModels:
    def __init__(self, answers):
        self.answers = iter(answers)
        self.calls = []

    def complete(self, task, instruction, material):
        self.calls.append((task, instruction, material))
        return next(self.answers)


class ModelFormatTest(unittest.TestCase):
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
