PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    weekly_expenses INTEGER NOT NULL CHECK (weekly_expenses >= 0),
    cash INTEGER NOT NULL CHECK (cash >= 0),
    initial_cash INTEGER NOT NULL DEFAULT 0 CHECK (initial_cash >= 0),
    generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0),
    current_week INTEGER NOT NULL DEFAULT 1 CHECK (current_week BETWEEN 1 AND 9)
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL REFERENCES games(id),
    name TEXT NOT NULL,
    image_key TEXT NOT NULL,
    cost INTEGER NOT NULL CHECK (cost >= 0),
    base_price INTEGER NOT NULL CHECK (base_price > 0),
    base_demand INTEGER NOT NULL CHECK (base_demand >= 0),
    stock INTEGER NOT NULL CHECK (stock >= 0),
    initial_stock INTEGER NOT NULL DEFAULT 0 CHECK (initial_stock >= 0),
    suggested_quantity INTEGER NOT NULL CHECK (suggested_quantity >= 0),
    suggested_marketing INTEGER NOT NULL CHECK (suggested_marketing >= 0)
);

CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL REFERENCES games(id),
    week INTEGER NOT NULL CHECK (week BETWEEN 1 AND 8),
    opening_cash INTEGER NOT NULL,
    closing_cash INTEGER NOT NULL CHECK (closing_cash >= 0),
    purchases INTEGER NOT NULL,
    marketing INTEGER NOT NULL,
    fixed_expenses INTEGER NOT NULL,
    revenue INTEGER NOT NULL,
    profit INTEGER NOT NULL,
    inventory_value INTEGER NOT NULL,
    UNIQUE (game_id, week)
);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    turn_id INTEGER NOT NULL REFERENCES turns(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK (quantity >= 0),
    price INTEGER NOT NULL CHECK (price > 0),
    marketing INTEGER NOT NULL CHECK (marketing >= 0),
    UNIQUE (turn_id, product_id)
);

CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY,
    decision_id INTEGER NOT NULL UNIQUE REFERENCES decisions(id),
    demand INTEGER NOT NULL,
    sales INTEGER NOT NULL,
    lost_demand INTEGER NOT NULL,
    revenue INTEGER NOT NULL,
    gross_profit INTEGER NOT NULL,
    closing_stock INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS week_plans (
    id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL REFERENCES games(id),
    week INTEGER NOT NULL CHECK (week BETWEEN 1 AND 8),
    title TEXT NOT NULL,
    note TEXT NOT NULL,
    UNIQUE (game_id, week)
);

CREATE TABLE IF NOT EXISTS planned_decisions (
    id INTEGER PRIMARY KEY,
    plan_id INTEGER NOT NULL REFERENCES week_plans(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK (quantity >= 0),
    price INTEGER NOT NULL CHECK (price > 0),
    marketing INTEGER NOT NULL CHECK (marketing >= 0),
    UNIQUE (plan_id, product_id)
);
