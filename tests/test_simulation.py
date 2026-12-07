import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import simulation as sim


class CalculationTests(unittest.TestCase):
    def setUp(self):
        self.product = {"cost": 5_000, "base_price": 10_000, "base_demand": 10, "stock": 2}

    def test_acceptance_shortage(self):
        result = sim.calculate_result(self.product, sim.Decision(5, 10_000, 0))
        self.assertEqual(result, sim.Result(10, 7, 3, 70_000, 35_000, 0))

    def test_floors_after_adding_both_terms(self):
        self.product.update(base_demand=1, base_price=6_000)
        result = sim.calculate_result(self.product, sim.Decision(0, 10_000, 2_000))
        self.assertEqual(result.demand, 1)
        result = sim.calculate_result(self.product, sim.Decision(0, 10_000, 1_999))
        self.assertEqual(result.demand, 0)

    def test_limits_demand_even_with_heavy_promotion(self):
        self.product["stock"] = 100
        result = sim.calculate_result(self.product, sim.Decision(0, 1, 100_000))
        self.assertEqual((result.demand, result.sales, result.closing_stock), (50, 50, 50))

    def test_zero_price_rejected_explicitly(self):
        with self.assertRaisesRegex(ValueError, "Цена"):
            sim.calculate_result(self.product, sim.Decision(0, 0, 0))

    def test_parses_rubles_and_kopecks_exactly(self):
        products = [{"id": 42}]
        fields = {"quantity_42": "5", "price_42": "100,01", "marketing_42": "0.4"}
        decisions, errors = sim.parse_decisions(products, fields)
        self.assertEqual(errors, {})
        self.assertEqual(decisions, {42: sim.Decision(5, 10_001, 40)})

    def test_invalid_values_are_reported_by_field(self):
        products = [{"id": 42}]
        fields = {"quantity_42": "1.5", "price_42": "0", "marketing_42": "1,005"}
        _, errors = sim.parse_decisions(products, fields)
        self.assertEqual(set(errors), set(fields))


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.path = Path(self.workspace.name) / "shop.sqlite3"
        self.context = sim.connect(self.path)
        self.database = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)
        sim.initialize(self.database)

    def game(self, slug="starter"):
        return self.database.execute("SELECT * FROM games WHERE slug = ?", (slug,)).fetchone()

    def decisions(self, game_id):
        return {
            p["id"]: sim.Decision(p["suggested_quantity"], p["base_price"], p["suggested_marketing"])
            for p in sim.get_products(self.database, game_id)
        }

    def test_acceptance_cash_and_profit_with_one_product(self):
        with self.database:
            game_cursor = self.database.execute(
                """INSERT INTO games (slug, title, description, cash, weekly_expenses)
                   VALUES ('test', 'Тест', '', 100000, 0)"""
            )
            game_id = game_cursor.lastrowid
            product_cursor = self.database.execute(
                """INSERT INTO products
                   (game_id, name, image_key, cost, base_price, base_demand, stock,
                    suggested_quantity, suggested_marketing)
                   VALUES (?, 'Тестовый товар', 'mug', 5000, 10000, 10, 2, 5, 0)""",
                (game_id,),
            )
        sim.run_turn(self.database, game_id, 1, {product_cursor.lastrowid: sim.Decision(5, 10_000, 0)})
        turn, = sim.get_turns(self.database, game_id)
        self.assertEqual((turn["closing_cash"], turn["profit"], turn["inventory_value"]), (145_000, 35_000, 0))

    def test_rejects_combined_over_budget_without_changing_any_record(self):
        game = self.game()
        products = sim.get_products(self.database, game["id"])
        # Each line is individually affordable, but all three together exceed opening cash.
        decisions = {
            p["id"]: sim.Decision(0, p["base_price"], 4_000_000) for p in products
        }
        with self.assertRaises(sim.BudgetError) as failure:
            sim.run_turn(self.database, game["id"], 1, decisions)
        self.assertEqual(failure.exception.shortfall, game["weekly_expenses"])
        self.assertEqual(self.game(), game)
        self.assertEqual(sim.get_products(self.database, game["id"]), products)
        self.assertEqual(sim.get_turns(self.database, game["id"]), [])
        self.assertEqual(self.database.execute("SELECT count(*) FROM decisions").fetchone()[0], 0)
        self.assertEqual(self.database.execute("SELECT count(*) FROM results").fetchone()[0], 0)

    def test_allows_spending_exact_balance_and_records_negative_profit(self):
        game = self.game()
        products = sim.get_products(self.database, game["id"])
        decisions = {p["id"]: sim.Decision(0, 1, 0) for p in products}
        first = products[0]["id"]
        decisions[first] = sim.Decision(0, 1, game["cash"] - game["weekly_expenses"])
        sim.run_turn(self.database, game["id"], 1, decisions)
        turn, = sim.get_turns(self.database, game["id"])
        self.assertEqual(turn["closing_cash"], turn["revenue"])
        self.assertLess(turn["profit"], 0)

    def test_rolls_back_after_database_failure_mid_turn(self):
        game = self.game()
        products = sim.get_products(self.database, game["id"])
        self.database.execute(
            """CREATE TEMP TRIGGER fail_second_update BEFORE UPDATE ON products
               WHEN OLD.id = 2 BEGIN SELECT RAISE(ABORT, 'test failure'); END"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            sim.run_turn(self.database, game["id"], 1, self.decisions(game["id"]))
        self.assertEqual(sim.get_products(self.database, game["id"]), products)
        self.assertEqual(sim.get_turns(self.database, game["id"]), [])
        self.assertEqual(self.game(), game)

    def test_concurrent_retries_persist_one_turn(self):
        game_id = self.game()["id"]
        decisions = self.decisions(game_id)
        ready = threading.Barrier(2, timeout=5)

        def submit():
            with sim.connect(self.path) as connection:
                ready.wait()
                return sim.run_turn(connection, game_id, 1, decisions)

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(submit)
            second = executor.submit(submit)
            self.assertEqual(first.result(timeout=10), second.result(timeout=10))
        turn, = sim.get_turns(self.database, game_id)
        self.assertEqual(len(sim.get_report(self.database, turn["id"])), 3)
        self.assertEqual(self.game()["current_week"], 2)

    def test_rejects_future_week(self):
        game_id = self.game()["id"]
        with self.assertRaises(sim.WeekConflict):
            sim.run_turn(self.database, game_id, 2, self.decisions(game_id))
        self.assertEqual(self.game()["current_week"], 1)

    def test_seed_command_is_idempotent_and_preserves_progress(self):
        game_id = self.game()["id"]
        sim.run_turn(self.database, game_id, 1, self.decisions(game_id))
        products = sim.get_products(self.database, game_id)
        sim.load_examples(self.database)
        sim.load_examples(self.database)
        self.assertEqual(self.database.execute("SELECT count(*) FROM games").fetchone()[0], 2)
        self.assertEqual(self.database.execute("SELECT count(*) FROM products").fetchone()[0], 6)
        self.assertEqual(sim.get_products(self.database, game_id), products)
        self.assertEqual(self.game()["current_week"], 2)
        self.assertEqual(self.game("shortage")["current_week"], 1)
