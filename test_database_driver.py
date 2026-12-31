import unittest
from database_driver import DatabaseDriver

class TestDatabaseDriver(unittest.TestCase):
    def setUp(self):
        # Use an in-memory SQLite database for testing
        self.db = DatabaseDriver(db_name=":memory:")

    def tearDown(self):
        self.db.close()

    def test_add_and_get_optimizations(self):
        user_id = 1
        opt_name = "Test Optimization"
        self.db.add_optimization(opt_name, user_id)
        optimizations = self.db.get_optimizations(user_id)
        self.assertEqual(len(optimizations), 1)
        self.assertEqual(optimizations[0][0], opt_name)

    def test_add_optimization_new_and_existing_user(self):
        telegram_user_id = 12345
        optimization_name_A = "Optimization A"
        optimization_name_B = "Optimization B"

        # First call: user does not exist, so new user should be inserted.
        self.db.add_optimization(optimization_name_A, telegram_user_id)
        optimizations = self.db.get_optimizations(telegram_user_id)
        self.assertEqual(len(optimizations), 1)
        self.assertEqual(optimizations[0][0], optimization_name_A)
        
        # Second call with same telegram_user_id: user exists, so branch should re-use existing user.
        self.db.add_optimization(optimization_name_B, telegram_user_id)
        optimizations = self.db.get_optimizations(telegram_user_id)
        self.assertEqual(len(optimizations), 2)
        names = [opt[0] for opt in optimizations]
        self.assertIn(optimization_name_B, names)

    def test_remove_optimization(self):
        user_id = 1
        opt_name = "Optimization To Remove"
        self.db.add_optimization(opt_name, user_id)
        # Ensure the optimization exists
        optimizations = self.db.get_optimizations(user_id)
        self.assertTrue(any(opt[0] == opt_name for opt in optimizations))
        # Remove the optimization
        self.db.remove_optimization(opt_name, user_id)
        optimizations_after = self.db.get_optimizations(user_id)
        self.assertFalse(any(opt[0] == opt_name for opt in optimizations_after))

    def test_add_and_get_variant(self):
        user_id = 1
        opt_name = "Optimization With Variant"
        variant_name = "Variant A"
        # First add an optimization
        self.db.add_optimization(opt_name, user_id)
        # Now add a variant
        self.db.add_variant(opt_name, variant_name, user_id)
        variants = self.db.get_variants(opt_name, user_id)
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0][0], variant_name)

    def test_get_all_optimizations(self):
        # This test doesn't filter by user so we can test across multiple users
        self.db.add_optimization("User1 Optimization", 1)
        self.db.add_optimization("User2 Optimization", 2)
        all_opts = self.db.get_all_optimizations()
        self.assertEqual(len(all_opts), 2)
    
    def test_get_optimization_name(self):
        user_id = 1
        opt_name = "Test Optimization Name"
        # Add an optimization for the user.
        self.db.add_optimization(opt_name, user_id)
        # Retrieve the list of optimizations. Each record is (optimization_name, change_datetime, id).
        optimizations = self.db.get_optimizations(user_id)
        self.assertTrue(len(optimizations) > 0, "No optimizations found for the user.")
        
        # Get the optimization_id from the first record.
        optimization_id = optimizations[0][2]
        # Call get_optimization_name using that ID.
        retrieved_name = self.db.get_optimization_name(optimization_id)
        self.assertEqual(retrieved_name, opt_name)

    def test_optimization_config_defaults_and_overrides(self):
        user_id = 1
        optimization_id = self.db.add_optimization(
            "Configured Optimization",
            user_id,
            metric_type="time",
            objective="maximize",
            recency_days=180,
            rho=2.5,
        )

        config = self.db.get_optimization_config(optimization_id, user_id=user_id)

        self.assertEqual(config["metric_type"], "time")
        self.assertEqual(config["objective"], "maximize")
        self.assertEqual(config["recency_days"], 180)
        self.assertEqual(config["rho"], 2.5)

    def test_active_optimization(self):
        user_id = 1
        optimization_id = self.db.add_optimization("Active Optimization", user_id)

        self.db.set_active_optimization(user_id, optimization_id)

        self.assertEqual(self.db.get_active_optimization_id(user_id), optimization_id)

    def test_switch_only_clears_the_users_previous_recommendation(self):
        first = self.db.add_optimization("First", 1)
        second = self.db.add_optimization("Second", 1)
        other = self.db.add_optimization("Other", 2)
        option = self.db.add_variant_by_id(first, "A")
        other_option = self.db.add_variant_by_id(other, "B")
        self.assertTrue(self.db.set_active_optimization(1, first))
        self.db.set_pending_recommendation(1, first, option)
        self.db.set_pending_recommendation(2, other, other_option)

        self.assertFalse(self.db.set_active_optimization(1, other))
        self.assertEqual(self.db.get_active_optimization_id(1), first)
        self.assertTrue(self.db.set_active_optimization(1, first))
        self.assertEqual(self.db.get_pending_recommendation(1)["variant_id"], option)

        self.assertTrue(self.db.set_active_optimization(1, second))
        self.assertIsNone(self.db.get_pending_recommendation(1))
        self.db.set_active_optimization(1, first)
        self.assertIsNone(self.db.get_pending_recommendation(1))
        self.assertEqual(self.db.get_pending_recommendation(2)["variant_id"], other_option)

    def test_pending_recommendation(self):
        user_id = 1
        optimization_id = self.db.add_optimization("Pending Optimization", user_id)
        variant_id = self.db.add_variant_by_id(optimization_id, "Variant A")

        self.db.set_pending_recommendation(user_id, optimization_id, variant_id)
        pending = self.db.get_pending_recommendation(user_id)

        self.assertEqual(pending["optimization_id"], optimization_id)
        self.assertEqual(pending["variant_id"], variant_id)
        self.assertEqual(pending["optimization_name"], "Pending Optimization")
        self.assertEqual(pending["variant_name"], "Variant A")

        self.db.clear_pending_recommendation(user_id)
        self.assertIsNone(self.db.get_pending_recommendation(user_id))

    def test_ignore_invalid_and_legacy_pending_recommendations(self):
        current = self.db.add_optimization("Current", 1)
        previous = self.db.add_optimization("Previous", 1)
        self.db.add_optimization("Other", 2)
        option = self.db.add_variant_by_id(current, "A")
        old_option = self.db.add_variant_by_id(previous, "B")
        self.db.set_active_optimization(1, current)
        self.db.set_pending_recommendation(1, current, option)
        self.db.set_pending_recommendation(1, previous, old_option)
        self.assertEqual(self.db.get_pending_recommendation(1)["variant_id"], option)

        # Older databases may already contain recommendations with inconsistent IDs.
        for decision, variant in [(previous, old_option), (current, old_option)]:
            with self.subTest(decision=decision, variant=variant):
                self.db.conn.execute(
                    "UPDATE pending_recommendation SET optimization_id = ?, variant_id = ?",
                    (decision, variant)
                )
                self.assertIsNone(self.db.get_pending_recommendation(1))
        self.db.conn.execute(
            "INSERT INTO pending_recommendation (telegram_user_id, optimization_id, variant_id) "
            "VALUES (?, ?, ?)", (2, current, option)
        )
        self.assertIsNone(self.db.get_pending_recommendation(2))

    def test_sample_by_ids(self):
        user_id = 1
        optimization_id = self.db.add_optimization("Sample Optimization", user_id)
        variant_id = self.db.add_variant_by_id(optimization_id, "Variant A")

        self.db.add_sample_by_ids(
            optimization_id,
            variant_id,
            12.5,
            change_datetime="2025-01-01 08:00:00",
        )
        samples = self.db.get_samples_for_optimization_id(optimization_id)

        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0][2], variant_id)
        self.assertEqual(samples[0][3], "Variant A")
        self.assertEqual(samples[0][4], 12.5)

    def test_log_requires_active_owned_decision_and_matching_option(self):
        previous = self.db.add_optimization("Previous", 1)
        current = self.db.add_optimization("Current", 1)
        old_option = self.db.add_variant_by_id(previous, "A")
        option = self.db.add_variant_by_id(current, "B")
        alternative = self.db.add_variant_by_id(current, "C")
        self.db.set_active_optimization(1, current)
        self.db.set_pending_recommendation(1, current, option)

        save = self.db.add_sample_for_active_optimization
        self.assertFalse(save(1, previous, old_option, 42))
        self.assertFalse(save(1, current, old_option, 42))
        self.assertFalse(save(2, current, option, 42))
        self.assertFalse(save(1, current, 999, 42))
        self.assertEqual(self.db.get_samples_for_optimization_id(previous), [])
        self.assertEqual(self.db.get_samples_for_optimization_id(current), [])
        self.assertEqual(self.db.get_pending_recommendation(1)["variant_id"], option)

        self.assertTrue(save(1, current, alternative, 12.5))
        self.assertIsNone(self.db.get_pending_recommendation(1))
        samples = self.db.get_samples_for_optimization_id(current)
        self.assertEqual([row[2:5] for row in samples], [(alternative, "C", 12.5)])

    def test_remove_variant_by_id_rechecks_active_decision_and_owner(self):
        first = self.db.add_optimization("First", 1)
        second = self.db.add_optimization("Second", 1)
        option = self.db.add_variant_by_id(first, "A")
        self.db.add_sample_by_ids(first, option, 12)
        self.db.set_active_optimization(1, second)
        self.assertFalse(self.db.remove_variant_by_id(first, option, 1))
        self.assertFalse(self.db.remove_variant_by_id(second, option, 1))

        # A stale setting alone must not confer ownership.
        self.db.add_optimization("Other", 2)
        self.db.conn.execute("INSERT INTO user_settings VALUES (?, ?)", (2, first))
        self.assertFalse(self.db.remove_variant_by_id(first, option, 2))
        self.assertFalse(self.db.add_sample_for_active_optimization(2, first, option, 73))
        self.assertEqual(len(self.db.get_samples_for_optimization_id(first)), 1)

        self.db.set_active_optimization(1, first)
        self.db.set_pending_recommendation(1, first, option)
        self.assertTrue(self.db.remove_variant_by_id(first, option, 1))
        self.assertIsNone(self.db.get_variant(option))
        self.assertIsNone(self.db.conn.execute("SELECT id FROM optimization_samples").fetchone())
        self.assertIsNone(self.db.conn.execute("SELECT variant_id FROM pending_recommendation").fetchone())
        self.assertFalse(self.db.remove_variant_by_id(first, option, 1))

if __name__ == "__main__":
    unittest.main()
