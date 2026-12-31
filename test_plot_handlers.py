from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aiogram.methods import SendPhoto

from services import plots
from states import PlotFlow, SetupOptimization
from test_handlers import HandlerTestCase


class TestPlotHandlers(HandlerTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        # The handlers import these functions when the dispatcher is created.
        probability = partial(plots.render_probability_plot, iterations=5)
        for replacement in (
            patch.object(plots, "render_probability_plot", probability),
            patch.object(plots, "_new_png_path", lambda prefix: str(self.directory / f"{prefix}.png")),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        super().setUp()
        self.bot.session.side_effect = self._check_upload

    def _check_upload(self, bot, method, **kwargs):
        if isinstance(method, SendPhoto):
            self.assertEqual(method.chat_id, self.user_id)
            with open(method.photo.path, "rb") as image:
                self.assertEqual(image.read(8), b"\x89PNG\r\n\x1a\n")
        return True

    async def _check_result(self, expected):
        photos = [m.photo.path for m in self.methods if isinstance(m, SendPhoto)]
        self.assertEqual(len(photos), expected)
        self.assertEqual(len(set(photos)), expected)
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertIsNone(await self.state.get_state())

    async def test_select_decision_and_send_all_plots(self):
        self.db.add_sample_by_ids(self.first, self.a, 15, "2025-01-01 09:00:00")
        self.db.add_sample_by_ids(self.first, self.a, 24, "2025-01-02 09:00:00")
        decisions = await self.message("/plots")
        self.assertEqual(await self.state.get_state(), PlotFlow.selecting_optimization.state)
        menu = await self.callback(decisions.reply_markup.inline_keyboard[0][0].callback_data)
        self.assertEqual(self.db.get_active_optimization_id(self.user_id), self.first)
        self.assertEqual(await self.state.get_state(), PlotFlow.selecting_plot_type.state)
        buttons = [row[0].callback_data for row in menu.reply_markup.inline_keyboard]
        self.assertEqual(buttons, [
            f"plot_type:{self.first}:{kind}"
            for kind in ("probability", "distribution", "timeline", "all")
        ])
        await self.callback(buttons[-1])
        await self._check_result(3)

    async def test_individual_plots_work_before_first_observation(self):
        self.db.set_active_optimization(self.user_id, self.second)
        for kind in ("probability", "distribution", "timeline"):
            with self.subTest(kind=kind):
                await self.message("/plots")
                self.assertEqual(await self.state.get_state(), PlotFlow.selecting_plot_type.state)
                await self.callback(f"plot_type:{self.second}:{kind}")
                await self._check_result(1)

    async def test_inline_plot_without_chat_goes_to_requester(self):
        async def inline_callback(data):
            return await self._feed(callback_query={
                "id": "request", "chat_instance": "chat", "inline_message_id": "inline",
                "from": {"id": self.user_id, "is_bot": False, "first_name": "User"},
                "data": data,
            })

        menu = await inline_callback(f"plots_for:{self.first}")
        self.assertEqual(menu.chat_id, self.user_id)
        await inline_callback(menu.reply_markup.inline_keyboard[0][0].callback_data)
        await self._check_result(1)

    async def test_foreign_decision_cannot_be_selected_or_plotted(self):
        foreign = self.db.add_optimization("Private", 2)
        self.db.add_variant_by_id(foreign, "Personal")
        await self.message("/plots")
        self.assertIsNone(await self.callback(f"plot_opt:{foreign}"))
        self.assertIsNone(self.db.get_active_optimization_id(self.user_id))
        reply = await self.callback(f"plot_type:{foreign}:timeline")
        self.assertIn("not found", reply.text)
        self.assertNotIn("Private", reply.text)
        await self._check_result(0)

    async def test_send_failure_removes_even_unsent_plots(self):
        await self.callback(f"plots_for:{self.first}")

        def fail_upload(bot, method, **kwargs):
            if isinstance(method, SendPhoto):
                self.assertEqual(len(list(self.directory.iterdir())), 3)
                raise ConnectionError("upload failed")
            return True

        self.bot.session.side_effect = fail_upload
        with self.assertRaisesRegex(ConnectionError, "upload failed"):
            await self.callback(f"plot_type:{self.first}:all")
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertIsNone(await self.state.get_state())

    async def test_render_failure_removes_previous_plot(self):
        await self.callback(f"plots_for:{self.first}")

        def fail_distribution(*args):
            self.assertEqual(len(list(self.directory.iterdir())), 1)
            raise ValueError("distribution unavailable")

        with patch.object(plots, "render_distribution_plot", fail_distribution):
            reply = await self.callback(f"plot_type:{self.first}:all")
        self.assertIn("distribution unavailable", reply.text)
        await self._check_result(0)

    async def test_failed_png_write_removes_partial_file_and_closes_figure(self):
        def fail_save(path, **kwargs):
            Path(path).write_bytes(b"partial")
            raise OSError("no space left")

        figures = plots.plt.get_fignums()
        await self.callback(f"plots_for:{self.first}")
        with patch("matplotlib.figure.Figure.savefig", side_effect=fail_save):
            with self.assertRaisesRegex(OSError, "no space left"):
                await self.callback(f"plot_type:{self.first}:timeline")
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertEqual(plots.plt.get_fignums(), figures)
        self.assertIsNone(await self.state.get_state())

    async def test_deleted_or_empty_decision_returns_error_without_photos(self):
        self.db.set_active_optimization(self.user_id, self.first)
        await self.message("/plots")
        self.db.remove_optimization("Commute", self.user_id)
        reply = await self.callback(f"plot_type:{self.first}:timeline")
        self.assertIn("not found", reply.text)
        await self._check_result(0)

        empty = self.db.add_optimization("Lunch", self.user_id)
        await self.callback(f"plots_for:{empty}")
        reply = await self.callback(f"plot_type:{empty}:distribution")
        self.assertIn("Add at least one option", reply.text)
        await self._check_result(0)

    async def test_plots_without_decisions_starts_setup(self):
        self.db.remove_optimization("Commute", self.user_id)
        self.db.remove_optimization("Coffee", self.user_id)
        await self.message("/plots")
        self.assertEqual(await self.state.get_state(), SetupOptimization.waiting_for_name.state)
