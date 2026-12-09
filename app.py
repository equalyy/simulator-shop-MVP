"""Локальный симулятор интернет-магазина."""

import argparse
import errno
import hmac
import os
import secrets
import socket
import threading
import time
import webbrowser
from pathlib import Path

import click
from flask import (
    Flask, abort, flash, redirect, render_template, request, send_from_directory, session, url_for,
)
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.serving import ThreadedWSGIServer

import simulation as sim
from csv_import import MAX_CSV_BYTES, InvalidImport, import_scenarios

RESET_DELAY_MS = 2000


class LocalServer(ThreadedWSGIServer):
    allow_reuse_port = False
    unavailable_port_errors = {errno.EADDRINUSE, errno.EACCES}
    if os.name == "nt":
        allow_reuse_address = False
        unavailable_port_errors.update((errno.WSAEADDRINUSE, errno.WSAEACCES))

    def __init__(self, port, app, *, auto_port):
        self.auto_port = auto_port
        super().__init__("127.0.0.1", port, app)

    def server_bind(self):
        if os.name == "nt":
            # Windows SO_REUSEADDR can let two listeners bind the same port.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            super().server_bind()
        except OSError as error:
            host, port = self.server_address
            if not self.auto_port or port == 0 or error.errno not in self.unavailable_port_errors:
                raise
            # Bind the actual listening socket to a port selected by the OS.
            self.server_address = (host, 0)
            super().server_bind()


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
    reset_signer = URLSafeTimedSerializer(app.secret_key, salt="reset-game")
    path = app.config["DATABASE"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with sim.connect(path) as connection:
        sim.initialize(connection)

    @app.context_processor
    def template_constants():
        return {"week_limit": sim.WEEKS}

    def current_game(connection, slug):
        game = sim.get_game(connection, slug)
        if game is None:
            abort(404)
        return game

    def csrf_token():
        return session.setdefault("csrf", secrets.token_hex(32))

    def verify_csrf():
        token = session.get("csrf")
        submitted = request.form.get("csrf_token", "")
        if not token or not hmac.compare_digest(token.encode(), submitted.encode()):
            abort(400, "Срок действия формы истёк. Откройте страницу заново.")
        return token

    def render_week(connection, game, values=None, errors=None, budget_error=None):
        products = sim.get_products(connection, game["id"])
        turns = sim.get_turns(connection, game["id"])
        scenarios = sim.get_scenarios(connection)
        plan, planned_decisions = sim.get_week_plan(connection, game["id"], game["current_week"])
        if values is None:
            values = {}
            for product in products:
                key = product["id"]
                decision = planned_decisions.get(key)
                if decision is None:
                    decision = sim.Decision(
                        product["suggested_quantity"], product["base_price"], product["suggested_marketing"],
                    )
                values[f"quantity_{key}"] = str(decision.quantity)
                values[f"price_{key}"] = input_money(decision.price)
                values[f"marketing_{key}"] = input_money(decision.marketing)
        parsed, invalid = sim.parse_decisions(products, values)
        purchases = sum(p["cost"] * parsed[p["id"]].quantity for p in products) if not invalid else None
        marketing = sum(d.marketing for d in parsed.values()) if not invalid else None
        spending = purchases + marketing + game["weekly_expenses"] if not invalid else None
        chart = {
            "labels": [p["name"] for p in products],
            "stock": [p["stock"] for p in products],
            "demand": [p["base_demand"] for p in products],
        }
        return render_template(
            "week.html", page="week", game=game, products=products, scenarios=scenarios,
            totals=sim.totals(game, products, turns), values=values, errors=errors or {},
            budget_error=budget_error, csrf_token=csrf_token(), chart=chart, has_turns=bool(turns),
            purchases=purchases, marketing=marketing, spending=spending, plan=plan,
        )

    @app.get("/")
    @app.get("/scenarios/<slug>")
    def week(slug="starter"):
        with sim.connect(path, snapshot=True) as connection:
            return render_week(connection, current_game(connection, slug))

    @app.post("/scenarios/<slug>/weeks/<int:number>")
    def submit_week(slug, number):
        verify_csrf()
        with sim.connect(path) as connection:
            game = current_game(connection, slug)
            generation = request.form.get("generation")
            if generation != str(game["generation"]):
                abort(409, "Игра была сброшена. Откройте текущую неделю.")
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
                sim.run_turn(connection, game["id"], number, decisions, generation=int(generation))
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
                scenarios=sim.get_scenarios(connection), report_number=number,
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
            scenarios = sim.get_scenarios(connection)
            return render_template(
                "final.html", page="final", game=game, turns=turns, chart=chart,
                scenarios=scenarios, totals=sim.totals(game, products, turns),
            )

    @app.get("/scenarios/<slug>/rules")
    def rules(slug):
        with sim.connect(path, snapshot=True) as connection:
            return render_template(
                "rules.html", page="rules", game=current_game(connection, slug),
                scenarios=sim.get_scenarios(connection),
            )

    @app.route("/scenarios/<slug>/reset", methods=["GET", "POST"])
    def reset(slug):
        with sim.connect(path) as connection:
            game = current_game(connection, slug)
            token_data = [game["id"], game["generation"], game["current_week"]]
            if request.method == "POST":
                token = verify_csrf()
                try:
                    challenge = reset_signer.loads(request.form.get("challenge", ""), max_age=900)
                except BadSignature:
                    abort(400, "Откройте подтверждение сброса заново.")
                if challenge[:4] != [*token_data, token]:
                    abort(409, "Игра изменилась. Откройте подтверждение сброса заново.")
                if time.time_ns() - challenge[4] < RESET_DELAY_MS * 1_000_000:
                    abort(400, "Подождите две секунды перед подтверждением сброса.")
                try:
                    sim.reset_game(connection, *token_data)
                except sim.WeekConflict as error:
                    abort(409, str(error))
                flash("Игра сброшена. Восстановлены стартовый баланс и остатки.", "success")
                return redirect(url_for("week", slug=slug), code=303)
            token = csrf_token()
            return render_template(
                "reset.html", page="week", game=game, csrf_token=token, delay_ms=RESET_DELAY_MS,
                challenge=reset_signer.dumps([*token_data, token, time.time_ns()]),
            )

    @app.route("/scenarios/<slug>/import", methods=["GET", "POST"])
    def import_csv(slug):
        errors = []
        with sim.connect(path) as connection:
            game = current_game(connection, slug)
            if request.method == "POST":
                request.max_content_length = 2 * MAX_CSV_BYTES + 16 * 1024
                verify_csrf()
                try:
                    added = import_scenarios(
                        connection, request.files.get("scenarios"), request.files.get("products"),
                    )
                except InvalidImport as failure:
                    errors = failure.errors
                else:
                    flash(
                        f"Добавлено сценариев: {added.scenarios}, товаров: {added.products}. "
                        f"Пропущено дублей: {added.duplicates}.",
                        "success",
                    )
                    return redirect(url_for("import_csv", slug=slug), code=303)
            return render_template(
                "import.html", page="import_csv", game=game, csrf_token=csrf_token(),
                errors=errors, max_kib=MAX_CSV_BYTES // 1024,
            ), 422 if errors else 200

    @app.get("/examples/templates/<filename>")
    def csv_template(filename):
        if filename not in {"scenarios.csv", "products.csv"}:
            abort(404)
        return send_from_directory(
            sim.ROOT / "examples", filename, as_attachment=True, mimetype="text/csv; charset=utf-8",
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
    parser.add_argument(
        "--auto-port", action="store_true", help="выбрать свободный порт, если указанный недоступен",
    )
    parser.add_argument("--open", action="store_true", help="открыть приложение в браузере")
    args = parser.parse_args()
    app = create_app()
    server = LocalServer(args.port, app, auto_port=args.auto_port)
    url = f"http://127.0.0.1:{server.server_port}/"
    if args.port and server.server_port != args.port:
        print(f"Порт {args.port} недоступен. Выбран порт {server.server_port}.")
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
