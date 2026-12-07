"""Exact weekly calculations and SQLite persistence."""

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEEKS = 8
MAX_QUANTITY = 1_000_000
MAX_MONEY = 100_000_000_000  # 1 billion rubles, in kopecks


@dataclass(frozen=True)
class Decision:
    quantity: int
    price: int
    marketing: int


@dataclass(frozen=True)
class Result:
    demand: int
    sales: int
    lost_demand: int
    revenue: int
    gross_profit: int
    closing_stock: int


class BudgetError(ValueError):
    def __init__(self, total, available):
        self.shortfall = total - available
        super().__init__("Недостаточно денег на начало недели.")


class WeekConflict(ValueError):
    pass


@contextmanager
def connect(path, *, snapshot=False):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        if snapshot:
            connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


def add_scenario(connection, scenario, products):
    cursor = connection.execute(
        """INSERT INTO games (slug, title, description, cash, initial_cash, weekly_expenses)
           VALUES (:slug, :title, :description, :cash, :cash, :weekly_expenses)""",
        scenario,
    )
    connection.executemany(
        """INSERT INTO products
           (game_id, name, image_key, cost, base_price, base_demand, stock, initial_stock,
            suggested_quantity, suggested_marketing)
           VALUES (:game_id, :name, :image_key, :cost, :base_price, :base_demand,
                   :stock, :stock, :suggested_quantity, :suggested_marketing)""",
        [dict(product, game_id=cursor.lastrowid) for product in products],
    )


def get_game(connection, slug):
    return connection.execute("SELECT * FROM games WHERE slug = ?", (slug,)).fetchone()


def get_scenarios(connection):
    return connection.execute("SELECT * FROM games ORDER BY id").fetchall()


def load_examples(connection):
    scenarios = json.loads((ROOT / "examples/scenarios.json").read_text(encoding="utf-8"))
    weekly_plans = json.loads((ROOT / "examples/weekly_plans.json").read_text(encoding="utf-8"))
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        for scenario in scenarios:
            slug = scenario["slug"]
            game = get_game(connection, slug)
            if game is None:
                add_scenario(connection, scenario, scenario["products"])
                game = get_game(connection, slug)
            add_week_plans(connection, game["id"], weekly_plans.get(slug, []))


def add_week_plans(connection, game_id, plans):
    products = {p["image_key"]: p["id"] for p in get_products(connection, game_id)}
    for plan in plans:
        cursor = connection.execute(
            """INSERT INTO week_plans (game_id, week, title, note)
               VALUES (?, ?, ?, ?) ON CONFLICT(game_id, week) DO NOTHING""",
            (game_id, plan["week"], plan["title"], plan["note"]),
        )
        if cursor.rowcount:
            decisions = plan.get("decisions", {})
            connection.executemany(
                """INSERT INTO planned_decisions (plan_id, product_id, quantity, price, marketing)
                   VALUES (:plan_id, :product_id, :quantity, :price, :marketing)""",
                [dict(decision, plan_id=cursor.lastrowid, product_id=products[key])
                 for key, decision in decisions.items() if key in products],
            )


def get_week_plan(connection, game_id, week):
    plan = connection.execute(
        "SELECT * FROM week_plans WHERE game_id = ? AND week = ?", (game_id, week)
    ).fetchone()
    if plan is None:
        return None, {}
    decisions = connection.execute(
        "SELECT product_id, quantity, price, marketing FROM planned_decisions WHERE plan_id = ?",
        (plan["id"],),
    )
    return plan, {row["product_id"]: Decision(row["quantity"], row["price"], row["marketing"])
                  for row in decisions}


def initialize(connection):
    connection.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(games)")}
        if "generation" not in columns:
            connection.execute(
                "ALTER TABLE games ADD COLUMN generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0)"
            )
            connection.execute(
                "ALTER TABLE games ADD COLUMN initial_cash INTEGER NOT NULL DEFAULT 0 CHECK (initial_cash >= 0)"
            )
            connection.execute(
                """UPDATE games SET initial_cash = COALESCE(
                       (SELECT opening_cash FROM turns WHERE game_id = games.id AND week = 1), cash
                   )"""
            )
            connection.execute(
                "ALTER TABLE products ADD COLUMN initial_stock INTEGER NOT NULL DEFAULT 0 CHECK (initial_stock >= 0)"
            )
            # Reverse week one's stock equation using its saved decision and result.
            connection.execute(
                """UPDATE products SET initial_stock = COALESCE(
                       (SELECT r.closing_stock + r.sales - d.quantity
                        FROM decisions d JOIN results r ON r.decision_id = d.id
                        JOIN turns t ON t.id = d.turn_id
                        WHERE d.product_id = products.id AND t.week = 1), stock
                   )"""
            )
    load_examples(connection)


def reset_game(connection, game_id, generation, week):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        change = connection.execute(
            """UPDATE games SET cash = initial_cash, current_week = 1, generation = generation + 1
               WHERE id = ? AND generation = ? AND current_week = ?""",
            (game_id, generation, week),
        )
        if not change.rowcount:
            raise WeekConflict("Игра изменилась. Откройте подтверждение сброса заново.")
        connection.execute(
            """DELETE FROM results WHERE decision_id IN
                   (SELECT d.id FROM decisions d JOIN turns t ON t.id = d.turn_id WHERE t.game_id = ?)""",
            (game_id,),
        )
        connection.execute(
            "DELETE FROM decisions WHERE turn_id IN (SELECT id FROM turns WHERE game_id = ?)", (game_id,)
        )
        connection.execute("DELETE FROM turns WHERE game_id = ?", (game_id,))
        connection.execute("UPDATE products SET stock = initial_stock WHERE game_id = ?", (game_id,))


def get_products(connection, game_id):
    return connection.execute(
        "SELECT * FROM products WHERE game_id = ? ORDER BY id", (game_id,)
    ).fetchall()


def get_turns(connection, game_id):
    return connection.execute(
        "SELECT * FROM turns WHERE game_id = ? ORDER BY week", (game_id,)
    ).fetchall()


def get_report(connection, turn_id):
    return connection.execute(
        """SELECT p.name, d.quantity, d.price, d.marketing, r.*
           FROM decisions d JOIN products p ON p.id = d.product_id
           JOIN results r ON r.decision_id = d.id
           WHERE d.turn_id = ? ORDER BY p.id""",
        (turn_id,),
    ).fetchall()


def totals(game, products, turns):
    return {
        "cash": game["cash"],
        "revenue": sum(turn["revenue"] for turn in turns),
        "profit": sum(turn["profit"] for turn in turns),
        "inventory": sum(product["stock"] * product["cost"] for product in products),
    }


def calculate_result(product, decision):
    if decision.price <= 0:
        raise ValueError("Цена должна быть больше нуля.")
    # 0.02 × marketing in rubles = marketing in kopecks / 5000.
    # Combine both fractions before flooring, including at the demand cap.
    price_term = product["base_demand"] * product["base_price"]
    numerator = price_term * 5000 + decision.marketing * decision.price
    demand = min(numerator // (5000 * decision.price), 5 * product["base_demand"])
    available = product["stock"] + decision.quantity
    sales = min(demand, available)
    return Result(
        demand=demand,
        sales=sales,
        lost_demand=demand - sales,
        revenue=decision.price * sales,
        gross_profit=(decision.price - product["cost"]) * sales,
        closing_stock=available - sales,
    )


def parse_decisions(products, fields):
    decisions = {}
    errors = {}

    def read(field, pattern, message, parse, minimum, maximum):
        raw = fields.get(field, "").strip()
        if not re.fullmatch(pattern, raw):
            errors[field] = message
            return 0
        value = parse(raw)
        if not minimum <= value <= maximum:
            errors[field] = message
        return value

    for product in products:
        key = product["id"]
        quantity = read(f"quantity_{key}", r"[0-9]{1,7}", "Целое число от 0 до 1 000 000.",
                        int, 0, MAX_QUANTITY)
        price = read(f"price_{key}", r"[0-9]{1,10}(?:[.,][0-9]{1,2})?",
                     "От 0,01 до 1 000 000 000 ₽, до двух знаков после запятой.",
                     to_kopecks, 1, MAX_MONEY)
        marketing = read(f"marketing_{key}", r"[0-9]{1,10}(?:[.,][0-9]{1,2})?",
                         "От 0 до 1 000 000 000 ₽, до двух знаков после запятой.",
                         to_kopecks, 0, MAX_MONEY)
        decisions[key] = Decision(quantity, price, marketing)
    return decisions, errors


def to_kopecks(raw):
    whole, _, fraction = raw.replace(",", ".").partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def run_turn(connection, game_id, week, decisions, *, generation=0):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        game = connection.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
        if game["generation"] != generation:
            raise WeekConflict("Игра была сброшена. Откройте текущую неделю.")
        existing = connection.execute(
            "SELECT id FROM turns WHERE game_id = ? AND week = ?", (game_id, week)
        ).fetchone()
        if existing:
            return existing["id"]
        if not 1 <= week <= WEEKS or week != game["current_week"]:
            raise WeekConflict("Эта неделя недоступна. Откройте текущую неделю.")
        products = get_products(connection, game_id)
        if set(decisions) != {product["id"] for product in products}:
            raise ValueError("Заполните решения для всех товаров.")
        purchases = 0
        marketing = 0
        results = {}
        for product in products:
            key = product["id"]
            decision = decisions[key]
            if not (0 <= decision.quantity <= MAX_QUANTITY and 1 <= decision.price <= MAX_MONEY
                    and 0 <= decision.marketing <= MAX_MONEY):
                raise ValueError("Проверьте значения в решениях.")
            purchases += product["cost"] * decision.quantity
            marketing += decision.marketing
            results[key] = calculate_result(product, decision)
        expenses = game["weekly_expenses"]
        outflow = purchases + marketing + expenses
        if outflow > game["cash"]:
            raise BudgetError(outflow, game["cash"])
        revenue = sum(result.revenue for result in results.values())
        profit = sum(result.gross_profit for result in results.values()) - marketing - expenses
        cash = game["cash"] - outflow + revenue
        inventory = sum(product["cost"] * results[product["id"]].closing_stock for product in products)
        turn = connection.execute(
            """INSERT INTO turns
               (game_id, week, opening_cash, closing_cash, purchases, marketing,
                fixed_expenses, revenue, profit, inventory_value)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (game_id, week, game["cash"], cash, purchases, marketing, expenses, revenue, profit, inventory),
        )
        for key, result in results.items():
            decision = decisions[key]
            row = connection.execute(
                """INSERT INTO decisions (turn_id, product_id, quantity, price, marketing)
                   VALUES (?, ?, ?, ?, ?)""",
                (turn.lastrowid, key, decision.quantity, decision.price, decision.marketing),
            )
            connection.execute(
                """INSERT INTO results (decision_id, demand, sales, lost_demand, revenue,
                                        gross_profit, closing_stock)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (row.lastrowid, result.demand, result.sales, result.lost_demand, result.revenue,
                 result.gross_profit, result.closing_stock),
            )
            connection.execute("UPDATE products SET stock = ? WHERE id = ?", (result.closing_stock, key))
        connection.execute(
            "UPDATE games SET cash = ?, current_week = ? WHERE id = ?", (cash, week + 1, game_id)
        )
        return turn.lastrowid
