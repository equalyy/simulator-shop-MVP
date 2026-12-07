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


def load_examples(connection):
    scenarios = json.loads((ROOT / "examples/scenarios.json").read_text(encoding="utf-8"))
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        for scenario in scenarios:
            cursor = connection.execute(
                """INSERT INTO games (slug, title, description, cash, weekly_expenses)
                   VALUES (:slug, :title, :description, :cash, :weekly_expenses)
                   ON CONFLICT(slug) DO NOTHING""",
                scenario,
            )
            if cursor.rowcount:
                connection.executemany(
                    """INSERT INTO products
                       (game_id, name, image_key, cost, base_price, base_demand, stock,
                        suggested_quantity, suggested_marketing)
                       VALUES (:game_id, :name, :image_key, :cost, :base_price, :base_demand,
                               :stock, :suggested_quantity, :suggested_marketing)""",
                    [dict(product, game_id=cursor.lastrowid) for product in scenario["products"]],
                )


def initialize(connection):
    connection.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    load_examples(connection)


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


def run_turn(connection, game_id, week, decisions):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        game = connection.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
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
