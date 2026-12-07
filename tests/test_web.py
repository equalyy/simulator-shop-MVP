import re
import tempfile
import unittest
from pathlib import Path

from app import create_app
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
        form = self.week_form("starter")
        self.assertEqual(self.client.post("/scenarios/starter/weeks/2", data=form).status_code, 409)
        for week in range(1, 9):
            form = self.week_form("starter")
            response = self.client.post(f"/scenarios/starter/weeks/{week}", data=form)
            self.assertEqual(response.status_code, 303)
            self.assertTrue(response.location.endswith(f"/reports/{week}"))
        final = self.client.get("/scenarios/starter/final").get_data(as_text=True)
        self.assertIn("<h1>Итоги игры</h1>", final)
        self.assertIn("8 из 8", final)
        for week in range(1, 9):
            self.assertIn(f"/scenarios/starter/reports/{week}", final)
        completed = self.client.get("/")
        self.assertEqual(completed.status_code, 200)
        self.assertIn("Игра завершена", completed.get_data(as_text=True))
        self.assertEqual(self.client.post("/scenarios/starter/weeks/9", data=form).status_code, 409)
