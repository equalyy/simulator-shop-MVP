"""Validate both CSV files before importing complete scenarios."""

import csv
import io
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

import simulation as sim

MAX_CSV_BYTES = 256 * 1024
SCENARIO_COLUMNS = ("slug", "title", "description", "cash", "weekly_expenses")
PRODUCT_COLUMNS = (
    "scenario_slug", "name", "cost", "base_price", "base_demand",
    "stock", "suggested_quantity", "suggested_marketing",
)


class InvalidImport(ValueError):
    def __init__(self, errors):
        super().__init__("Проверьте файлы CSV.")
        self.errors = errors


@dataclass(frozen=True)
class ImportSummary:
    scenarios: int
    products: int
    duplicates: int


def read_rows(upload, filename, columns, errors):
    def reject(message):
        errors.append(f"{filename} · {message}")

    if not upload or not upload.filename.lower().endswith(".csv"):
        reject("выберите файл с расширением .csv.")
        return
    contents = upload.stream.read(MAX_CSV_BYTES + 1)
    if len(contents) > MAX_CSV_BYTES:
        reject("размер файла превышает 256 КиБ.")
        return
    try:
        text = contents.decode("utf-8-sig")
    except UnicodeDecodeError:
        reject("сохраните файл в кодировке UTF-8.")
        return
    if not text.strip() or "\x00" in text:
        reject("файл пуст или содержит двоичные данные.")
        return
    delimiter = ";" if ";" in text.splitlines()[0] else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    line = 1
    try:
        header = [column.strip() for column in next(reader)]
        if len(header) != len(columns) or set(header) != set(columns):
            reject(f"строка 1 — ожидаются заголовки {', '.join(columns)}.")
            return
        has_rows = False
        while True:
            line = reader.line_num + 1
            cells = next(reader, None)
            if cells is None:
                break
            if not any(cell.strip() for cell in cells):
                continue
            has_rows = True
            if len(cells) != len(header):
                reject(f"строка {line} — число полей отличается от числа заголовков.")
                continue
            yield line, dict(zip(header, (cell.strip() for cell in cells)))
        if not has_rows:
            reject("добавьте строки под заголовками.")
    except csv.Error:
        reject(f"строка {line} — неверный формат CSV. Проверьте разделители и кавычки.")


def scenario_slug(value, column):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}", value):
        raise ValueError(f"{column}: до 40 латинских букв, цифр, дефисов или подчёркиваний.")
    return value.lower()


def text_field(value, column, maximum, *, optional=False):
    if len(value) > maximum or (value and not value.isprintable()) or (not value and not optional):
        raise ValueError(f"{column}: укажите {'до' if optional else 'от 1 до'} {maximum} печатных символов.")
    return value


def number_field(value, column, *, money=False, positive=False):
    minimum = 1 if positive else 0
    maximum = sim.MAX_MONEY if money else sim.MAX_QUANTITY
    pattern = r"[0-9]{1,10}(?:[.,][0-9]{1,2})?" if money else r"[0-9]{1,7}"
    if re.fullmatch(pattern, value):
        number = sim.to_kopecks(value) if money else int(value)
        if minimum <= number <= maximum:
            return number
    if money:
        lower = "0,01" if positive else "0"
        raise ValueError(f"{column}: сумма от {lower} до 1 000 000 000 рублей, до двух знаков после запятой.")
    raise ValueError(f"{column}: целое число от 0 до 1 000 000.")


def parse_scenario(row):
    return {
        "slug": scenario_slug(row["slug"], "slug"),
        "title": text_field(row["title"], "title", 100),
        "description": text_field(row["description"], "description", 300, optional=True),
        "cash": number_field(row["cash"], "cash", money=True),
        "weekly_expenses": number_field(row["weekly_expenses"], "weekly_expenses", money=True),
    }


def parse_product(row):
    return {
        "scenario_slug": scenario_slug(row["scenario_slug"], "scenario_slug"),
        "name": text_field(row["name"], "name", 100),
        "image_key": "imported",
        "cost": number_field(row["cost"], "cost", money=True),
        "base_price": number_field(row["base_price"], "base_price", money=True, positive=True),
        "base_demand": number_field(row["base_demand"], "base_demand"),
        "stock": number_field(row["stock"], "stock"),
        "suggested_quantity": number_field(row["suggested_quantity"], "suggested_quantity"),
        "suggested_marketing": number_field(row["suggested_marketing"], "suggested_marketing", money=True),
    }


def name_key(name):
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def product_values(product, stock_field="stock"):
    return tuple(product[column] for column in (
        "cost", "base_price", "base_demand", stock_field, "suggested_quantity", "suggested_marketing",
    ))


def import_scenarios(connection, scenario_file, product_file):
    errors = []
    scenarios = {}
    products = defaultdict(dict)
    duplicates = 0

    for line, row in read_rows(scenario_file, "scenarios.csv", SCENARIO_COLUMNS, errors):
        try:
            scenario = parse_scenario(row)
            slug = scenario["slug"]
            if slug not in scenarios:
                scenarios[slug] = line, scenario
            elif scenarios[slug][1] == scenario:
                duplicates += 1
            else:
                raise ValueError(f"код {slug} повторяется с другими параметрами.")
        except ValueError as error:
            errors.append(f"scenarios.csv · строка {line} — {error}")

    for line, row in read_rows(product_file, "products.csv", PRODUCT_COLUMNS, errors):
        try:
            product = parse_product(row)
            slug = product["scenario_slug"]
            if slug not in scenarios:
                raise ValueError(f"код {slug} отсутствует в файле сценариев.")
            key = name_key(product["name"])
            existing = products[slug].get(key)
            if existing is None:
                products[slug][key] = line, product
            elif product_values(existing[1]) == product_values(product):
                duplicates += 1
            else:
                raise ValueError("название товара повторяется с другими параметрами.")
        except ValueError as error:
            errors.append(f"products.csv · строка {line} — {error}")

    for slug, (line, _) in scenarios.items():
        count = len(products[slug])
        if count != 3:
            errors.append(f"scenarios.csv · строка {line} — для {slug} нужны три разных товара, найдено {count}.")
    if errors:
        raise InvalidImport(errors)

    pending = []
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        for slug, (line, scenario) in scenarios.items():
            game = sim.get_game(connection, slug)
            group = products[slug]
            if game is None:
                pending.append((scenario, [product for _, product in group.values()]))
                continue
            if (game["title"], game["description"], game["initial_cash"], game["weekly_expenses"]) != (
                scenario["title"], scenario["description"], scenario["cash"], scenario["weekly_expenses"],
            ):
                errors.append(f"scenarios.csv · строка {line} — код {slug} уже используется с другими параметрами.")
                continue
            saved = {name_key(p["name"]): product_values(p, "initial_stock")
                     for p in sim.get_products(connection, game["id"])}
            for key, (product_line, product) in group.items():
                if saved.get(key) != product_values(product):
                    errors.append(
                        f"products.csv · строка {product_line} — товар отличается от сохранённого для {slug}."
                    )
            duplicates += 1 + len(group)
        if errors:
            raise InvalidImport(errors)
        for scenario, group in pending:
            sim.add_scenario(connection, scenario, group)
    return ImportSummary(len(pending), sum(len(group) for _, group in pending), duplicates)
