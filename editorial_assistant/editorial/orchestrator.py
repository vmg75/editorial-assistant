import hashlib
import json
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..models.base import Illustration
from ..models.routing import Models
from ..validate import MATERIAL_FIELDS, validate_registry, validate_release, validate_release_header
from .agents import EditorialAgents, Review


@dataclass(frozen=True)
class Draft:
    release_json: str
    brief: str
    illustration: Illustration | None
    review: Review
    parent_revision: int | None
    feedback_json: str

    @property
    def release(self) -> dict:
        return json.loads(self.release_json)

    @property
    def fingerprint(self) -> str:
        package = {"release": self.release}
        if self.illustration is not None:
            package["image"] = hashlib.sha256(self.illustration.content).hexdigest()
        return hashlib.sha256(json.dumps(package, sort_keys=True).encode("utf-8")).hexdigest()


class Orchestrator:
    def __init__(self, models: Models, channels: dict, *, guidance=None):
        errors = validate_registry(channels)
        if errors:
            raise ValueError("\n".join(errors))
        self.models = models
        self.agents = EditorialAgents(models, guidance)
        self.image_guidance = (guidance or {}).get("image", "")
        self.preset_images = (guidance or {}).get("preset_image", {})
        self.preset_image_sizes = (guidance or {}).get("preset_image_size", {})
        self.channels = channels

    def analyze(self, source: dict, excerpt: str) -> str:
        if not excerpt.strip():
            raise ValueError("Для разбора новости нужен текст публикации.")
        return self.agents.research(source, excerpt)

    def prepare(self, release: dict, brief: str, *, with_image: bool = True) -> Draft:
        release = dict(release, revision=1, materials={})
        errors = validate_release_header(release)
        if errors:
            raise ValueError("\n".join(errors))
        preset_name = release.get("preset")
        if not isinstance(preset_name, str) or preset_name not in self.channels["presets"]:
            raise ValueError("Неизвестный набор площадок.")
        preset = self.channels["presets"][preset_name]
        return self._compose(release, brief, preset["channels"], {}, None, with_image)

    def revise(
        self,
        draft: Draft,
        *,
        text_comments: dict[str, str] | None = None,
        image_comment: str = "",
    ) -> Draft:
        release = draft.release
        comments = {channel: note.strip() for channel, note in (text_comments or {}).items()}
        image_comment = image_comment.strip()
        if set(comments) - release["materials"].keys():
            raise ValueError("Замечание относится к площадке вне черновика.")
        if any(not note for note in comments.values()) or not (comments or image_comment):
            raise ValueError("Укажи, что нужно поправить в тексте или иллюстрации.")
        release["revision"] += 1
        return self._compose(
            release, draft.brief, comments, comments, draft.illustration, bool(image_comment),
            image_comment=image_comment, prior_review=draft.review,
        )

    def replace_text(self, draft: Draft, channel: str, field: str, value: str) -> Draft:
        release = draft.release
        material = release["materials"].get(channel, {})
        if field not in material:
            raise ValueError("Это поле отсутствует в текущем выпуске.")
        parent = release["revision"]
        release["revision"] += 1
        material[field] = value
        errors = validate_release(release, self.channels)
        if errors:
            raise ValueError("\n".join(errors))
        return Draft(
            json.dumps(release, ensure_ascii=False, sort_keys=True), draft.brief, draft.illustration,
            self.agents.review(draft.brief, release["materials"], source_url=release["source"]["url"]), parent,
            json.dumps({"manual": {channel: {field: value}}}, ensure_ascii=False),
        )

    def refresh_brief(self, draft: Draft, brief: str, *, source_kind: str) -> Draft:
        if not brief.strip():
            raise ValueError("Исследователь вернул пустую справку.")
        release = draft.release
        parent = release["revision"]
        release["revision"] += 1
        review = self.agents.review(brief, release["materials"], source_url=release["source"]["url"])
        return Draft(
            json.dumps(release, ensure_ascii=False, sort_keys=True), brief, draft.illustration,
            review, parent, json.dumps({"research_refresh": source_kind}, ensure_ascii=False),
        )

    def _compose(
        self,
        release: dict,
        brief: str,
        targets: Iterable[str],
        comments: dict[str, str],
        illustration: Illustration | None,
        generate_image: bool,
        *,
        image_comment: str = "",
        prior_review: Review | None = None,
    ) -> Draft:
        formats = {
            channel: MATERIAL_FIELDS[self.channels["channels"][channel]["type"]]
            for channel in targets
        }
        previous = {key: release["materials"][key] for key in comments}
        source_url = release["source"]["url"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            text_job = (
                executor.submit(self.agents.write, brief, formats, previous, comments, source_url=source_url)
                if formats else None
            )
            image_job = None
            if generate_image:
                prompt = "Подготовь редакционную иллюстрацию к новостной справке.\n" + brief
                image_guidance = self.preset_images.get(release["preset"], self.image_guidance)
                if image_guidance:
                    prompt = image_guidance + "\n\n" + prompt
                if image_comment:
                    prompt += "\nЗамечание редактора к иллюстрации: " + image_comment
                sizing = self.preset_image_sizes.get(release["preset"], {})
                image_job = executor.submit(self.models.illustrate, prompt, illustration, sizing=sizing)
            if text_job is not None:
                release["materials"].update(text_job.result())
            if image_job is not None:
                illustration = image_job.result()
        errors = validate_release(release, self.channels)
        if errors:
            raise ValueError("\n".join(errors))
        review = (
            self.agents.review(brief, release["materials"], source_url=source_url)
            if formats or prior_review is None else prior_review
        )
        return Draft(
            release_json=json.dumps(release, ensure_ascii=False, sort_keys=True),
            brief=brief,
            illustration=illustration,
            review=review,
            parent_revision=release["revision"] - 1 if release["revision"] > 1 else None,
            feedback_json=json.dumps(
                {"text": comments, "image": image_comment}, ensure_ascii=False, sort_keys=True
            ),
        )
