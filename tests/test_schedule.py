from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from editorial_assistant.collectors.base import NewsCard
from editorial_assistant.editorial.schedule import ScheduleSettings
from editorial_assistant.collectors.yandex import SearchError
import test_telegram_bot as fixtures


def at(hour, minute=0):
    return datetime(2026, 12, 23, hour, minute, tzinfo=timezone.utc)


class ScheduledBotTest(unittest.TestCase):
    send = fixtures.BotTest.send
    click = fixtures.BotTest.click

    def setUp(self):
        fixtures.BotTest.setUp(self)
        self.settings = ScheduleSettings(self.path.parent / "schedule.json")
        self.calls = []
        self.bot.schedule = self.settings
        self.bot.international_news = self

    def restart(self):
        fixtures.BotTest.restart(self)
        if hasattr(self, "settings"):
            self.bot.schedule = ScheduleSettings(self.settings.path)
            self.bot.international_news = self
            self.bot.recover_schedule()

    def collect(self, topic, mode, archive, *, max_search_requests):
        self.calls.append((topic, mode, archive, max_search_requests))
        return SimpleNamespace(cards=[NewsCard(f"https://example.org/news/{len(self.calls)}", "Новость",
                                               summary="Краткая аннотация")], notices=[], report={})

    def test_menu_edits_daily_settings_and_persists_after_restart(self):
        self.send("/schedule")
        self.click("Изменить время")
        self.send("18:00, 10:00", reply=len(self.telegram.messages))
        self.click("Изменить лимит запросов")
        self.send("3", reply=len(self.telegram.messages))
        self.click("Изменить тему")
        self.send("этикет в транспорте", reply=len(self.telegram.messages))
        self.click("Режим: Публикации экспертов")
        self.click("Включить сбор")
        self.restart()
        settings = self.bot.schedule.load()
        self.assertEqual(settings.times, ("10:00", "18:00"))
        self.assertEqual(settings.mode, "experts")
        self.assertEqual(settings.max_search_requests, 3)
        self.assertEqual(settings.query, "этикет в транспорте")
        self.assertEqual(settings.recipient_id, 42)
        self.assertTrue(settings.enabled)
        self.send("/schedule")
        self.click("Приостановить")
        self.assertFalse(self.settings.load().enabled)
        self.bot.tick_schedule(at(7))
        self.assertFalse(self.calls)

    def test_due_slot_sends_cards_once_even_after_restart_and_next_slot_runs(self):
        self.settings.update(enabled=True, times=("10:00", "18:00"), recipient_id=42)
        self.bot.tick_schedule(at(6, 59))
        self.assertFalse(self.calls)
        self.bot.tick_schedule(at(7, 5))
        self.bot.tick_schedule(at(7, 7))
        self.restart()
        self.bot.tick_schedule(at(7, 9))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][3], 5)
        self.assertTrue(any("Новость" in message[1] and message[2] for message in self.telegram.messages))
        first = self.store.last_scheduled_run()
        self.assertEqual(first["state"], "completed")
        self.assertEqual(first["slot"], "2026-12-23T10:00+03:00")
        self.assertEqual(self.store.query("SELECT request_id FROM batches")[0]["request_id"], -first["id"])
        self.bot.tick_schedule(at(15))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.store.query("SELECT * FROM scheduled_runs")), 2)

    def test_search_limit_direct_command_applies_to_manual_and_scheduled(self):
        self.send("/schedule limit 2")
        self.assertEqual(self.settings.load().max_search_requests, 2)
        self.assertIn("Лимит запросов за сбор: 2", self.telegram.messages[-1][1])
        self.send("/news")
        self.assertEqual(self.calls[-1][3], 2)
        self.settings.update(enabled=True, recipient_id=42, max_search_requests=1)
        self.bot.tick_schedule(at(7))
        self.assertEqual(self.calls[-1][3], 1)
        self.send("/schedule limit -1")
        self.assertEqual(self.settings.load().max_search_requests, 1)
        self.send("/schedule limit 0")
        self.send("/search")
        self.assertIn("Поиск отключён", self.telegram.messages[-1][1])

    def test_busy_search_does_not_claim_slot_and_failure_is_logged_once(self):
        self.settings.update(enabled=True, recipient_id=42)
        self.bot.running.add("search")
        self.bot.tick_schedule(at(7))
        self.assertIsNone(self.store.last_scheduled_run())
        self.bot.running.clear()
        with patch.object(self, "collect", side_effect=SearchError("Источник недоступен")) as search:
            self.bot.tick_schedule(at(7, 1))
            self.bot.tick_schedule(at(7, 2))
        search.assert_called_once()
        row = self.store.last_scheduled_run()
        self.assertEqual(row["state"], "failed")
        self.assertIn("Источник недоступен", row["error"])
        self.assertIn("не завершён", self.telegram.messages[-1][1])

    def test_unauthorized_recipient_and_interrupted_run(self):
        self.settings.update(enabled=True, recipient_id=99)
        self.bot.tick_schedule(at(7))
        self.assertFalse(self.calls)
        self.assertIsNone(self.store.last_scheduled_run())
        self.settings.update(recipient_id=42)
        run_id = self.store.claim_scheduled_run("2026-12-23T10:00+03:00", 42, "news", "этикет")
        self.restart()
        self.bot.tick_schedule(at(7, 2))
        self.assertFalse(self.calls)
        self.assertEqual(self.store.last_scheduled_run()["id"], run_id)
        self.assertEqual(self.store.last_scheduled_run()["state"], "interrupted")
