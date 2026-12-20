import re


SEEDREAM_RESOLUTIONS = ("1K", "1.5K", "2K")
SEEDREAM_ASPECT_RATIOS = (
    "1:1", "1:2", "2:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16",
    "16:9", "9:19.5", "19.5:9", "9:20", "20:9", "9:21", "21:9", "auto",
)


def validate_image_size(settings: dict, model: str = "") -> dict:
    if not isinstance(settings, dict) or settings.keys() - {"size", "resolution", "aspect_ratio"}:
        raise ValueError("Настройки изображения допускают size, resolution и aspect_ratio.")
    if not settings or any(not isinstance(value, str) for value in settings.values()):
        raise ValueError("Размер изображения должен быть задан строковыми значениями.")

    seedream = model.split(":", 1)[0] in {
        "bytedance-seed/seedream-5-5", "bytedance-seed/seedream-5-5-20261112",
    }
    if "size" in settings:
        if len(settings) != 1 or not re.fullmatch(r"[1-9][0-9]{0,5}x[1-9][0-9]{0,5}", settings["size"]):
            raise ValueError("Укажи size как ширинаxвысота, отдельно от resolution и aspect_ratio.")
        width, height = map(int, settings["size"].split("x"))
        if seedream and (not 921600 <= width * height <= 8294400 or not 1 / 16 <= width / height <= 16):
            raise ValueError("Seedream 5.5: размер должен содержать 921 600–8 294 400 пикселей, пропорции 1:16–16:1.")
    else:
        resolution = settings.get("resolution")
        if resolution is not None and (not re.fullmatch(r"(?:[1-9][0-9]*(?:\.[0-9]+)?K|[1-9][0-9]*)", resolution)
                                       or seedream and resolution not in SEEDREAM_RESOLUTIONS):
            raise ValueError(f"Неподдерживаемый уровень разрешения: {resolution}.")
        ratio = settings.get("aspect_ratio")
        if ratio is not None and (not re.fullmatch(r"(?:auto|[1-9][0-9]*(?:\.[0-9]+)?:[1-9][0-9]*(?:\.[0-9]+)?)", ratio)
                                  or seedream and ratio not in SEEDREAM_ASPECT_RATIOS):
            raise ValueError(f"Неподдерживаемое соотношение сторон: {ratio}.")
    return dict(settings)
