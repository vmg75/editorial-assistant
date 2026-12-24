import base64
import json
import unittest
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from editorial_assistant.collectors.base import Candidate, collect_candidates
from editorial_assistant.collectors.manual import ManualCollector
from editorial_assistant.collectors.playwright_pages import PageUnavailable, PlaywrightPageLoader
from editorial_assistant.configure import load_models
from editorial_assistant.editorial.orchestrator import Orchestrator
from editorial_assistant.editorial.profile import load_guidance
from editorial_assistant.models.base import Illustration, ModelError
from editorial_assistant.models.codex import Codex
from editorial_assistant.models.image_size import validate_image_size
from editorial_assistant.models.openrouter import OpenRouter
from editorial_assistant.models.routing import ModelChoice, Models


ROOT = Path(__file__).resolve().parents[1]
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg=="
)


class RecordedAnalysis:
    def __init__(self):
        self.calls = []

    def complete(self, model, instruction, material):
        self.calls.append((model, instruction, json.loads(material)))
        if instruction.startswith("Ты исследователь"):
            return "Факты для подготовки выпуска."
        return '{"verdict":"PASS","notes":""}'


class RecordedWriter:
    def __init__(self):
        self.requests = []
        self.concurrency = None

    def complete(self, model, instruction, material):
        if self.concurrency:
            self.concurrency.wait(timeout=3)
        request = json.loads(material)
        self.requests.append((model, request))
        return json.dumps(
            {
                channel: {
                    field: "primer" if field == "slug" else request.get("comments", {}).get(channel, "Текст")
                    for field in fields
                }
                for channel, fields in request["formats"].items()
            }
        )


class RecordedIllustrator:
    def __init__(self):
        self.requests = []
        self.concurrency = None

    def illustrate(self, model, prompt, reference=None, *, sizing=None):
        if self.concurrency:
            self.concurrency.wait(timeout=3)
        self.requests.append((model, prompt, reference, sizing))
        return Illustration(PNG)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.analyzer = RecordedAnalysis()
        self.writer = RecordedWriter()
        self.illustrator = RecordedIllustrator()
        self.routes = {
            "analysis": ModelChoice("source", "brief-model"),
            "text": ModelChoice("author", "text-model"),
            "image": ModelChoice("artist", "image-model"),
        }
        models = Models(
            self.routes, {"source": self.analyzer, "author": self.writer}, {"artist": self.illustrator}
        )
        self.registry = json.loads((ROOT / "examples/channels-expanded.json").read_text(encoding="utf-8"))
        self.example = json.loads((ROOT / "examples/telegram-and-site.json").read_text(encoding="utf-8"))
        self.workflow = Orchestrator(models, self.registry)

    def test_roles_run_in_parallel_then_review(self):
        self.writer.concurrency = self.illustrator.concurrency = Barrier(2)
        brief = self.workflow.analyze(self.example["source"], "Содержание проверенной статьи.")
        result = self.workflow.prepare(self.example, brief)
        self.assertEqual(result.review.verdict, "PASS")
        self.assertEqual([call[0] for call in self.analyzer.calls], ["brief-model", "brief-model"])
        self.assertIn("excerpt", self.analyzer.calls[0][2])
        self.assertEqual(self.analyzer.calls[1][2]["materials"], result.release["materials"])
        self.assertEqual(self.writer.requests[0][0], "text-model")
        self.assertEqual(self.illustrator.requests[0][0], "image-model")

    def test_channel_voice_and_preset_image_are_kept_separate(self):
        registry = json.loads((ROOT / "examples/channels-expanded.json").read_text(encoding="utf-8"))
        guidance = load_guidance(ROOT / "examples/editorial", registry)
        models = Models(
            self.routes, {"source": self.analyzer, "author": self.writer}, {"artist": self.illustrator}
        )
        workflow = Orchestrator(models, registry, guidance=guidance)
        with patch.object(self.writer, "complete", wraps=self.writer.complete) as writing:
            workflow.prepare(self.example, "Справка")
        instruction = writing.call_args.args[1]
        self.assertIn("Основной Telegram-канал", instruction)
        self.assertIn("Дай заголовок по ситуации", instruction)
        self.assertNotIn("Главный жест или предмет", instruction)
        self.assertIn("Дай заголовок по ситуации", self.analyzer.calls[-1][1])
        self.assertIn("сцена сохранила смысл при обрезке", self.illustrator.requests[-1][1])
        workflow.prepare(dict(self.example, preset="telegram"), "Справка")
        self.assertIn("Главный жест или предмет", self.illustrator.requests[-1][1])
        self.assertEqual(self.illustrator.requests[-1][3], {"size": "1080x1350"})
        self.assertEqual(guidance["channel_image_size"]["website"], {"resolution": "2K", "aspect_ratio": "16:9"})
        self.assertEqual(guidance["preset_image_size"]["telegram_and_site"], {"size": "1080x1350"})
        self.assertEqual(guidance["channel_image_size"]["telegram_digest"], {"size": "1080x1350"})
        self.assertIn("Начинай с конкретной ситуации", guidance["format_voice"]["telegram"])
        self.assertEqual(guidance["channel_voice"]["telegram_digest"], "")

    def test_text_feedback_preserves_other_channels_and_image(self):
        original = self.workflow.prepare(self.example, "Справка")
        revised = self.workflow.revise(
            original, text_comments={"telegram_main": "Сократить вступление."}
        )
        self.assertEqual(revised.parent_revision, 1)
        self.assertEqual(revised.release["revision"], 2)
        self.assertEqual(revised.release["materials"]["telegram_main"]["content"], "Сократить вступление.")
        self.assertEqual(revised.release["materials"]["website"], original.release["materials"]["website"])
        self.assertEqual(original.release["materials"]["telegram_main"]["content"], "Текст")
        self.assertIs(revised.illustration, original.illustration)
        self.assertEqual(len(self.illustrator.requests), 1)
        self.assertNotEqual(revised.fingerprint, original.fingerprint)

    def test_image_feedback_does_not_call_text_models(self):
        original = self.workflow.prepare(self.example, "Справка")
        revised = self.workflow.revise(original, image_comment="Поменять ракурс.")
        self.assertEqual(original.release["materials"], revised.release["materials"])
        self.assertEqual(self.illustrator.requests[1][2], original.illustration)
        self.assertIn("Поменять ракурс.", self.illustrator.requests[1][1])
        self.assertEqual(len(self.analyzer.calls), 1)
        self.assertEqual(len(self.writer.requests), 1)
        self.assertNotEqual(revised.fingerprint, original.fingerprint)

    def test_malformed_output_fails_before_final_review(self):
        with patch.object(self.writer, "complete", return_value='{"telegram_main":{"wrong":"x"}}'):
            with self.assertRaises(ModelError):
                self.workflow.prepare(self.example, "Справка", with_image=False)
        self.assertEqual(self.analyzer.calls, [])

    def test_unknown_feedback_target_is_rejected(self):
        original = self.workflow.prepare(self.example, "Справка", with_image=False)
        with self.assertRaises(ValueError):
            self.workflow.revise(original, text_comments={"other": "Правка"})

    def test_both_feedback_branches_use_the_same_parent(self):
        original = self.workflow.prepare(self.example, "Справка")
        self.writer.concurrency = self.illustrator.concurrency = Barrier(2)
        revised = self.workflow.revise(
            original, text_comments={"website": "Исправить тон."}, image_comment="Убрать детали."
        )
        self.assertEqual(revised.parent_revision, 1)
        self.assertEqual(revised.release["revision"], 2)
        self.assertEqual(revised.release["materials"]["website"]["body"], "Исправить тон.")
        self.assertEqual(self.illustrator.requests[1][2], original.illustration)
        self.assertEqual(json.loads(revised.feedback_json)["image"], "Убрать детали.")

    def test_invalid_source_is_rejected_before_model_calls(self):
        with self.assertRaises(ValueError):
            self.workflow.prepare(dict(self.example, source={}), "Справка")
        self.assertEqual(self.analyzer.calls, [])
        self.assertEqual(self.writer.requests, [])
        self.assertEqual(self.illustrator.requests, [])


class AdapterTest(unittest.TestCase):
    def test_collectors_are_replaceable_and_deduplicated_without_model(self):
        class SearchFixture:
            def collect(self, query):
                return [Candidate("https://EXAMPLE.org:443/a?id=3&utm_source=search#card", query)]

        reader = ManualCollector([Candidate("https://example.org/a?id=3", "Ручной источник")])
        registered = {"search": SearchFixture(), "manual": reader}
        self.assertEqual(
            collect_candidates(registered, ["search", "manual"], "Поиск"),
            [Candidate("https://EXAMPLE.org:443/a?id=3&utm_source=search#card", "Поиск")],
        )
        self.assertEqual(collect_candidates(registered, ["manual"], ""), list(reader.candidates))

    def test_browser_rejects_unconfigured_origin_and_port_before_loading(self):
        loader = PlaywrightPageLoader({"https://reader.example.org"}, "article")
        for url in ("https://example.org", "https://reader.example.org:8443", "http://reader.example.org"):
            with self.subTest(url=url), self.assertRaisesRegex(PageUnavailable, "не настроен"):
                loader.load(url)

    def test_openrouter_sends_reference_and_reads_inline_bytes(self):
        response = {"data": [{"b64_json": base64.b64encode(PNG).decode()}]}
        adapter = OpenRouter()
        with patch.object(adapter, "_post", return_value=response) as post:
            result = adapter.illustrate("bytedance-seed/seedream-5-5", "Правка", Illustration(PNG),
                                         sizing={"size": "1080x1350"})
        endpoint, payload = post.call_args.args
        self.assertEqual(endpoint, "https://openrouter.ai/api/v1/images")
        self.assertEqual(payload["model"], "bytedance-seed/seedream-5-5")
        self.assertEqual(payload["size"], "1080x1350")
        self.assertNotIn("resolution", payload)
        self.assertTrue(payload["input_references"][0]["image_url"]["url"].startswith("data:image/png;"))
        self.assertEqual(result.content, PNG)
        with self.assertRaises(ModelError):
            Illustration(b"GIF89a")

    def test_seedream_image_size_validation(self):
        model = "bytedance-seed/seedream-5-5"
        self.assertEqual(validate_image_size({"size": "3840x2160"}, model), {"size": "3840x2160"})
        self.assertEqual(validate_image_size({"resolution": "1.5K", "aspect_ratio": "4:5"}, model),
                         {"resolution": "1.5K", "aspect_ratio": "4:5"})
        for settings in ({"size": "512x512"}, {"size": "4000x4000"}, {"size": "1080x1350", "resolution": "2K"},
                         {"resolution": "4K"}, {"aspect_ratio": "1:8"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                validate_image_size(settings, model)

    def test_codex_receives_model_and_prompt_without_shell(self):
        def run(argv, **kwargs):
            self.assertEqual(argv[argv.index("-m") + 1], "test-codex")
            self.assertIn("--ignore-user-config", argv)
            self.assertIn("shell_tool", argv)
            self.assertEqual(argv[-1], "-")
            self.assertIn("Разбери новость", kwargs["input"])
            self.assertNotIn("shell", kwargs)
            Path(argv[argv.index("-o") + 1]).write_text("Ответ", encoding="utf-8")

        with patch("editorial_assistant.models.codex.subprocess.run", side_effect=run):
            self.assertEqual(Codex().complete("test-codex", "Разбери новость", "Данные"), "Ответ")

    def test_config_has_independent_profiles(self):
        models = load_models(ROOT / "examples/models.json")
        self.assertEqual(models.choices["analysis"].provider, "openrouter")
        self.assertEqual(models.choices["text"].provider, "codex")
        self.assertIn("openai", models.text_providers)
        self.assertEqual(models.choices["image"].provider, "openrouter")


if __name__ == "__main__":
    unittest.main()
