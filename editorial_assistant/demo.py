"""Offline, isolated demonstration of the editorial bot workflow."""
import argparse
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .collectors.base import Candidate
from .editorial.orchestrator import Orchestrator
from .editorial.store import EditorialStore
from .models.base import Illustration
from .models.routing import ModelChoice, Models
from .telegram.bot import EditorBot

ROOT = Path(__file__).resolve().parent.parent
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg==")


class DemoModels:
    def complete(self, model, instruction, material):
        data = json.loads(material)
        if instruction.startswith("Ты исследователь"):
            return "Демонстрационная справка. " + str(data.get("excerpt", "Учебная ситуация об этикете."))
        if "formats" in data:
            return json.dumps({channel: {field: ("demo" if field == "slug" else
                               "Учебный выпуск. Обсудите ожидания заранее и учитывайте обстоятельства других участников.")
                               for field in fields} for channel, fields in data["formats"].items()}, ensure_ascii=False)
        return json.dumps({"verdict": "PASS", "notes": "Учебная проверка"}, ensure_ascii=False)

    def illustrate(self, model, prompt, reference=None, *, sizing=None):
        return Illustration(PNG)


class DemoTransport:
    def __init__(self):
        self.buttons = []
        self.message_id = 0
        self.reply_id = None

    def message(self, chat, text, keyboard=None, *, reply=False):
        self.message_id += 1
        print("\nБот:", text)
        if reply:
            self.reply_id = self.message_id
        if keyboard:
            first = len(self.buttons) + 1
            self.buttons.extend(button for row in keyboard for button in row)
            for index, button in enumerate(self.buttons[first - 1:], first):
                print(f"  {index}. {button['text']}")
        return self.message_id

    def document(self, *args):
        print("[Учебная иллюстрация]")

    def photo(self, *args, **kwargs):
        print("[Учебная доставка имитирована]")
        return 1

    def rich_post(self, *args, **kwargs):
        return self.photo(*args, **kwargs)

    def answer(self, *args):
        pass

    def typing(self, *args):
        pass


class DemoLoader:
    def __init__(self, items):
        self.items = {item["url"]: item["text"] for item in items}

    def load(self, url):
        return self.items[url]


class ImmediateExecutor:
    def submit(self, function, *args):
        function(*args)

    def shutdown(self):
        pass


def run():
    parser = argparse.ArgumentParser(description="Демонстрация редакционного помощника без сети")
    parser.add_argument("--data", type=Path, default=ROOT / "examples/demo-news.json")
    args = parser.parse_args()
    items = json.loads(args.data.read_text(encoding="utf-8"))
    if not isinstance(items, list) or not items:
        raise ValueError("Демонстрационная подборка пуста.")
    candidates = [Candidate(item["url"], item["title"], annotation=item["annotation"]) for item in items]
    channels = {"channels": {"telegram_main": {"type": "telegram", "label": "Учебный Telegram",
                                                   "destination": {"chat_id": -123}}},
                "presets": {"telegram": {"label": "Учебный Telegram", "channels": ["telegram_main"]}}}
    provider = DemoModels()
    choices = {name: ModelChoice("demo", "saved") for name in ("analysis", "text", "image")}
    models = Models(choices, {"demo": provider}, {"demo": provider})
    with TemporaryDirectory(prefix="editorial-demo-") as directory:
        store = EditorialStore(Path(directory) / "demo.sqlite3")
        transport = DemoTransport()
        bot = EditorBot(transport, store, Orchestrator(models, channels), {}, [1], "демо",
                        article_loader=DemoLoader(items))
        bot.executor.shutdown()
        bot.executor = ImmediateExecutor()
        batch = store.new_batch(1, "Учебная подборка", candidates)
        print("ДЕМОНСТРАЦИЯ. Вымышленные события, учебные тексты и локальная публикация.")
        bot._cards(1, batch)
        update = 1
        try:
            while True:
                value = input("\nНомер кнопки, /latest, /drafts, текст ответа или /exit: ").strip()
                if value == "/exit":
                    break
                update += 1
                if value.isdecimal() and 1 <= int(value) <= len(transport.buttons):
                    token = transport.buttons[int(value) - 1]["callback_data"]
                    transport.buttons = []
                    bot.handle({"update_id": update, "callback_query": {"id": str(update), "data": token,
                                "from": {"id": 1}, "message": {"chat": {"id": 1, "type": "private"}}}})
                else:
                    reply = transport.reply_id
                    transport.reply_id = None
                    bot.handle({"update_id": update, "message": {"chat": {"id": 1, "type": "private"},
                                "from": {"id": 1}, "text": value, "reply_to_message": {"message_id": reply}}})
        except EOFError:
            pass
        finally:
            bot.close()


if __name__ == "__main__":
    run()

class TelegramDemoTransport:
    """Use the editor's private chat while simulating outbound publication."""
    def __init__(self, telegram):
        self.telegram = telegram

    def message(self, chat, text, keyboard=None, *, reply=False):
        if keyboard:
            keyboard = [[{**button, "callback_data": "demo:" + button["callback_data"]}
                         for button in row] for row in keyboard]
        return self.telegram.message(chat, "🧪 ДЕМО\n" + text, keyboard, reply=reply)

    def document(self, *args, **kwargs):
        return self.telegram.document(*args, **kwargs)

    def answer(self, *args, **kwargs):
        return self.telegram.answer(*args, **kwargs)

    def typing(self, *args, **kwargs):
        return self.telegram.typing(*args, **kwargs)

    def photo(self, *args, **kwargs):
        return 1

    def rich_post(self, *args, **kwargs):
        return 1


class TelegramDemoSession:
    def __init__(self, telegram, editor):
        self.directory = TemporaryDirectory(prefix="editorial-telegram-demo-")
        items = json.loads((ROOT / "examples/demo-news.json").read_text(encoding="utf-8"))
        store = EditorialStore(Path(self.directory.name) / "demo.sqlite3")
        channels = {"channels": {"telegram_main": {"type": "telegram", "label": "Учебный Telegram",
                                                       "destination": {"chat_id": -123}}},
                    "presets": {"telegram": {"label": "Учебный Telegram", "channels": ["telegram_main"]}}}
        provider = DemoModels()
        choices = {name: ModelChoice("demo", "saved") for name in ("analysis", "text", "image")}
        models = Models(choices, {"demo": provider}, {"demo": provider})
        self.bot = EditorBot(TelegramDemoTransport(telegram), store, Orchestrator(models, channels), {},
                             [editor], "демо", article_loader=DemoLoader(items))
        self.editor = editor
        self.candidates = [Candidate(item["url"], item["title"], annotation=item["annotation"]) for item in items]

    def start(self, request_id):
        self.bot.telegram.message(self.editor, "Учебная подборка из вымышленных событий. Тексты и иллюстрация подготовлены заранее. Публикация имитируется. Выход — /demo_exit.")
        batch = self.bot.store.new_batch(request_id, "Учебная подборка", self.candidates)
        self.bot._cards(self.editor, batch)

    def handle(self, update):
        callback = update.get("callback_query")
        if callback:
            callback = dict(callback, data=callback["data"][5:])
            update = dict(update, callback_query=callback)
        self.bot.handle(update)

    def close(self):
        self.bot.close()
        self.directory.cleanup()
