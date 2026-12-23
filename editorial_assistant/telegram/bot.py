from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import logging
from threading import Event, Lock, Thread

from ..collectors.base import Candidate, article_key, collect_candidates
from ..collectors.article import ArticleLoader, ArticleUnavailable
from ..collectors.yandex import SearchError
from ..editorial.agents import split_legacy_brief
from ..editorial.delivery import Publisher
from ..editorial.news import NEWS_LABELS, describe_card
from ..editorial.schedule import DEFAULT_SEARCH_LIMIT, MODES, parse_search_limit, parse_times
from ..editorial.store import StaleAction
from ..models.base import ModelError
from .api import TelegramError


LOGGER = logging.getLogger(__name__)
FIELD_LABELS = {"title": "Заголовок", "slug": "Адрес", "summary": "Анонс", "body": "Статья", "content": "Пост"}
HELP = (
    "Редакционный помощник\n\n"
    "/news [тема] — найти резонансные зарубежные новости\n"
    "/search [тема] — поиск отдельных публикаций\n"
    "/experts [тема] — посты экспертов\n"
    "/popular [тема] — резонансные события\n"
    "/add https://… — добавить ссылку вручную\n"
    "/latest — открыть текущую подборку\n"
    "/drafts — черновики, версии и согласованные выпуски\n"
    "/draft номер [версия] — открыть конкретный выпуск\n"
    "/schedule — настроить автоматический сбор\n"
    "/demo — учебная демонстрация\n"
    "/cancel — отменить ввод замечания или текста"
)


class EditorBot:
    def __init__(self, telegram, store, workflow, collectors, editors, default_query, *, international_news=None,
                 article_loader=None, alternative_sources=None, publisher=None, schedule=None):
        self.telegram = telegram
        self.store = store
        self.workflow = workflow
        self.collectors = collectors
        self.editors = frozenset(editors)
        self.default_query = default_query
        self.international_news = international_news
        self.article_loader = article_loader or ArticleLoader()
        self.alternative_sources = alternative_sources
        self.publisher = publisher or Publisher(telegram, store)
        self.schedule = schedule
        self.schedule_issue = None
        self.demo_sessions = {}
        self.executor = ThreadPoolExecutor(max_workers=2)
        self.running = set()
        self.lock = Lock()

    def close(self):
        self.executor.shutdown()
        for session in self.demo_sessions.values():
            session.close()

    def handle(self, update):
        callback = update.get("callback_query")
        message = callback.get("message", {}) if callback else update.get("message", {})
        actor = (callback or message).get("from", {}).get("id")
        chat = message.get("chat", {})
        if actor not in self.editors or chat.get("type") != "private" or chat.get("id") != actor:
            if callback:
                self.telegram.answer(callback["id"], "Доступ закрыт.")
            return
        text = message.get("text", "").strip()
        command = text.split(" ", 1)[0].split("@", 1)[0]
        if not callback and command == "/demo":
            from ..demo import TelegramDemoSession
            if actor not in self.demo_sessions:
                self.demo_sessions[actor] = TelegramDemoSession(self.telegram, actor)
            self.demo_sessions[actor].start(update["update_id"])
            return
        if not callback and command == "/demo_exit":
            session = self.demo_sessions.pop(actor, None)
            if session:
                session.close()
            self.telegram.message(actor, "Демонстрация завершена. Открыт рабочий режим.")
            return
        if callback and (callback.get("data") or "").startswith("demo:"):
            session = self.demo_sessions.get(actor)
            if session:
                session.handle(update)
            else:
                self.telegram.answer(callback["id"], "Демонстрация завершена. Открой /demo.")
            return
        if callback and actor in self.demo_sessions:
            self.telegram.answer(callback["id"], "Рабочие кнопки доступны после /demo_exit.")
            return
        if not callback and actor in self.demo_sessions:
            if command.startswith("/") and command not in {"/latest", "/drafts", "/draft", "/cancel"}:
                self.telegram.message(actor, "Для выхода из демонстрации отправь /demo_exit.")
            else:
                self.demo_sessions[actor].handle(update)
            return
        try:
            if callback:
                self.telegram.answer(callback["id"])
                action = self.store.action(actor, callback.get("data") or "")
                if action is None:
                    raise StaleAction("Кнопка недоступна. Открой /start.")
                self._action(actor, action, update["update_id"])
            elif message.get("text"):
                self._message(actor, message, update["update_id"])
        except (SearchError, ValueError, ModelError) as error:
            self.telegram.message(actor, str(error))

    def _message(self, editor, message, request_id):
        text = message["text"].strip()
        command, _, argument = text.partition(" ")
        command = command.split("@", 1)[0]
        argument = argument.strip()
        if command in {"/start", "/help"}:
            self._menu(editor)
        elif command == "/search":
            self._start_search(editor, argument or self.default_query, request_id)
        elif command in {"/news", "/experts", "/popular"}:
            self._start_news(editor, argument or self.default_query, command[1:], request_id)
        elif command == "/add":
            if not article_key(argument) or any(char.isspace() for char in argument):
                raise ValueError("Пришли одну полную ссылку командой /add.")
            batch = self.store.new_batch(request_id, "Ручной источник", [Candidate(argument)])
            self._cards(editor, batch)
        elif command == "/latest":
            self._cards(editor)
        elif command == "/drafts":
            self._drafts(editor)
        elif command == "/schedule":
            if argument.startswith("limit "):
                self._schedule_change(editor, max_search_requests=parse_search_limit(argument[6:].strip()))
            elif argument:
                self._schedule_change(editor, times=parse_times(argument))
            else:
                self._schedule_menu(editor)
        elif command == "/draft":
            parts = argument.split()
            if len(parts) not in {1, 2} or any(not part.isascii() or not part.isdecimal()
                                               or len(part) > 18 for part in parts):
                raise ValueError("Укажи номер выпуска и, при необходимости, версию. Например, /draft 5 2.")
            event_id, *versions = map(int, parts)
            self._preview(editor, self.store.event(event_id), versions[0] if versions else None)
        elif command == "/cancel":
            self.store.clear_reply(editor)
            self.telegram.message(editor, "Ввод отменён.")
        else:
            reply_to = message.get("reply_to_message", {}).get("message_id")
            pending = self.store.reply(editor, reply_to)
            if pending is None:
                self.telegram.message(editor, "Для правки ответь на приглашение бота. Доступные действия — /help.")
                return
            self._receive_reply(editor, reply_to, pending, text)

    def _menu(self, editor):
        options = [
            ("Запустить поиск", {"kind": "search"}), ("Подборка", {"kind": "latest"}),
            ("Черновики", {"kind": "drafts"}),
        ]
        if self.international_news:
            options.insert(0, ("Найти резонансные новости", {"kind": "news"}))
        if self.schedule:
            options.append(("Расписание сбора", {"kind": "schedule"}))
        self._send(editor, HELP, options)

    def _send(self, editor, text, options=()):
        keyboard = self.store.buttons(editor, options) if options else None
        chunks = self._message_parts(text)
        for part in chunks[:-1]:
            self.telegram.message(editor, part)
        self.telegram.message(editor, chunks[-1], keyboard)

    @staticmethod
    def _message_parts(text):
        chunks = []
        current = ""
        for line in text.splitlines():
            for start in range(0, max(1, len(line)), 3000):
                part = line[start:start + 3000]
                if len(current) + len(part) + 1 > 3000:
                    chunks.append(current)
                    current = ""
                current = current + "\n" + part if current else part
        return [*chunks, current]

    def _start_search(self, editor, query, request_id):
        if len(query) > 330:
            raise ValueError("Сократи поисковый запрос до 330 символов.")

        limit = self.schedule.load().max_search_requests if self.schedule else DEFAULT_SEARCH_LIMIT
        if not limit:
            raise SearchError("Поиск отключён лимитом 0. Измени лимит через /schedule.")
        enabled = tuple(self.collectors)[:limit]

        def run():
            prior = self.store.query("SELECT id FROM batches WHERE request_id=?", (request_id,))
            foreign_only = enabled == ("google",)
            batch = prior[0]["id"] if prior else self.store.new_batch(
                request_id, query, collect_candidates(self.collectors, enabled, query),
                foreign_only=foreign_only,
            )
            self._cards(editor, batch)

        notice = "Google: ищу зарубежные материалы." if enabled == ("google",) else (
            "Яндекс: ищу материалы." if enabled == ("yandex",) else "Ищу материалы.")
        self._background(editor, "search", notice + " Результат появится в этом чате.", run)

    def _start_news(self, editor, topic, mode, request_id):
        if not self.international_news:
            raise SearchError("Международный поиск не настроен.")
        if len(topic) > 330:
            raise ValueError("Сократи тему до 330 символов.")

        def run():
            batch = self._collect_news(editor, topic, mode, request_id)
            self._cards(editor, batch)

        self._background(editor, "search", f"{NEWS_LABELS[mode]}. Ищу события, проверяю источники и архив редакции.", run)

    def _collect_news(self, editor, topic, mode, request_id):
        prior = self.store.query("SELECT id FROM batches WHERE request_id=?", (request_id,))
        if prior:
            return prior[0]["id"]
        limit = self.schedule.load().max_search_requests if self.schedule else DEFAULT_SEARCH_LIMIT
        result = self.international_news.collect(topic, mode, self.store.news_archive(), max_search_requests=limit)
        batch = self.store.new_batch(request_id, topic, result.cards, international=True, news_report=result.report)
        for notice in result.notices:
            self._send(editor, notice if result.report else notice[:1000])
        return batch

    def _schedule_recipient(self, settings):
        if settings.recipient_id in self.editors:
            return settings.recipient_id
        if settings.recipient_id is None and len(self.editors) == 1:
            return next(iter(self.editors))
        return None

    def _schedule_menu(self, editor):
        if self.schedule is None:
            raise ValueError("Расписание не настроено.")
        settings = self.schedule.load()
        recipient = self._schedule_recipient(settings)
        lines = ["Автоматический сбор новостей", f"Состояние: {'включён' if settings.enabled else 'на паузе'}",
                 f"Каждый день: {', '.join(settings.times)} ({settings.timezone})",
                 f"Режим: {MODES[settings.mode]}", f"Тема: {settings.query or self.default_query}",
                 f"Лимит запросов за сбор: {settings.max_search_requests}",
                 f"Получатель: {'ты' if recipient == editor else recipient or 'не выбран'}"]
        last = self.store.last_scheduled_run()
        if last:
            states = {"running": "идёт сбор", "completed": "завершён", "failed": "ошибка", "interrupted": "прерван"}
            lines.append(f"Последний запуск: {last['slot']} — {states.get(last['state'], last['state'])}")
            if last["error"]:
                lines.append(last["error"])
        options = [("Приостановить", {"kind": "schedule_disable"})] if settings.enabled else [
            ("Включить сбор", {"kind": "schedule_enable"})]
        options += [("Изменить время", {"kind": "schedule_times"}),
                    ("Изменить тему", {"kind": "schedule_topic"}),
                    ("Изменить лимит запросов", {"kind": "schedule_limit"})]
        options += [(f"Режим: {label}", {"kind": "schedule_mode", "mode": mode})
                    for mode, label in MODES.items() if mode != settings.mode]
        self._send(editor, "\n".join(lines), options)

    def _schedule_change(self, editor, **changes):
        if self.schedule is None:
            raise ValueError("Расписание не настроено.")
        self.schedule.update(**changes)
        self._schedule_menu(editor)

    def recover_schedule(self):
        for row in self.store.interrupt_scheduled_runs():
            if row["recipient_id"] in self.editors:
                self._report(row["recipient_id"], f"Автосбор {row['slot']} прерван перезапуском службы. "
                             "Проверь /latest; при необходимости запусти поиск вручную.")

    def tick_schedule(self, now=None):
        if not self.schedule or not self.international_news:
            return
        try:
            settings = self.schedule.load()
            if not settings.enabled:
                return
            editor = self._schedule_recipient(settings)
            if editor is None:
                raise ValueError("Получатель автоматического сбора не входит в список редакторов.")
            slot = settings.due(now or datetime.now(timezone.utc))
            self.schedule_issue = None
        except ValueError as error:
            if str(error) != self.schedule_issue:
                LOGGER.warning("Расписание: %s", error)
                self.schedule_issue = str(error)
            return
        if slot is None:
            return
        slot_key = slot.isoformat(timespec="minutes")
        topic = settings.query or self.default_query
        with self.lock:
            if "search" in self.running:
                return
            run_id = self.store.claim_scheduled_run(slot_key, editor, settings.mode, topic)
            if run_id is None:
                return
            self.running.add("search")

        def run():
            batch = None
            try:
                self.telegram.message(editor, f"Автоматический сбор {slot.strftime('%d.%m %H:%M')} · {MODES[settings.mode]}")
                batch = self._collect_news(editor, topic, settings.mode, -run_id)
                self._cards(editor, batch)
            except Exception as error:
                rows = self.store.query("SELECT id FROM batches WHERE request_id=?", (-run_id,))
                batch = rows[0]["id"] if rows else batch
                detail = str(error) if isinstance(error, (SearchError, ModelError, TelegramError, ValueError)) else "Сбой сбора."
                self.store.finish_scheduled_run(run_id, "failed", batch, detail)
                self._report(editor, f"Автосбор {slot.strftime('%d.%m %H:%M')} не завершён: {detail}. Проверь /latest.")
            else:
                self.store.finish_scheduled_run(run_id, "completed", batch)

        try:
            self.executor.submit(self._run, editor, "search", run)
        except Exception:
            with self.lock:
                self.running.discard("search")
            self.store.finish_scheduled_run(run_id, "failed", error="Не удалось запустить фоновую задачу.")

    def _background(self, editor, key, notice, action):
        with self.lock:
            if key in self.running:
                self.telegram.message(editor, "Эта операция уже выполняется.")
                return False
            self.running.add(key)
        try:
            self.telegram.message(editor, notice)
            self.executor.submit(self._run, editor, key, action)
        except BaseException:
            with self.lock:
                self.running.remove(key)
            raise
        return True

    def _run(self, editor, key, action):
        stopped = Event()
        def show_typing():
            while not stopped.is_set():
                try:
                    self.telegram.typing(editor)
                except (TelegramError, OSError):
                    LOGGER.warning("Не удалось показать индикатор работы.")
                if stopped.wait(4):
                    break
        indicator = Thread(target=show_typing, daemon=True)
        indicator.start()
        try:
            action()
        except TelegramError as error:
            LOGGER.warning("Не удалось отправить результат в Telegram (%s).", error.status)
        except (SearchError, ModelError, ValueError) as error:
            self._report(editor, str(error))
        except Exception:
            LOGGER.error("Сбой фоновой редакционной операции.")
            self._report(editor, "Операция не завершилась. Открой /latest или /drafts и повтори действие.")
        finally:
            stopped.set()
            indicator.join(timeout=1)
            with self.lock:
                self.running.remove(key)

    def _report(self, editor, text):
        try:
            self.telegram.message(editor, text)
        except TelegramError:
            LOGGER.warning("Не удалось отправить статус операции.")

    @staticmethod
    def _option(event, label, kind, **extra):
        return label, {"kind": kind, "event": event["id"], "stamp": event["stamp"], **extra}

    def _cards(self, editor, batch=None):
        events = self.store.latest(batch)
        if not events:
            self.telegram.message(editor, "В текущей подборке нет открытых карточек. /news или /search запускает новый поиск.")
        for event in events:
            self._card(editor, event)

    def _card(self, editor, event):
        facts = event["facts"]
        title = event["title"][:400]
        status = "Справка редактора сохранена." if facts else "Источник и факты требуют проверки."
        card = self.store.news_card(event["id"])
        if card and card.resonance and not facts:
            status = "Предварительная проверка источников выполнена. Выбери сюжет для подготовки справки."
        annotation = self.store.search_annotation(event["id"]) if not card else ""
        body = describe_card(card) if card else f"{title}\n{annotation or 'Описание в поисковой выдаче недоступно.'}\n{event['url']}"
        self._send(editor, f"#{event['id']} · {body}\n\n{status}", [
            self._option(event, "Выбрать", "pick"),
            self._option(event, "Уточнить факты", "facts"),
            self._option(event, "Отложить", "deferred"),
            self._option(event, "Пропустить", "skipped"),
        ])

    def _drafts(self, editor):
        events = self.store.query(
            "SELECT * FROM events WHERE state IN ('draft','approved','deferred') ORDER BY id DESC LIMIT 20"
        )
        if not events:
            self.telegram.message(editor, "Черновиков и отложенных новостей пока нет.")
        labels = {"draft": "черновик", "approved": "согласовано", "deferred": "отложено"}
        lines = []
        options = []
        for event in events:
            label = f"#{event['id']} · {event['title'][:90]} · {labels[event['state']]}"
            lines.append(label)
            if event["version"]:
                options.append(self._option(event, f"Открыть #{event['id']}", "preview"))
        self._send(editor, "\n".join(lines), options)

    def _action(self, editor, action, request_id):
        kind = action["kind"]
        if kind == "search":
            self._start_search(editor, self.default_query, request_id)
            return
        if kind == "news":
            self._start_news(editor, self.default_query, "news", request_id)
            return
        if kind in {"latest", "drafts"}:
            (self._cards if kind == "latest" else self._drafts)(editor)
            return
        if kind.startswith("schedule"):
            if kind == "schedule":
                self._schedule_menu(editor)
            elif kind == "schedule_enable":
                self._schedule_change(editor, enabled=True, recipient_id=editor)
            elif kind == "schedule_disable":
                self._schedule_change(editor, enabled=False)
            elif kind == "schedule_mode":
                self._schedule_change(editor, mode=action["mode"])
            elif kind == "schedule_times":
                self._ask(editor, action, "Ответь временем по расписанию, например 10:00, 18:00.")
            elif kind == "schedule_topic":
                self._ask(editor, action, "Ответь темой сбора или напиши «-» для темы по умолчанию.")
            elif kind == "schedule_limit":
                self._ask(editor, action, "Ответь максимальным числом поисковых запросов за сбор (0 — отключить сбор).")
            return
        event = self.store.event(action["event"])
        if kind == "preview":
            self._preview(editor, event, action.get("version"))
        elif kind == "history":
            rows = self.store.query(
                "SELECT version FROM drafts WHERE event_id=? ORDER BY version DESC LIMIT 20", (event["id"],)
            )
            self._send(editor, "Версии выпуска", [
                self._option(event, f"Версия {row['version']}", "preview", version=row["version"])
                for row in rows
            ])
        elif kind in {"deferred", "skipped"}:
            self.store.decide(event["id"], action["stamp"], kind)
            self.telegram.message(editor, "Отложено до следующей подборки." if kind == "deferred" else "Пропущено.")
        elif kind in {"pick", "facts", "generate"}:
            self.store.require(event, action["stamp"], {"new"})
            if kind == "facts":
                self._ask(editor, self._option(event, "", "facts", choose=kind == "pick")[1],
                          "Ответь подтверждёнными фактами из источника. Укажи дату, если она известна.")
                if event["facts"]:
                    self._text(editor, event["facts"])
            elif kind == "pick":
                self._presets(editor, event)
            else:
                self._generate(editor, event, action["preset"])
        elif kind == "publish":
            self.store.require(event, action["stamp"], {"approved"})
            self._publish(editor, event, action)
        else:
            self.store.require(event, action["stamp"], {"draft"})
            self._draft_action(editor, event, action)

    def _ask(self, editor, action, notice):
        message_id = self.telegram.message(editor, notice, reply=True)
        self.store.set_reply(editor, message_id, action)

    def _presets(self, editor, event):
        options = [
            self._option(event, settings["label"][:100], "generate", preset=name)
            for name, settings in self._available_presets().items()
        ]
        if not options:
            self.telegram.message(editor, "Нет настроенных площадок публикации. Проверь настройки каналов.")
            return
        self._send(editor, f"#{event['id']} · Выбери площадки", options)

    def _available_presets(self):
        channels = self.workflow.channels["channels"]
        return {name: preset for name, preset in self.workflow.channels["presets"].items()
                if all(self.publisher.configured_destination(channels[channel]) for channel in preset["channels"])}

    def _research_brief(self, source, facts, *, saved_excerpt=""):
        source_kind = "live_article"
        try:
            excerpt = self.article_loader.load(source["url"])
        except ArticleUnavailable:
            if saved_excerpt:
                excerpt = saved_excerpt
                source_kind = "saved_article"
            elif facts:
                return f"Факты редактора\n{facts}", "editor_facts"
            else:
                raise
        source_data = {key: source[key] for key in ("title", "url", "published_at") if key in source}
        brief = self.workflow.analyze(source_data, excerpt)
        if facts:
            brief += f"\n\nФакты редактора\n{facts}"
        return brief, source_kind

    def _generate(self, editor, event, preset):
        if preset not in self._available_presets():
            raise ValueError("Площадки этого набора не настроены. Выбери доступный набор заново.")
        def run():
            card = self.store.news_card(event["id"])
            source = {"title": event["title"], "url": card.url if card else event["url"], "published_at": None}
            try:
                brief, source_kind = self._research_brief(source, event["facts"])
            except ArticleUnavailable as error:
                replacement = None
                if self.alternative_sources:
                    self.telegram.message(editor, f"Не удалось прочитать исходный материал. Ищу доступный источник о том же событии.\n{source['url']}")
                    try:
                        replacement = self.alternative_sources.find(
                            source, card.summary if card else self.store.search_annotation(event["id"]),
                            card.related if card else (),
                            foreign_only=bool(card) or self.store.search_is_foreign(event["id"]), loader=self.article_loader,
                        )
                    except (SearchError, ModelError) as search_error:
                        self.telegram.message(editor, f"Повторный поиск не завершился: {search_error}")
                if replacement is None:
                    self._send(editor, f"{error}\nНе удалось получить доступный текст о том же событии. Пришли подтверждённые факты "
                               "или добавь другую ссылку через /add. Выпуск не создан.", [
                                   self._option(event, "Уточнить факты", "facts"),
                                   self._option(event, "Повторить выбор площадок", "pick"),
                               ])
                    return
                original = source
                source = {"title": replacement.candidate.title or original["title"],
                          "url": replacement.candidate.url, "published_at": None}
                brief = self.workflow.analyze(source, replacement.excerpt)
                source.update(original_url=original["url"], original_title=original["title"],
                              replacement_reason=replacement.reason)
                source_kind = "alternative_article"
                self.telegram.message(editor, f"Использую доступный источник о том же событии.\nИсходная ссылка: "
                                      f"{original['url']}\nИсточник текста: {source['url']}\n{replacement.reason}")
            if source_kind == "editor_facts":
                self.telegram.message(editor, "Источник не загрузился. Для черновика использованы подтверждённые факты редактора.")
            channels = self.workflow.channels
            with_image = any(channels["channels"][key]["type"] != "vk"
                             for key in channels["presets"][preset]["channels"])
            draft = self.workflow.prepare({
                "schema_version": "editorial-release/v1", "event_id": str(event["id"]),
                "source": source, "preset": preset,
            }, brief, with_image=with_image)
            self.store.save_draft(event["id"], event["stamp"], draft)
            self._preview(editor, self.store.event(event["id"]))

        self._background(editor, event["id"], "Готовлю материалы выпуска.", run)

    def _text(self, editor, text):
        for start in range(0, len(text), 1500):
            self.telegram.message(editor, text[start:start + 1500])

    def _preview(self, editor, event, version=None):
        version = event["version"] if version is None else version
        draft = self.store.draft(event["id"], version)
        source = draft.release["source"]
        heading = f"#{event['id']} · Выпуск v{version}\n{source['url']}"
        if source.get("original_url"):
            heading += f"\nИсходная ссылка подборки: {source['original_url']}\nТекст подготовлен по другому источнику."
            if source.get("replacement_reason"):
                heading += "\n" + source["replacement_reason"]
        self.telegram.message(editor, heading)
        for channel, material in draft.release["materials"].items():
            title = self.workflow.channels["channels"].get(channel, {}).get("label", channel)
            self._text(editor, "\n\n".join([title, *(
                f"{FIELD_LABELS.get(key, key)}\n{value}" for key, value in material.items()
            )]))
        if draft.illustration:
            image = draft.illustration
            extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[image.media_type]
            self.telegram.document(editor, f"cover-v{version}.{extension}", image.media_type, image.content,
                                   f"Иллюстрация выпуска #{event['id']} v{version}")
        if event["state"] == "approved" and event["version"] == version:
            self._delivery_status(editor, event, draft)
            return
        review_text = f"Проверка {draft.review.verdict}"
        if draft.review.notes:
            review_text += "\n" + draft.review.notes
        self._text(editor, review_text)
        options = [self._option(event, "История версий", "history")]
        if event["state"] == "draft" and event["version"] == version:
            options += [
                self._option(event, "Замечание к тексту", "text_menu"),
                self._option(event, "Заменить текст вручную", "manual_menu"),
            ]
            if draft.illustration:
                options.append(self._option(event, "Замечание к рисунку", "image"))
            options += [self._option(event, "Обновить справку и проверить", "refresh_brief"),
                        self._option(event, "Согласовать", "confirm", fingerprint=draft.fingerprint)]
        self._send(editor, "Предпросмотр сохранён.", options)

    def _delivery_status(self, editor, event, draft=None):
        draft = draft or self.store.draft(event["id"], event["version"])
        options = [self._option(event, "История версий", "history")]
        rows = self.store.delivery_status(event["id"], event["version"])
        labels = self.workflow.channels["channels"]
        statuses = {"pending": "ожидает доставки", "published": "опубликовано", "failed": "отказ API", "deleted": "удалено",
                    "sending": "отправка начата, требуется сверка при остановке",
                    "uncertain": "результат требует сверки"}
        lines = ["Согласовано."]
        targets = {}
        for row in rows:
            settings = labels.get(row["channel"], {})
            channel = settings.get("label", row["channel"])
            lines.append(f"{channel} — {statuses.get(row['state'], row['state'])}")
            if row["receipt"]:
                lines.extend(json.loads(row["receipt"]).get("links", []))
            if row["error"]:
                lines.append(row["error"])
            destination = self.publisher.configured_destination(settings)
            if destination and row["state"] in {"pending", "failed"}:
                targets[row["channel"]] = destination
                options.append(self._option(event, f"Опубликовать: {channel}", "publish",
                                            targets={row["channel"]: destination}, fingerprint=draft.fingerprint))
        if len(targets) > 1:
            options.append(self._option(event, "Опубликовать на всех доступных площадках", "publish",
                                        targets=targets, fingerprint=draft.fingerprint))
        status = "\n".join(lines)
        self._send(editor, status, options)

    def _publish(self, editor, event, action):
        targets = action["targets"]
        registry = self.workflow.channels["channels"]
        if any(self.publisher.configured_destination(registry.get(channel, {})) != destination
               for channel, destination in targets.items()):
            raise ValueError("Настройки площадок изменились. Открой выпуск заново.")

        def run():
            for channel, destination in targets.items():
                try:
                    self.publisher.publish(event["id"], event["version"], channel, destination, action["fingerprint"])
                except StaleAction:
                    continue
            self._delivery_status(editor, self.store.event(event["id"]))

        self._background(editor, event["id"], "Публикую согласованные материалы.", run)

    def _draft_action(self, editor, event, action):
        kind = action["kind"]
        if kind in {"confirm", "approve"}:
            with self.lock:
                if event["id"] in self.running:
                    raise ValueError("Сначала дождись результата правки и посмотри новую версию.")
        draft = self.store.draft(event["id"], event["version"])
        if kind in {"text_menu", "manual_menu"}:
            options = []
            for channel, material in draft.release["materials"].items():
                title = self.workflow.channels["channels"].get(channel, {}).get("label", channel)
                if kind == "text_menu":
                    options.append(self._option(event, title[:90], "text", channel=channel))
                else:
                    options.extend(self._option(event, f"{title[:55]} · {FIELD_LABELS.get(field, field)}",
                                                "manual", channel=channel, field=field) for field in material)
            self._send(editor, "Что изменить?", options)
        elif kind in {"text", "manual", "image"}:
            self._ask(editor, action, "Ответь новым текстом поля." if kind == "manual" else "Ответь замечанием к этой версии.")
        elif kind == "refresh_brief":
            self._refresh_brief(editor, event, draft)
        elif kind == "confirm":
            detail = "\nПроверяющий оставил замечания." if draft.review.verdict == "REVISE" else ""
            self._send(editor, f"Согласовать выпуск #{event['id']} v{event['version']}?{detail}", [
                self._option(event, "Подтвердить версию", "approve", fingerprint=action["fingerprint"]),
                self._option(event, "Назад к выпуску", "preview"),
            ])
        elif kind == "approve":
            self.store.approve(event["id"], event["stamp"], action["fingerprint"], editor)
            self.telegram.message(editor, "Версия согласована. Для каждой площадки создана запись на доставку.")
            if any(self.publisher.configured_destination(self.workflow.channels["channels"].get(channel, {}))
                   for channel in draft.release["materials"]):
                self._delivery_status(editor, self.store.event(event["id"]), draft)

    def _refresh_brief(self, editor, event, draft):
        def run():
            legacy = split_legacy_brief(draft.brief)
            if legacy is None:
                snapshots = self.store.query(
                    "SELECT brief FROM drafts WHERE event_id=? AND version<? AND brief LIKE ? "
                    "ORDER BY version DESC LIMIT 1", (event["id"], event["version"], "Материал источника\n%"),
                )
                if snapshots:
                    legacy = split_legacy_brief(snapshots[0]["brief"])
            saved_excerpt, old_facts, _ = legacy if legacy else ("", "", "")
            brief, source_kind = self._research_brief(
                draft.release["source"], event["facts"] or old_facts, saved_excerpt=saved_excerpt,
            )
            refreshed = self.workflow.refresh_brief(draft, brief, source_kind=source_kind)
            self.store.save_draft(event["id"], event["stamp"], refreshed)
            if source_kind == "saved_article":
                self.telegram.message(editor, "Источник сейчас недоступен. Справка обновлена по сохранённому тексту статьи.")
            elif source_kind == "editor_facts":
                self.telegram.message(editor, "Источник сейчас недоступен. Для проверки использованы факты редактора.")
            self._preview(editor, self.store.event(event["id"]))

        self._background(editor, event["id"], "Обновляю справку и повторяю проверку.", run)

    def _receive_reply(self, editor, message_id, action, text):
        kind = action["kind"]
        if kind in {"schedule_times", "schedule_topic", "schedule_limit"}:
            if kind == "schedule_times":
                self._schedule_change(editor, times=parse_times(text))
            elif kind == "schedule_limit":
                self._schedule_change(editor, max_search_requests=parse_search_limit(text))
            else:
                self._schedule_change(editor, query="" if text == "-" else text)
            self.store.clear_reply(editor, message_id)
            return
        event = self.store.event(action["event"])
        if not text or len(text) > 10_000:
            raise ValueError("Пришли непустой текст до 10 000 символов.")
        self.store.require(event, action["stamp"], {"new"} if kind == "facts" else {"draft"})
        if kind == "facts":
            self.store.put_facts(event["id"], event["stamp"], text)
            self.store.clear_reply(editor, message_id)
            updated = self.store.event(event["id"])
            (self._presets if action.get("choose") else self._card)(editor, updated)
            return

        def run():
            draft = self.store.draft(event["id"], event["version"])
            if kind == "manual":
                revised = self.workflow.replace_text(draft, action["channel"], action["field"], text)
            elif kind == "text":
                revised = self.workflow.revise(draft, text_comments={action["channel"]: text})
            else:
                revised = self.workflow.revise(draft, image_comment=text)
            self.store.save_draft(event["id"], event["stamp"], revised)
            self.store.clear_reply(editor, message_id)
            self._preview(editor, self.store.event(event["id"]))

        self._background(editor, event["id"], "Готовлю новую версию.", run)
