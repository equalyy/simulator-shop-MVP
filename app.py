"""Локальный симулятор интернет-магазина."""

import argparse
import hmac
import os
import secrets
import threading
import webbrowser
from pathlib import Path

import click
from flask import (
    Flask, abort, redirect, render_template, request, session, url_for,
)
from werkzeug.serving import make_server

import simulation as sim


def money(value):
    rubles, kopecks = divmod(abs(value), 100)
    grouped = f"{rubles:,}".replace(",", "\u00a0")
    sign = "−" if value < 0 else ""
    return f"{sign}{grouped},{kopecks:02d}\u00a0₽"


def input_money(value):
    return f"{value // 100},{value % 100:02d}"


def create_app(database=None):
    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=Path(database or Path(app.instance_path) / "shop.sqlite3"),
        SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
        SESSION_COOKIE_SAMESITE="Strict",
        MAX_CONTENT_LENGTH=16 * 1024,
    )
    app.jinja_env.filters.update(money=money, input_money=input_money)
    path = app.config["DATABASE"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with sim.connect(path) as connection:
        sim.initialize(connection)

    @app.context_processor
    def template_constants():
        return {"week_limit": sim.WEEKS}

    def current_game(connection, slug):
        game = connection.execute("SELECT * FROM games WHERE slug = ?", (slug,)).fetchone()
        if game is None:
            abort(404)
        return game

    def render_week(connection, game, values=None, errors=None, budget_error=None):
        products = sim.get_products(connection, game["id"])
        turns = sim.get_turns(connection, game["id"])
        scenarios = connection.execute("SELECT * FROM games ORDER BY id").fetchall()
        week = game["current_week"]
        if week > sim.WEEKS:
            return redirect(url_for("final", slug=game["slug"]))
        if values is None:
            values = {}
            for product in products:
                key = product["id"]
                values[f"quantity_{key}"] = str(product["suggested_quantity"])
                values[f"price_{key}"] = input_money(product["base_price"])
                values[f"marketing_{key}"] = input_money(product["suggested_marketing"])
        parsed, invalid = sim.parse_decisions(products, values)
        purchases = sum(p["cost"] * parsed[p["id"]].quantity for p in products) if not invalid else None
        marketing = sum(d.marketing for d in parsed.values()) if not invalid else None
        spending = purchases + marketing + game["weekly_expenses"] if not invalid else None
        token = session.setdefault("csrf", secrets.token_hex(32))
        chart = {
            "labels": [p["name"] for p in products],
            "stock": [p["stock"] for p in products],
            "demand": [p["base_demand"] for p in products],
        }
        return render_template(
            "week.html", page="week", game=game, products=products, scenarios=scenarios,
            totals=sim.totals(game, products, turns), values=values, errors=errors or {},
            budget_error=budget_error, csrf_token=token, chart=chart,
            purchases=purchases, marketing=marketing, spending=spending,
        )

    @app.get("/")
    @app.get("/scenarios/<slug>")
    def week(slug="starter"):
        with sim.connect(path, snapshot=True) as connection:
            return render_week(connection, current_game(connection, slug))

    @app.post("/scenarios/<slug>/weeks/<int:number>")
    def submit_week(slug, number):
        token = session.get("csrf")
        submitted = request.form.get("csrf_token", "")
        if not token or not hmac.compare_digest(token.encode(), submitted.encode()):
            abort(400, "Срок действия формы истёк. Откройте страницу недели заново.")
        with sim.connect(path) as connection:
            game = current_game(connection, slug)
            existing = connection.execute(
                "SELECT id FROM turns WHERE game_id = ? AND week = ?", (game["id"], number),
            ).fetchone()
            destination = url_for("report", slug=slug, number=number)
            if existing:
                return redirect(destination, code=303)
            if not 1 <= number <= sim.WEEKS or number != game["current_week"]:
                abort(409, "Эта неделя недоступна. Откройте текущую неделю.")
            decisions, errors = sim.parse_decisions(sim.get_products(connection, game["id"]), request.form)
            if errors:
                return render_week(connection, game, request.form, errors), 422
            try:
                sim.run_turn(connection, game["id"], number, decisions)
            except sim.BudgetError as error:
                message = f"Для проведения недели не хватает {money(error.shortfall)}."
                return render_week(connection, game, request.form, budget_error=message), 422
            except sim.WeekConflict as error:
                abort(409, str(error))
            return redirect(destination, code=303)

    @app.get("/scenarios/<slug>/report")
    @app.get("/scenarios/<slug>/reports/<int:number>")
    def report(slug, number=None):
        with sim.connect(path, snapshot=True) as connection:
            game = current_game(connection, slug)
            turns = sim.get_turns(connection, game["id"])
            if number is None:
                turn = turns[-1] if turns else None
            else:
                turn = next((item for item in turns if item["week"] == number), None)
                if turn is None:
                    abort(404)
            return render_template(
                "report.html", page="report", game=game, turn=turn, turns=turns,
                results=sim.get_report(connection, turn["id"]) if turn else [],
            )

    @app.get("/scenarios/<slug>/final")
    def final(slug):
        with sim.connect(path, snapshot=True) as connection:
            game = current_game(connection, slug)
            products = sim.get_products(connection, game["id"])
            turns = sim.get_turns(connection, game["id"])
            chart = {
                "labels": [f"Неделя {turn['week']}" for turn in turns],
                "revenue": [turn["revenue"] for turn in turns],
                "profit": [turn["profit"] for turn in turns],
            }
            scenarios = connection.execute("SELECT * FROM games ORDER BY id").fetchall()
            return render_template(
                "final.html", page="final", game=game, turns=turns, chart=chart,
                scenarios=scenarios, totals=sim.totals(game, products, turns),
            )

    @app.get("/scenarios/<slug>/rules")
    def rules(slug):
        with sim.connect(path, snapshot=True) as connection:
            return render_template(
                "rules.html", page="rules", game=current_game(connection, slug),
            )

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(409)
    @app.errorhandler(413)
    def show_error(error):
        titles = {404: "Страница не найдена", 413: "Форма превышает допустимый размер"}
        title = titles.get(error.code, error.description)
        return render_template("error.html", page="error", title=title), error.code

    @app.cli.command("seed-examples")
    def seed_examples():
        """Загрузить отсутствующие учебные сценарии."""
        with sim.connect(path) as connection:
            sim.load_examples(connection)
        click.echo("Учебные сценарии доступны. Существующий прогресс сохранён.")

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--open", action="store_true", help="открыть приложение в браузере")
    args = parser.parse_args()
    app = create_app()
    server = make_server("127.0.0.1", args.port, app, threaded=True)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Магазин Практика — {url}", flush=True)
    if args.open:
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
