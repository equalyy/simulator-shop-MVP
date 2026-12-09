import json
import re
import socket
import tempfile
import unittest
from pathlib import Path

from app import LocalServer, create_app
from simulation import connect


class WebTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / "shop.sqlite3"
        self.app = create_app(self.path)
        self.client = self.app.test_client()

    def week_form(self, slug):
        page = self.client.get(f"/scenarios/{slug}").get_data(as_text=True)
        return dict(re.findall(r'name="(csrf_token|generation|quantity_[0-9]+|price_[0-9]+|marketing_[0-9]+)" value="([^"]*)"', page))

    def test_auto_port_binds_another_loopback_port_if_requested_port_is_busy(self):
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            port = occupied.getsockname()[1]
            with LocalServer(port, self.app, auto_port=True) as server:
                self.assertEqual(server.server_address, ("127.0.0.1", server.server_port))
                self.assertNotEqual(server.server_port, port)
                with socket.create_connection(server.server_address, timeout=2):
                    pass
                with socket.create_connection(occupied.getsockname(), timeout=2):
                    pass

    def test_examples_are_visible_on_fresh_launch(self):
        page = self.client.get("/").get_data(as_text=True)
        for text in ["Стартовый магазин", "Дефицит товара", "Керамическая кружка",
                     "Термос из стали", "Холщовый шопер", "120\u00a0000,00\u00a0₽"]:
            self.assertIn(text, page)
        self.assertIn("Отчётов пока нет", self.client.get("/scenarios/starter/report").get_data(as_text=True))

    def test_shortage_report_persists_after_reopening_and_seed_command(self):
        form = self.week_form("shortage")
        url = "/scenarios/shortage/weeks/1"
        first = self.client.post(url, data=form)
        duplicate = self.client.post(url, data=form)
        self.assertEqual((first.status_code, duplicate.status_code), (303, 303))
        self.assertEqual(first.location, duplicate.location)
        reopened = create_app(self.path)
        seed = reopened.test_cli_runner().invoke(args=["seed-examples"])
        self.assertEqual(seed.exit_code, 0, seed.output)
        report = reopened.test_client().get(first.location).get_data(as_text=True)
        self.assertRegex(report, r"Керамическая кружка</th><td>10</td><td>7</td>")
        self.assertIn('<strong class="loss">3</strong>', report)
        self.assertRegex(report, r"350,00[^<]*</td><td>0</td>")
        self.assertIn("К неделе 2", report)

    def test_rejects_missing_or_wrong_csrf(self):
        form = self.week_form("starter")
        url = "/scenarios/starter/weeks/1"
        form.pop("csrf_token")
        self.assertEqual(self.client.post(url, data=form).status_code, 400)
        form["csrf_token"] = "x"
        self.assertEqual(self.client.post(url, data=form).status_code, 400)
        with connect(self.path) as database:
            self.assertEqual(database.execute("SELECT count(*) FROM turns").fetchone()[0], 0)

    def test_invalid_inputs_are_escaped_and_explained(self):
        form = self.week_form("starter")
        form.update(price_1='"><script>alert(1)</script>', quantity_2="2.5", marketing_3="-1")
        response = self.client.post("/scenarios/starter/weeks/1", data=form)
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 422)
        for field in ("price_1", "quantity_2", "marketing_3"):
            self.assertIn(f'aria-describedby="{field}_error"', body)
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertEqual(self.week_form("starter")["quantity_2"], "12")

    def test_budget_error_preserves_input_and_does_not_create_report(self):
        form = self.week_form("starter")
        form["marketing_3"] = "120000"
        response = self.client.post("/scenarios/starter/weeks/1", data=form)
        self.assertEqual(response.status_code, 422)
        body = response.get_data(as_text=True)
        self.assertIn("не хватает", body)
        self.assertIn('name="marketing_3" value="120000"', body)
        self.assertEqual(self.client.get("/scenarios/starter/reports/1").status_code, 404)

    def test_eight_weeks_and_final_history(self):
        charts = {}
        for slug in ("starter", "shortage"):
            with self.subTest(scenario=slug):
                form = self.week_form(slug)
                self.assertEqual(self.client.post(f"/scenarios/{slug}/weeks/2", data=form).status_code, 409)
                for week in range(1, 9):
                    form = self.week_form(slug)
                    response = self.client.post(f"/scenarios/{slug}/weeks/{week}", data=form)
                    self.assertEqual(response.status_code, 303)
                    self.assertTrue(response.location.endswith(f"/reports/{week}"))
                final = self.client.get(f"/scenarios/{slug}/final").get_data(as_text=True)
                self.assertIn("<h1>Итоги игры</h1>", final)
                self.assertIn("8 из 8", final)
                for week in range(1, 9):
                    self.assertIn(f"/scenarios/{slug}/reports/{week}", final)
                graph = re.search(r'id="results-data">(.*?)</script>', final).group(1)
                charts[slug] = json.loads(graph)
                for series in ("revenue", "profit"):
                    self.assertEqual(len(set(charts[slug][series])), 8)
                completed = self.client.get(f"/scenarios/{slug}")
                self.assertEqual(completed.status_code, 200)
                self.assertIn("Игра завершена", completed.get_data(as_text=True))
                self.assertEqual(self.client.post(f"/scenarios/{slug}/weeks/9", data=form).status_code, 409)
        self.assertNotEqual(charts["starter"]["revenue"], charts["shortage"]["revenue"])
        self.assertNotEqual(charts["starter"]["profit"], charts["shortage"]["profit"])

    def test_weekly_plan_fields_can_be_edited_and_drive_results(self):
        first = self.week_form("starter")
        self.assertEqual(self.client.post("/scenarios/starter/weeks/1", data=first).status_code, 303)
        second = self.week_form("starter")
        self.assertEqual(
            (second["quantity_1"], second["price_1"], second["marketing_1"]),
            ("27", "1090,00", "350,00"),
        )
        second.update(quantity_1="0", price_1="1000", marketing_1="0")
        response = self.client.post("/scenarios/starter/weeks/2", data=second)
        self.assertEqual(response.status_code, 303)
        with connect(self.path) as database:
            report = database.execute(
                """SELECT d.quantity, d.price, d.marketing, r.sales, r.revenue
                   FROM decisions d JOIN results r ON r.decision_id = d.id
                   JOIN turns t ON t.id = d.turn_id
                   WHERE t.game_id = 1 AND t.week = 2 AND d.product_id = 1"""
            ).fetchone()
            self.assertEqual(tuple(report), (0, 100000, 0, 2, 200000))
        self.assertEqual(self.week_form("starter")["price_1"], "640,00")

    def test_existing_database_gets_plans_without_rewriting_history(self):
        self.client.post("/scenarios/shortage/weeks/1", data=self.week_form("shortage"))
        with connect(self.path) as database, database:
            saved = database.execute("SELECT * FROM turns").fetchall()
            database.execute("DROP TABLE planned_decisions")
            database.execute("DROP TABLE week_plans")
        reopened = create_app(self.path)
        result = reopened.test_cli_runner().invoke(args=["seed-examples"])
        self.assertEqual(result.exit_code, 0, result.output)
        with connect(self.path) as database:
            self.assertEqual(database.execute("SELECT * FROM turns").fetchall(), saved)
            self.assertEqual(database.execute("SELECT count(*) FROM week_plans").fetchone()[0], 16)
            self.assertEqual(database.execute("SELECT count(*) FROM planned_decisions").fetchone()[0], 42)
        week_two = reopened.test_client().get("/scenarios/shortage").get_data(as_text=True)
        self.assertIn("Пополнение кружек", week_two)
        self.assertIn('name="quantity_4" value="20"', week_two)
