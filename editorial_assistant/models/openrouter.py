import base64
import binascii

from .api import ChatAPI
from .base import Illustration, ModelError
from .image_size import validate_image_size


class OpenRouter(ChatAPI):
    def __init__(self):
        super().__init__("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY")

    def illustrate(
        self, model: str, prompt: str, reference: Illustration | None = None, *,
        sizing: dict | None = None,
    ) -> Illustration:
        payload = {"model": model, "prompt": prompt}
        if sizing:
            payload.update(validate_image_size(sizing, model))
        if reference is not None:
            encoded = base64.b64encode(reference.content).decode("ascii")
            payload["input_references"] = [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{reference.media_type};base64,{encoded}"},
                }
            ]
        result = self._post("https://openrouter.ai/api/v1/images", payload, response_limit=24_000_000)
        try:
            image = result["data"][0]
            content = base64.b64decode(image["b64_json"], validate=True)
            media_type = image.get("media_type")
        except (KeyError, TypeError, IndexError, binascii.Error):
            raise ModelError("OpenRouter не вернул изображение в формате base64.") from None
        return Illustration(content, media_type)
