import runpy
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

from database_driver import DatabaseDriver
from states import LogObservation, OptionManagement, RecommendationFlow, SetupOptimization


class HandlerTestCase(unittest.IsolatedAsyncioTestCase):
    """Dispatch offline Telegram updates with fresh FSM and database state."""

    def setUp(self):
        self.db = DatabaseDriver(":memory:")
        self.addCleanup(self.db.close)
        self.bot = Bot(token="123:test", session=AsyncMock(return_value=True))
        self.dp = Dispatcher()
        self.use_user(1)
        self.first = self.db.add_optimization("Commute", self.user_id, metric_type="time")
        self.second = self.db.add_optimization("Coffee", self.user_id)
        self.a = self.db.add_variant_by_id(self.first, "Bike")
        self.b = self.db.add_variant_by_id(self.second, "Espresso")

        # Register handlers on a fresh dispatcher without loading .env or opening main_db.db.
        original = sys.modules.get("config")
        sys.modules["config"] = SimpleNamespace(
            bot=self.bot, dp=self.dp, optimizations_db=self.db,
        )
        try:
            runpy.run_module("handlers.optimizations")
            runpy.run_module("handlers.info_handler")
        finally:
            if original is None:
                del sys.modules["config"]
            else:
                sys.modules["config"] = original

    def use_user(self, user_id):
        self.user_id = user_id
        self.state = self.dp.fsm.get_context(self.bot, user_id, user_id)

    async def _feed(self, **event):
        self.bot.session.reset_mock()
        await self.dp.feed_raw_update(self.bot, {"update_id": 1, **event})
        self.methods = [call.args[1] for call in self.bot.session.await_args_list]
        if "callback_query" in event:
            self.assertEqual(sum(isinstance(m, AnswerCallbackQuery) for m in self.methods), 1)
        for method in self.methods:
            if isinstance(method, (SendMessage, EditMessageText)):
                return method

    async def message(self, text):
        return await self._feed(message={
            "message_id": 10, "date": 1, "text": text,
            "chat": {"id": self.user_id, "type": "private"},
            "from": {"id": self.user_id, "is_bot": False, "first_name": "User"},
        })

    async def callback(self, data, user_id=None):
        if user_id is None:
            user_id = self.user_id
        return await self._feed(callback_query={
            "id": "callback", "chat_instance": "chat", "data": data,
            "from": {"id": user_id, "is_bot": False, "first_name": "User"},
            "message": {
                "message_id": 11, "date": 1,
                "chat": {"id": user_id, "type": "private"},
                "from": {"id": self.bot.id, "is_bot": True, "first_name": "Bot"},
            },
        })

    async def press(self, reply, label):
        for row in reply.reply_markup.inline_keyboard:
            for button in row:
                if button.text == label:
                    return await self.callback(button.callback_data)
        self.fail(f"Missing button {label!r} in {reply.reply_markup}")


class TestSetup(HandlerTestCase):
    async def test_first_start_and_setup_shortcuts(self):
        self.use_user(2)
        for command in ("/start", "/recommend", "/log"):
            with self.subTest(command=command):
                await self.message(command)
                self.assertIn("What decision", self.methods[-1].text)
                self.assertEqual(await self.state.get_state(), SetupOptimization.waiting_for_name.state)
                await self.message("/cancel")
                self.assertIsNone(await self.state.get_state())
                self.assertEqual(self.db.get_optimizations(2), [])

    async def test_custom_setup_validates_inputs_and_persists_choices(self):
        await self.message("/new")
        for name in ("  ", "/unexpected", "Commute"):
            await self.message(name)
            self.assertEqual(await self.state.get_state(), SetupOptimization.waiting_for_name.state)
        metric = await self.message("Productivity")
        objective = await self.press(metric, "Number")
        history = await self.press(objective, "Higher is better")
        await self.press(history, "Custom")
        for days in ("one", "0"):
            await self.message(days)
            self.assertEqual(await self.state.get_state(), SetupOptimization.waiting_for_recency.state)
        risk = await self.message("14")
        await self.press(risk, "Custom")
        for rho in ("high", "-1"):
            await self.message(rho)
            self.assertEqual(await self.state.get_state(), SetupOptimization.waiting_for_rho.state)
        self.assertEqual(len(self.db.get_optimizations(self.user_id)), 2)
        await self.message("2,5")
        decision = self.db.get_active_optimization_id(self.user_id)
        config = self.db.get_optimization_config(decision, self.user_id)
        self.assertEqual(config["optimization_name"], "Productivity")
        self.assertEqual(config["metric_type"], "number")
        self.assertEqual(config["objective"], "maximize")
        self.assertEqual(config["recency_days"], 14)
        self.assertEqual(config["rho"], 2.5)

        for text in ("/done", " ", "Desk", "Desk", "Office"):
            await self.message(text)
            self.assertEqual(await self.state.get_state(), SetupOptimization.waiting_for_variants.state)
        done = await self.message("/done")
        self.assertIsNone(await self.state.get_state())
        self.assertEqual([v[1] for v in self.db.get_variants_by_optimization_id(decision)], ["Desk", "Office"])
        recommendation = await self.press(done, "Recommend")
        self.assertIn("Productivity", recommendation.text)
        self.assertEqual(self.db.get_pending_recommendation(self.user_id)["optimization_id"], decision)

    async def test_cancel_invalidates_previous_setup_buttons(self):
        await self.message("/setup")
        metric = await self.message("Cancelled")
        objective = await self.press(metric, "Time")
        recency = await self.press(objective, "Lower is better")
        risk = await self.press(recency, "180 days")
        await self.message("/cancel")
        await self.press(risk, "Use default")
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(await self.state.get_data(), {})
        self.assertEqual(len(self.db.get_optimizations(self.user_id)), 2)


class TestRecommendationsAndHelp(HandlerTestCase):
    async def test_old_recommend_button_when_no_decision_remains(self):
        self.use_user(2)
        reply = await self.callback("recommend_active")
        self.assertIn("/setup", reply.text)
        self.assertIsNone(self.db.get_pending_recommendation(2))
        self.assertIsNone(await self.state.get_state())

    async def test_help_and_unknown_message_route_to_info_handlers(self):
        help_reply = await self.message("/help")
        for command in ("/setup", "/recommend", "/log", "/plots", "/remove_option", "/cancel"):
            self.assertIn(command, help_reply.text)
        fallback = await self.message("unrecognized text")
        self.assertIn("/help", fallback.text)
        self.assertIsNone(await self.state.get_state())

    async def test_choose_decision_then_reuse_it_for_start_and_greeting(self):
        menu = await self.message("/start")
        self.assertEqual(await self.state.get_state(), RecommendationFlow.selecting_optimization.state)
        selected = await self.press(menu, "Commute")
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(self.db.get_active_optimization_id(self.user_id), self.first)
        for reply in (selected, await self.message("/start"), await self.message(" Hi ")):
            self.assertIn("Commute", reply.text)
            self.assertIn("Bike", reply.text)
            self.assertIn("—", reply.text)
        self.assertEqual(self.db.get_pending_recommendation(self.user_id)["variant_id"], self.a)
        self.assertEqual(self.db.get_samples_for_optimization_id(self.first), [])

    async def test_unavailable_decisions_cannot_be_selected(self):
        foreign = self.db.add_optimization("Private", 2)
        await self.message("/recommend")
        for choice in (foreign, "invalid", 2**64):
            self.assertIsNone(await self.callback(f"recommend_opt:{choice}"))
            self.assertIsNone(self.db.get_active_optimization_id(self.user_id))
            self.assertEqual(await self.state.get_state(), RecommendationFlow.selecting_optimization.state)

    async def test_empty_decision_offers_recovery_without_logging(self):
        empty = self.db.add_optimization("Empty", self.user_id)
        menu = await self.message("/recommend")
        reply = await self.press(menu, "Empty")
        self.assertIn("Add at least one option", reply.text)
        for command, hint in (
            ("/recommend", "Add at least one option"),
            ("/options", "No options"),
            ("/log", "/add_option"),
            ("/remove_option", "no options to remove"),
        ):
            self.assertIn(hint, (await self.message(command)).text)
        self.assertIsNone(self.db.get_pending_recommendation(self.user_id))
        self.assertEqual(self.db.get_samples_for_optimization_id(empty), [])


class TestOptionsAndSettings(HandlerTestCase):
    async def test_option_commands_require_active_decision(self):
        for command in ("/options", "/add_option", "/remove_option", "/settings"):
            self.assertIn("No active decision", (await self.message(command)).text)
            self.assertIsNone(await self.state.get_state())

    async def test_add_unique_option_and_check_settings_from_both_entry_points(self):
        self.db.set_active_optimization(self.user_id, self.first)
        await self.message("/add_option")
        for invalid in ("  ", "/unknown", "Bike"):
            await self.message(invalid)
            self.assertEqual(await self.state.get_state(), OptionManagement.waiting_for_variant_name.state)
        added = await self.message("Park & Ride")
        self.assertIn("Park &amp; Ride", added.text)
        self.assertIsNone(await self.state.get_state())
        listed = await self.message("/options")
        self.assertIn("- Bike\n- Park &amp; Ride", listed.text)
        self.assertEqual(len(self.db.get_variants_by_optimization_id(self.first)), 2)
        self.assertEqual(len(self.db.get_variants_by_optimization_id(self.second)), 1)

        settings = await self.message("/settings")
        from_button = await self.press(await self.message("/recommend"), "Settings")
        self.assertEqual(settings.text, from_button.text)
        for item in ("Commute", "time", "minimize", "360 days", "1.0", "Bike, Park &amp; Ride"):
            self.assertIn(item, settings.text)

    async def test_settings_button_for_deleted_or_foreign_decision(self):
        self.db.remove_optimization("Commute", self.user_id)
        foreign = self.db.add_optimization("Private", 2)
        for decision in (self.first, foreign):
            self.assertIsNone(await self.callback(f"settings_for:{decision}"))
            self.assertIsNone(self.db.get_active_optimization_id(self.user_id))


class TestLogging(HandlerTestCase):
    async def test_choose_another_option_retry_invalid_time_then_receive_updated_ranking(self):
        self.db.set_active_optimization(self.user_id, self.first)
        alternative = self.db.add_variant_by_id(self.first, "Train")
        recommendation = await self.message("/recommend")
        menu = await self.press(recommendation, "I chose another option")
        await self.press(menu, "Train")
        for value in ("not a time", "01:61:00", "1:30"):
            await self.message(value)
            self.assertEqual(await self.state.get_state(), LogObservation.waiting_for_value.state)
            self.assertEqual(self.db.get_samples_for_optimization_id(self.first), [])
            self.assertEqual(self.db.get_pending_recommendation(self.user_id)["variant_id"], self.a)
        saved = await self.message("20,5")
        self.assertIn("Train = 00:20:30", saved.text)
        self.assertIn("Current ranking", self.methods[-1].text)
        self.assertEqual(self.db.get_samples_for_optimization_id(self.first)[0][2:5], (alternative, "Train", 20.5))
        self.assertIsNone(await self.state.get_state())

    async def test_log_and_log_active_ignore_stale_pending_decision(self):
        self.db.set_active_optimization(self.user_id, self.second)
        stale = {"optimization_id": self.first, "variant_id": self.a}
        for count, action in enumerate(("/log", "log_active"), 1):
            with self.subTest(action=action):
                # Simulate a stale recommendation persisted before the switch fix.
                with patch.object(self.db, "get_pending_recommendation", return_value=stale):
                    send = self.message if action == "/log" else self.callback
                    reply = await send(action)
                self.assertEqual(await self.state.get_state(), LogObservation.selecting_variant.state)
                button = reply.reply_markup.inline_keyboard[0][0]
                self.assertEqual(button.callback_data, f"log_variant:{self.second}:{self.b}")
                await self.callback(button.callback_data)
                await self.message("4.5")
                self.assertEqual(self.db.get_samples_for_optimization_id(self.first), [])
                saved = self.db.get_samples_for_optimization_id(self.second)
                self.assertEqual(len(saved), count)
                self.assertEqual(saved[-1][2:5], (self.b, "Espresso", 4.5))

    async def test_matching_pending_option_is_preselected_and_saved(self):
        self.db.set_active_optimization(self.user_id, self.first)
        self.db.set_pending_recommendation(self.user_id, self.first, self.a)
        reply = await self.message("/log")
        self.assertIn("Bike", reply.text)
        self.assertEqual(await self.state.get_state(), LogObservation.waiting_for_value.state)
        await self.message("00:35:30")
        saved = self.db.get_samples_for_optimization_id(self.first)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0][2:5], (self.a, "Bike", 35.5))
        self.assertIsNone(await self.state.get_state())

    async def test_setup_switches_away_from_last_recommendation(self):
        self.db.set_active_optimization(self.user_id, self.first)
        old = await self.message("/recommend")
        previous_log_button = old.reply_markup.inline_keyboard[0][0]
        self.assertEqual(self.db.get_pending_recommendation(self.user_id)["variant_id"], self.a)

        await self.message("/setup")
        await self.message("Lunch")
        await self.callback("setup_metric:number")
        await self.callback("setup_objective:minimize")
        await self.callback("setup_recency:360")
        await self.callback("setup_rho:default")
        await self.message("Cafe")
        done = await self.message("/done")
        current = self.db.retrieve_optimization_id("Lunch", self.user_id)
        self.assertEqual(self.db.get_active_optimization_id(self.user_id), current)
        self.assertIsNone(self.db.get_pending_recommendation(self.user_id))

        menu = await self.callback(done.reply_markup.inline_keyboard[1][0].callback_data)
        self.assertIn("Lunch", menu.text)
        await self.callback(previous_log_button.callback_data)
        self.assertEqual(await self.state.get_state(), LogObservation.selecting_variant.state)
        await self.callback(menu.reply_markup.inline_keyboard[0][0].callback_data)
        await self.message("12")
        self.assertEqual(self.db.get_samples_for_optimization_id(self.first), [])
        self.assertEqual(self.db.get_samples_for_optimization_id(current)[0][3:5], ("Cafe", 12))

    async def test_log_without_active_decision_asks_for_choice(self):
        self.db.set_pending_recommendation(self.user_id, self.first, self.a)
        reply = await self.message("/log")
        self.assertEqual(await self.state.get_state(), LogObservation.selecting_optimization.state)
        self.assertEqual(len(reply.reply_markup.inline_keyboard), 2)
        foreign = self.db.add_optimization("Private", 2)
        self.assertIsNone(await self.callback(f"log_opt:{foreign}"))
        self.assertIsNone(self.db.get_active_optimization_id(self.user_id))
        await self.press(reply, "Coffee")
        self.assertEqual(self.db.get_active_optimization_id(self.user_id), self.second)
        self.assertEqual(await self.state.get_state(), LogObservation.selecting_variant.state)

    async def test_legacy_active_setting_cannot_expose_another_users_options(self):
        foreign = self.db.add_optimization("Private", 2)
        self.db.add_variant_by_id(foreign, "Secret")
        self.db.conn.execute(
            "INSERT INTO user_settings (telegram_user_id, active_optimization_id) VALUES (?, ?)",
            (self.user_id, foreign),
        )
        reply = await self.callback(f"log_other:{foreign}")
        self.assertIn("/log", reply.text)
        self.assertNotIn("Private", reply.text)
        self.assertIsNone(reply.reply_markup)
        self.assertIsNone(await self.state.get_state())

    async def test_decision_switch_at_write_time_does_not_report_success(self):
        self.db.set_active_optimization(self.user_id, self.first)
        await self.press(await self.message("/recommend"), "Log this result")
        save = self.db.add_sample_for_active_optimization

        def switch_then_save(*args):
            self.db.set_active_optimization(self.user_id, self.second)
            return save(*args)

        with patch.object(self.db, "add_sample_for_active_optimization", side_effect=switch_then_save):
            reply = await self.message("27")
        self.assertIn("Nothing was saved", reply.text)
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(self.db.get_samples_for_optimization_id(self.first), [])
        self.assertEqual(self.db.get_samples_for_optimization_id(self.second), [])

    async def test_switch_while_waiting_for_value_rejects_old_prompt(self):
        self.db.set_active_optimization(self.user_id, self.first)
        self.db.set_pending_recommendation(self.user_id, self.first, self.a)
        await self.message("/log")
        self.assertEqual(await self.state.get_state(), LogObservation.waiting_for_value.state)
        self.db.set_active_optimization(self.user_id, self.second)
        self.db.set_pending_recommendation(self.user_id, self.second, self.b)
        await self.message("27")
        self.assertEqual(self.db.get_samples_for_optimization_id(self.first), [])
        self.assertEqual(self.db.get_samples_for_optimization_id(self.second), [])
        self.assertEqual(self.db.get_pending_recommendation(self.user_id)["variant_id"], self.b)
        self.assertIsNone(await self.state.get_state())

    async def test_stale_and_foreign_log_buttons_cannot_start_a_value_prompt(self):
        self.db.set_active_optimization(self.user_id, self.second)
        foreign = self.db.add_optimization("Other user's decision", 2)
        variant = self.db.add_variant_by_id(foreign, "Private")
        for data in (
            f"log_result:{self.first}:{self.a}",
            f"log_other:{self.first}",
            f"log_variant:{self.first}:{self.a}",
            f"log_variant:{self.second}:{self.a}",
            f"log_result:{foreign}:{variant}",
            f"log_opt:{foreign}",
        ):
            with self.subTest(data=data):
                await self.state.clear()
                await self.callback(data)
                self.assertNotEqual(await self.state.get_state(), LogObservation.waiting_for_value.state)
                self.assertEqual(self.db.get_active_optimization_id(self.user_id), self.second)


class TestOptionRemoval(HandlerTestCase):
    async def _removal_prompt(self):
        menu = await self.message("/remove_option")
        button = menu.reply_markup.inline_keyboard[0][0]
        prompt = await self.callback(button.callback_data)
        self.assertIn("Bike", prompt.text)
        self.assertIn("Commute", prompt.text)
        self.assertIn("permanently delete", prompt.text)
        self.assertIn("observations", prompt.text)
        self.assertEqual(await self.state.get_state(), OptionManagement.confirming_removal.state)
        cancel, confirm = [row[0] for row in prompt.reply_markup.inline_keyboard]
        self.assertEqual(cancel.text, "Cancel")
        self.assertIn("Delete", confirm.text)
        return cancel.callback_data, confirm.callback_data

    async def test_only_confirmed_option_and_its_history_are_removed(self):
        self.db.set_active_optimization(self.user_id, self.first)
        self.db.add_sample_by_ids(self.first, self.a, 15)
        other = self.db.add_variant_by_id(self.first, "Bus")
        self.db.add_sample_by_ids(self.first, other, 30)
        self.db.set_pending_recommendation(self.user_id, self.first, self.a)
        _, confirm = await self._removal_prompt()
        await self.callback(confirm, user_id=2)
        self.assertIsNotNone(self.db.get_variant(self.a))
        self.assertEqual(len(self.db.get_samples_for_optimization_id(self.first)), 2)
        self.assertIsNotNone(self.db.get_pending_recommendation(self.user_id))

        await self.callback(confirm)
        self.assertIsNone(self.db.get_variant(self.a))
        saved = self.db.get_samples_for_optimization_id(self.first)
        self.assertEqual([row[2:5] for row in saved], [(other, "Bus", 30)])
        self.assertIsNone(self.db.get_pending_recommendation(self.user_id))
        self.assertIsNone(await self.state.get_state())

    async def test_cancelled_and_superseded_confirmations_leave_history_intact(self):
        self.db.set_active_optimization(self.user_id, self.first)
        self.db.add_sample_by_ids(self.first, self.a, 15)
        cancel, first_confirm = await self._removal_prompt()
        await self.callback(cancel)
        self.assertIsNone(await self.state.get_state())
        _, second_confirm = await self._removal_prompt()
        await self.callback(first_confirm)
        self.assertEqual(await self.state.get_state(), OptionManagement.confirming_removal.state)
        await self.message("/cancel")
        await self.callback(second_confirm)
        self.assertIsNotNone(self.db.get_variant(self.a))
        self.assertEqual(len(self.db.get_samples_for_optimization_id(self.first)), 1)

    async def test_removal_rechecks_active_decision_and_ownership_on_confirmation(self):
        self.db.set_active_optimization(self.user_id, self.first)
        self.db.add_sample_by_ids(self.first, self.a, 15)
        _, confirm = await self._removal_prompt()
        self.db.set_active_optimization(self.user_id, self.second)
        await self.callback(confirm)
        self.assertIsNotNone(self.db.get_variant(self.a))

        self.db.set_active_optimization(self.user_id, self.first)
        _, confirm = await self._removal_prompt()
        self.db.add_optimization("Other", 2)
        self.db.conn.execute(
            "UPDATE user_optimization SET telegram_user_id = 2 WHERE id = ?", (self.first,)
        )
        await self.callback(confirm)
        self.assertIsNotNone(self.db.get_variant(self.a))
        self.assertEqual(len(self.db.get_samples_for_optimization_id(self.first)), 1)

    async def test_invalid_remove_buttons_do_not_expose_options_or_offer_confirmation(self):
        self.db.set_active_optimization(self.user_id, self.first)
        self.db.add_sample_by_ids(self.first, self.a, 15)
        foreign = self.db.add_optimization("Other", 2)
        private = self.db.add_variant_by_id(foreign, "Private")
        for data in (
            f"remove_variant:{foreign}:{private}",
            f"remove_variant:{self.first}:{self.b}",
            f"remove_variant:{self.second}:{self.b}",
            "remove_variant:invalid",
            "remove_action:confirm:unknown",
        ):
            with self.subTest(data=data):
                self.assertIsNone(await self.callback(data))
                self.assertIsNone(await self.state.get_state())
        self.assertIsNotNone(self.db.get_variant(private))
        self.assertEqual(len(self.db.get_samples_for_optimization_id(self.first)), 1)
