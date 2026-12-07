import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
import simulation as sim


class ScenarioManagementTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / "shop.sqlite3"
        self.app = create_app(self.path)
        self.client = self.app.test_client()

    def fields(self, path):
        page = self.client.get(path).get_data(as_text=True)
        return dict(re.findall(r'name="([a-z0-9_]+)" value="([^"]*)"', page))

    def submit(self, slug, week=1):
        return self.client.post(f"/scenarios/{slug}/weeks/{week}", data=self.fields(f"/scenarios/{slug}"))

    def test_scenario_switch_keeps_tab_and_available_report_week(self):
        for slug in ("starter", "shortage"):
            self.assertEqual(self.submit(slug).status_code, 303)
        for tab in ("final", "rules", "reports/1"):
            starter = self.client.get(f"/scenarios/starter/{tab}").get_data(as_text=True)
            self.assertIn(f'href="/scenarios/shortage/{tab}">Дефицит товара</a>', starter)
            shortage = self.client.get(f"/scenarios/shortage/{tab}").get_data(as_text=True)
            self.assertIn(f'href="/scenarios/starter/{tab}">Стартовый магазин</a>', shortage)
        self.submit("starter", 2)
        report = self.client.get("/scenarios/starter/reports/2").get_data(as_text=True)
        self.assertIn('href="/scenarios/shortage/report">Дефицит товара</a>', report)

    def test_reset_restores_completed_game_and_rejects_stale_forms(self):
        old_form = self.fields("/scenarios/starter")
        for week in range(1, sim.WEEKS + 1):
            self.assertEqual(self.submit("starter", week).status_code, 303)
        self.assertEqual(self.submit("shortage").status_code, 303)
        reset_url = "/scenarios/starter/reset"
        with patch("app.time.time_ns", return_value=1_000_000_000):
            confirmation = self.fields(reset_url)
            too_early = self.client.post(reset_url, data=confirmation)
        self.assertEqual(too_early.status_code, 400)
        self.assertIn("Подождите две секунды", too_early.get_data(as_text=True))
        self.assertEqual(self.client.get("/scenarios/starter/reports/8").status_code, 200)
        with patch("app.time.time_ns", return_value=3_000_000_000):
            response = self.client.post(reset_url, data=confirmation, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Игра сброшена", response.get_data(as_text=True))
        self.assertEqual(self.client.post("/scenarios/starter/weeks/1", data=old_form).status_code, 409)
        self.assertEqual(self.client.post(reset_url, data=confirmation).status_code, 409)
        self.assertEqual(self.client.get("/scenarios/starter/reports/1").status_code, 404)
        self.assertEqual(self.client.get("/scenarios/shortage/reports/1").status_code, 200)
        with sim.connect(self.path) as database:
            starter = sim.get_game(database, "starter")
            self.assertEqual((starter["current_week"], starter["cash"]), (1, 12_000_000))
            self.assertEqual([p["stock"] for p in sim.get_products(database, starter["id"])], [24, 14, 20])
            for table in ("decisions", "results"):
                # Only the other scenario's three rows remain.
                self.assertEqual(database.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 3)
        self.assertEqual(self.submit("starter").status_code, 303)

    def test_reset_confirmation_expires_when_a_new_week_is_played(self):
        self.submit("starter")
        url = "/scenarios/starter/reset"
        confirmation = self.fields(url)
        self.submit("starter", 2)
        self.assertEqual(self.client.post(url, data=confirmation).status_code, 409)
        self.assertEqual(self.client.get("/scenarios/starter/reports/2").status_code, 200)

    def test_old_database_migration_recovers_initial_cash_and_stock(self):
        self.submit("starter")
        self.submit("starter", 2)
        with sim.connect(self.path) as database, database:
            database.execute("ALTER TABLE games DROP COLUMN generation")
            database.execute("ALTER TABLE games DROP COLUMN initial_cash")
            database.execute("ALTER TABLE products DROP COLUMN initial_stock")
        create_app(self.path)
        with sim.connect(self.path) as database:
            game = sim.get_game(database, "starter")
            self.assertEqual(game["current_week"], 3)
            self.assertEqual(len(sim.get_turns(database, game["id"])), 2)
            self.assertEqual(game["initial_cash"], 12_000_000)
            self.assertEqual([p["initial_stock"] for p in sim.get_products(database, game["id"])], [24, 14, 20])
            sim.reset_game(database, game["id"], game["generation"], 3)
            self.assertEqual(sim.get_game(database, "starter")["cash"], 12_000_000)


class CsvImportTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / "shop.sqlite3"
        self.client = create_app(self.path).test_client()
        self.url = "/scenarios/starter/import"
        self.scenarios = (sim.ROOT / "examples/scenarios.csv").read_bytes()
        self.products = (sim.ROOT / "examples/products.csv").read_bytes()
        self.client.get(self.url)
        with self.client.session_transaction() as session:
            self.token = session["csrf"]

    def upload(self, scenarios=None, products=None, *, valid_token=True):
        return self.client.post(self.url, data={
            "csrf_token": self.token if valid_token else "invalid",
            "scenarios": (io.BytesIO(self.scenarios if scenarios is None else scenarios), "scenarios.csv"),
            "products": (io.BytesIO(self.products if products is None else products), "products.csv"),
        }, follow_redirects=True)

    def test_templates_download_and_import_without_duplicate_working_records(self):
        for filename, fixture in (("scenarios.csv", self.scenarios), ("products.csv", self.products)):
            with self.client.get(f"/examples/templates/{filename}") as response:
                self.assertTrue(response.headers["Content-Disposition"].startswith("attachment;"))
                self.assertEqual(response.data, fixture)
        first = self.upload()
        self.assertEqual(first.status_code, 200)
        self.assertIn("Добавлено сценариев: 1, товаров: 3", first.get_data(as_text=True))
        with sim.connect(self.path) as database:
            game = sim.get_game(database, "office")
            products = sim.get_products(database, game["id"])
            decisions = {p["id"]: sim.Decision(0, p["base_price"], 0) for p in products}
            sim.run_turn(database, game["id"], 1, decisions)
        duplicate = self.upload()
        self.assertIn("Пропущено дублей: 4", duplicate.get_data(as_text=True))
        with sim.connect(self.path) as database:
            game = sim.get_game(database, "office")
            self.assertEqual(game["current_week"], 2)
            self.assertEqual(len(sim.get_products(database, game["id"])), 3)
            self.assertEqual(len(sim.get_turns(database, game["id"])), 1)
        self.assertIn("Блокнот", self.client.get("/scenarios/office").get_data(as_text=True))

    def test_repeated_csv_rows_do_not_add_duplicates(self):
        duplicate_row = self.products.decode("utf-8-sig").splitlines()[1].replace("Блокнот", "блокнот")
        response = self.upload(products=self.products + (duplicate_row + "\n").encode())
        self.assertEqual(response.status_code, 200)
        self.assertIn("Добавлено сценариев: 1, товаров: 3", response.get_data(as_text=True))
        self.assertIn("Пропущено дублей: 1", response.get_data(as_text=True))

    def test_invalid_encoding_bad_number_wrong_columns_and_unknown_scenario(self):
        for products, message in (
            (b"\xff", "UTF-8"),
            (self.products.replace(b"160,00", b"-160,00"), "строка 2"),
            (self.products.replace(b"base_price", b"unknown", 1), "строка 1"),
            (self.products.replace(b"office;", b"other;", 1), "код other отсутствует"),
        ):
            with self.subTest(message=message):
                response = self.upload(products=products)
                self.assertEqual(response.status_code, 422)
                self.assertIn(message, response.get_data(as_text=True))
        self.assertEqual(self.client.get("/scenarios/office").status_code, 404)

    def test_conflict_prevents_partial_import(self):
        self.assertEqual(self.upload().status_code, 200)
        scenario = self.scenarios.decode("utf-8-sig").splitlines()[1]
        scenarios = self.scenarios + (scenario.replace("office;", "another;", 1) + "\n").encode()
        entries = self.products.decode("utf-8-sig").splitlines()[1:]
        extra = "\n".join(row.replace("office;", "another;", 1) for row in entries) + "\n"
        products = self.products.replace(b"160,00", b"165,00") + extra.encode()
        response = self.upload(scenarios=scenarios, products=products)
        self.assertEqual(response.status_code, 422)
        self.assertIn("товар отличается от сохранённого", response.get_data(as_text=True))
        self.assertEqual(self.client.get("/scenarios/another").status_code, 404)

    def test_csv_import_requires_csrf(self):
        self.assertEqual(self.upload(valid_token=False).status_code, 400)
        self.assertEqual(self.client.get("/scenarios/office").status_code, 404)


if __name__ == "__main__":
    unittest.main()
