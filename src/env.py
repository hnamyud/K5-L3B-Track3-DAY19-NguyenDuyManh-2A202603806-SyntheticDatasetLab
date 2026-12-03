"""SQLite Environment and Parameterized Task Generator for LAB 19.

Provides:
- Deterministic multi-table retail SQLite database generation (`build_database`)
- Shadow databases (`build_shadow_databases`) for multi-snapshot verification
- 12 parameterized SQL task templates across 3 tiers (medium, hard, trap)
- Verified `reference_sql` for every task
- `SQLEnv` with `reset(seed)`, `step(action)`, and trajectory logging
"""

from __future__ import annotations

import dataclasses
import datetime
import random
import sqlite3
from typing import Any


SCHEMA_DDL = """\
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    tier TEXT NOT NULL,          -- 'bronze', 'silver', 'gold'
    city TEXT,                   -- may be NULL
    signup_date TEXT NOT NULL    -- 'YYYY-MM-DD'
);

CREATE TABLE products (
    product_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,      -- 'electronics', 'apparel', 'home', 'books', 'sports'
    unit_price REAL NOT NULL,
    cost_price REAL NOT NULL,
    is_active INTEGER NOT NULL   -- 1 = active, 0 = inactive
);

CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    order_date TEXT NOT NULL,    -- 'YYYY-MM-DD'
    status TEXT NOT NULL,        -- 'completed', 'cancelled', 'refunded', 'pending'
    shipping_fee REAL NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
);

CREATE TABLE order_items (
    item_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    discount_pct REAL,           -- 0.0 to 0.25; may be NULL (treat NULL as 0.0)
    FOREIGN KEY (order_id) REFERENCES orders(order_id),
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);

CREATE TABLE returns (
    return_id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL,
    return_date TEXT NOT NULL,   -- 'YYYY-MM-DD'
    refund_amount REAL NOT NULL,
    reason TEXT NOT NULL,        -- 'damaged', 'wrong_item', 'changed_mind', 'late'
    FOREIGN KEY (item_id) REFERENCES order_items(item_id)
);"""


FIRST_NAMES = [
    "An", "Binh", "Chi", "Dung", "Giang", "Ha", "Huy", "Khanh", "Linh", "Minh",
    "Nam", "Nga", "Phong", "Quang", "Son", "Thao", "Trang", "Tuan", "Uy", "Vy",
]
LAST_NAMES = [
    "Nguyen", "Tran", "Le", "Pham", "Hoang", "Vu", "Vo", "Dang", "Bui", "Do",
]
TIERS = ["bronze", "silver", "gold"]
CITIES = ["Hanoi", "HCMC", "Danang", "Haiphong", "Cantho", None]
CATEGORIES = ["electronics", "apparel", "home", "books", "sports"]
ORDER_STATUSES = ["completed", "completed", "completed", "completed", "cancelled", "refunded", "pending"]
RETURN_REASONS = ["damaged", "wrong_item", "changed_mind", "late"]
DISCOUNTS = [0.0, 0.0, 0.05, 0.10, 0.15, 0.20, None]


@dataclasses.dataclass
class SQLTask:
    task_id: str
    seed: int
    template_id: str
    tier: str
    question: str
    schema_ddl: str
    reference_sql: str
    order_sensitive: bool
    expected_columns: list[str]


def _rand_date(rng: random.Random, start_year: int = 2025, months: int = 6) -> str:
    start = datetime.date(start_year, 1, 1)
    offset = rng.randint(0, months * 30 - 1)
    return (start + datetime.timedelta(days=offset)).isoformat()


def build_database(seed: int, scale: int = 1) -> sqlite3.Connection:
    """Create a deterministic in-memory SQLite database populated from `seed`."""
    rng = random.Random(seed)
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA_DDL)

    n_customers = 24 + (seed % 5) * scale
    n_products = 20 + (seed % 4)
    n_orders = 75 + (seed % 15) * scale

    # 1. Customers (ensure each tier has >= 4 customers and some NULL cities)
    customers = []
    for cid in range(1, n_customers + 1):
        name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)} {cid}"
        tier = TIERS[(cid - 1) % len(TIERS)] if cid <= 12 else rng.choice(TIERS)
        city = None if cid % 7 == 0 else rng.choice([c for c in CITIES if c is not None])
        signup = _rand_date(rng, 2024, 12)
        customers.append((cid, name, tier, city, signup))
    conn.executemany(
        "INSERT INTO customers VALUES (?, ?, ?, ?, ?)", customers
    )

    # 2. Products (ensure every category has >= 3 products and some inactive)
    products = []
    for pid in range(1, n_products + 1):
        cat = CATEGORIES[(pid - 1) % len(CATEGORIES)]
        unit_price = round(rng.uniform(15.0, 250.0), 2)
        cost_price = round(unit_price * rng.uniform(0.45, 0.78), 2)
        is_active = 0 if pid % 6 == 0 else 1
        name = f"{cat.capitalize()}_Item_{pid:02d}"
        products.append((pid, name, cat, unit_price, cost_price, is_active))
    conn.executemany(
        "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)", products
    )

    # 3. Orders (leave last 2 customers with 0 orders to test LEFT JOIN edge cases)
    active_cids = list(range(1, max(4, n_customers - 1)))
    orders = []
    for oid in range(1, n_orders + 1):
        cid = rng.choice(active_cids)
        odate = _rand_date(rng, 2025, 6)
        status = rng.choice(ORDER_STATUSES)
        shipping = round(rng.choice([0.0, 5.0, 7.5, 10.0, 15.0]), 2)
        orders.append((oid, cid, odate, status, shipping))
    conn.executemany(
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?)", orders
    )

    # 4. Order items (leave last 2 products with 0 sales to test LEFT JOIN edge cases)
    sellable_pids = list(range(1, max(6, n_products - 1)))
    prod_price = {p[0]: p[3] for p in products}
    items = []
    item_id = 1
    for oid, _cid, _odate, _status, _ship in orders:
        k_items = rng.randint(1, 4)
        chosen_pids = rng.sample(sellable_pids, k=min(k_items, len(sellable_pids)))
        for pid in chosen_pids:
            qty = rng.randint(1, 5)
            uprice = prod_price[pid]
            disc = rng.choice(DISCOUNTS)
            items.append((item_id, oid, pid, qty, uprice, disc))
            item_id += 1
    conn.executemany(
        "INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?)", items
    )

    # 5. Returns (intentionally include multiple partial returns for some items -> fan-out trap!)
    order_status_map = {o[0]: o[3] for o in orders}
    order_date_map = {o[0]: o[2] for o in orders}
    completed_items = [it for it in items if order_status_map[it[1]] == "completed"]
    returns = []
    ret_id = 1
    if completed_items:
        n_ret_targets = max(8, len(completed_items) // 5)
        targets = rng.sample(completed_items, k=min(n_ret_targets, len(completed_items)))
        for idx, it in enumerate(targets):
            it_id, oid, _pid, qty, uprice, disc = it
            net_line = qty * uprice * (1.0 - (disc or 0.0))
            base_date = datetime.date.fromisoformat(order_date_map[oid])
            # Every 3rd returned item gets 2 partial return adjustments (fan-out trap!)
            if idx % 3 == 0:
                part1 = round(net_line * 0.3, 2)
                part2 = round(net_line * 0.2, 2)
                returns.append((ret_id, it_id, (base_date + datetime.timedelta(days=3)).isoformat(), part1, rng.choice(RETURN_REASONS)))
                ret_id += 1
                returns.append((ret_id, it_id, (base_date + datetime.timedelta(days=8)).isoformat(), part2, rng.choice(RETURN_REASONS)))
                ret_id += 1
            else:
                refund = round(net_line * rng.choice([0.5, 1.0]), 2)
                returns.append((ret_id, it_id, (base_date + datetime.timedelta(days=5)).isoformat(), refund, rng.choice(RETURN_REASONS)))
                ret_id += 1
    conn.executemany(
        "INSERT INTO returns VALUES (?, ?, ?, ?, ?)", returns
    )
    conn.commit()
    return conn


def build_shadow_databases(seed: int) -> list[sqlite3.Connection]:
    """Build 2 independent shadow databases with different rows/distributions."""
    return [
        build_database(seed + 100_003, scale=2),
        build_database(seed + 200_009, scale=1),
    ]


# ---------------------------------------------------------------------------
# 12 Parameterized SQL Task Templates (4 medium, 4 hard, 4 trap)
# ---------------------------------------------------------------------------

def _tpl_01_net_rev_by_category(rng: random.Random, seed: int) -> SQLTask:
    start_m = rng.choice(["2025-01-01", "2025-02-01", "2025-03-01"])
    end_m = rng.choice(["2025-05-31", "2025-06-30"])
    min_rev = rng.choice([500, 1000, 1500])
    question = (
        f"For each product category, compute total net item revenue from 'completed' orders "
        f"with order_date between '{start_m}' and '{end_m}' inclusive. "
        f"Net item revenue is quantity * order_items.unit_price * (1 - COALESCE(discount_pct, 0)). "
        f"Only include categories whose total net revenue is strictly greater than {min_rev}. "
        f"Return columns (category, net_revenue) with net_revenue rounded to 2 decimal places, "
        f"ordered by net_revenue DESC, category ASC."
    )
    ref_sql = f"""\
SELECT
    p.category,
    ROUND(SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))), 2) AS net_revenue
FROM orders o
JOIN order_items oi ON oi.order_id = o.order_id
JOIN products p ON p.product_id = oi.product_id
WHERE o.status = 'completed'
  AND o.order_date BETWEEN '{start_m}' AND '{end_m}'
GROUP BY p.category
HAVING SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))) > {min_rev}
ORDER BY net_revenue DESC, p.category ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t01_net_rev_by_category",
        seed=seed, template_id="t01_net_rev_by_category", tier="medium",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["category", "net_revenue"],
    )


def _tpl_02_tier_aov(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "For each customer tier that has at least one 'completed' order, compute: "
        "(1) completed_orders (count of distinct completed orders) and "
        "(2) avg_order_total (average total value per completed order, where each order's total is "
        "the sum of its items' net revenue quantity * unit_price * (1 - COALESCE(discount_pct, 0)) "
        "PLUS the order's shipping_fee counted ONCE per order). "
        "Round avg_order_total to 2 decimal places. "
        "Return columns (tier, completed_orders, avg_order_total) ordered by avg_order_total DESC, tier ASC."
    )
    ref_sql = """\
WITH order_totals AS (
    SELECT
        o.order_id,
        o.customer_id,
        SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))) + o.shipping_fee AS order_total
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.status = 'completed'
    GROUP BY o.order_id, o.customer_id, o.shipping_fee
)
SELECT
    c.tier,
    COUNT(ot.order_id) AS completed_orders,
    ROUND(AVG(ot.order_total), 2) AS avg_order_total
FROM order_totals ot
JOIN customers c ON c.customer_id = ot.customer_id
GROUP BY c.tier
ORDER BY avg_order_total DESC, c.tier ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t02_tier_aov",
        seed=seed, template_id="t02_tier_aov", tier="medium",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["tier", "completed_orders", "avg_order_total"],
    )


def _tpl_03_top_customers_overall(rng: random.Random, seed: int) -> SQLTask:
    k = rng.choice([3, 5, 7])
    tier_filter = rng.choice(["bronze", "silver", "gold"])
    question = (
        f"Find the top {k} customers in tier '{tier_filter}' by total net item spend on 'completed' orders "
        f"(net item spend = quantity * unit_price * (1 - COALESCE(discount_pct, 0)), excluding shipping_fee). "
        f"Only include customers with at least one completed order. "
        f"Return columns (customer_id, name, total_spend) with total_spend rounded to 2 decimal places, "
        f"ordered by total_spend DESC, customer_id ASC, limited to {k} rows."
    )
    ref_sql = f"""\
SELECT
    c.customer_id,
    c.name,
    ROUND(SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))), 2) AS total_spend
FROM customers c
JOIN orders o ON o.customer_id = c.customer_id
JOIN order_items oi ON oi.order_id = o.order_id
WHERE c.tier = '{tier_filter}'
  AND o.status = 'completed'
GROUP BY c.customer_id, c.name
ORDER BY total_spend DESC, c.customer_id ASC
LIMIT {k}"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t03_top_customers_tier",
        seed=seed, template_id="t03_top_customers_tier", tier="medium",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["customer_id", "name", "total_spend"],
    )


def _tpl_04_category_return_rate(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "For each product category that has at least one order_item in a 'completed' order, compute: "
        "total_items (count of distinct order_items in completed orders), "
        "returned_items (count of distinct order_items in completed orders that appear at least once in returns), "
        "and return_rate_pct = ROUND(100.0 * returned_items / total_items, 2). "
        "Return columns (category, total_items, returned_items, return_rate_pct) "
        "ordered by return_rate_pct DESC, category ASC."
    )
    ref_sql = """\
SELECT
    p.category,
    COUNT(DISTINCT oi.item_id) AS total_items,
    COUNT(DISTINCT r.item_id) AS returned_items,
    ROUND(100.0 * COUNT(DISTINCT r.item_id) / COUNT(DISTINCT oi.item_id), 2) AS return_rate_pct
FROM orders o
JOIN order_items oi ON oi.order_id = o.order_id
JOIN products p ON p.product_id = oi.product_id
LEFT JOIN returns r ON r.item_id = oi.item_id
WHERE o.status = 'completed'
GROUP BY p.category
ORDER BY return_rate_pct DESC, p.category ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t04_category_return_rate",
        seed=seed, template_id="t04_category_return_rate", tier="medium",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["category", "total_items", "returned_items", "return_rate_pct"],
    )


def _tpl_05_top_product_per_category(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "For each product category, find the single best-selling product by total quantity sold "
        "across 'completed' orders. Break ties by smaller product_id first. "
        "Only consider products that have been sold in at least one completed order. "
        "Return columns (category, product_id, product_name, total_qty) "
        "ordered by category ASC."
    )
    ref_sql = """\
WITH prod_qty AS (
    SELECT
        p.category,
        p.product_id,
        p.name AS product_name,
        SUM(oi.quantity) AS total_qty
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    JOIN products p ON p.product_id = oi.product_id
    WHERE o.status = 'completed'
    GROUP BY p.category, p.product_id, p.name
),
ranked AS (
    SELECT
        category,
        product_id,
        product_name,
        total_qty,
        ROW_NUMBER() OVER (PARTITION BY category ORDER BY total_qty DESC, product_id ASC) AS rn
    FROM prod_qty
)
SELECT category, product_id, product_name, total_qty
FROM ranked
WHERE rn = 1
ORDER BY category ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t05_top_product_per_category",
        seed=seed, template_id="t05_top_product_per_category", tier="hard",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["category", "product_id", "product_name", "total_qty"],
    )


def _tpl_06_monthly_running_revenue(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "Compute monthly net item revenue (excluding shipping_fee) from 'completed' orders, "
        "grouped by month in 'YYYY-MM' format (strftime('%Y-%m', order_date)), along with the "
        "cumulative running total of net item revenue up to and including each month. "
        "Round both monthly_revenue and running_total to 2 decimal places (compute running total on unrounded monthly sums, then round). "
        "Return columns (order_month, monthly_revenue, running_total) ordered by order_month ASC."
    )
    ref_sql = """\
WITH monthly AS (
    SELECT
        strftime('%Y-%m', o.order_date) AS order_month,
        SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))) AS rev
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.status = 'completed'
    GROUP BY strftime('%Y-%m', o.order_date)
)
SELECT
    order_month,
    ROUND(rev, 2) AS monthly_revenue,
    ROUND(SUM(rev) OVER (ORDER BY order_month ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 2) AS running_total
FROM monthly
ORDER BY order_month ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t06_monthly_running_revenue",
        seed=seed, template_id="t06_monthly_running_revenue", tier="hard",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["order_month", "monthly_revenue", "running_total"],
    )


def _tpl_07_repeat_buyers(rng: random.Random, seed: int) -> SQLTask:
    min_orders = rng.choice([2, 3])
    question = (
        f"Find all customers who have at least {min_orders} distinct 'completed' orders. "
        f"For each such customer, return: customer_id, completed_order_count, first_order_date, "
        f"last_order_date, and total_net_spend (sum of item net revenue across completed orders, excluding shipping_fee, rounded to 2 decimals). "
        f"Order by completed_order_count DESC, total_net_spend DESC, customer_id ASC."
    )
    ref_sql = f"""\
SELECT
    o.customer_id,
    COUNT(DISTINCT o.order_id) AS completed_order_count,
    MIN(o.order_date) AS first_order_date,
    MAX(o.order_date) AS last_order_date,
    ROUND(SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))), 2) AS total_net_spend
FROM orders o
JOIN order_items oi ON oi.order_id = o.order_id
WHERE o.status = 'completed'
GROUP BY o.customer_id
HAVING COUNT(DISTINCT o.order_id) >= {min_orders}
ORDER BY completed_order_count DESC, total_net_spend DESC, o.customer_id ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t07_repeat_buyers",
        seed=seed, template_id="t07_repeat_buyers", tier="hard",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True,
        expected_columns=["customer_id", "completed_order_count", "first_order_date", "last_order_date", "total_net_spend"],
    )


def _tpl_08_above_category_avg(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "List all active products (is_active = 1) whose unit_price is strictly greater than "
        "the average unit_price of ALL products (both active and inactive) in the same category. "
        "Return columns (product_id, name, category, unit_price, category_avg_price) with "
        "category_avg_price rounded to 2 decimal places, ordered by category ASC, unit_price DESC, product_id ASC."
    )
    ref_sql = """\
WITH cat_avg AS (
    SELECT category, AVG(unit_price) AS avg_price
    FROM products
    GROUP BY category
)
SELECT
    p.product_id,
    p.name,
    p.category,
    p.unit_price,
    ROUND(ca.avg_price, 2) AS category_avg_price
FROM products p
JOIN cat_avg ca ON ca.category = p.category
WHERE p.is_active = 1
  AND p.unit_price > ca.avg_price
ORDER BY p.category ASC, p.unit_price DESC, p.product_id ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t08_above_category_avg",
        seed=seed, template_id="t08_above_category_avg", tier="hard",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True,
        expected_columns=["product_id", "name", "category", "unit_price", "category_avg_price"],
    )


def _tpl_09_fanout_safe_net_after_refunds(rng: random.Random, seed: int) -> SQLTask:
    k = rng.choice([5, 8])
    question = (
        f"Find the top {k} customers by net_after_refunds from 'completed' orders. "
        f"For each customer with at least one completed order, compute: "
        f"gross_item_rev = sum of quantity * unit_price * (1 - COALESCE(discount_pct, 0)) over all items in completed orders; "
        f"total_refunds = sum of refund_amount from returns linked to those completed-order items (0.0 if none; note an item may have multiple return rows!); "
        f"net_after_refunds = gross_item_rev - total_refunds. "
        f"Round all three monetary columns to 2 decimals. "
        f"Return (customer_id, gross_item_rev, total_refunds, net_after_refunds) ordered by net_after_refunds DESC, customer_id ASC, limited to {k} rows."
    )
    ref_sql = f"""\
WITH item_refunds AS (
    SELECT item_id, SUM(refund_amount) AS item_refund
    FROM returns
    GROUP BY item_id
)
SELECT
    o.customer_id,
    ROUND(SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))), 2) AS gross_item_rev,
    ROUND(SUM(COALESCE(ir.item_refund, 0.0)), 2) AS total_refunds,
    ROUND(SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))) - SUM(COALESCE(ir.item_refund, 0.0)), 2) AS net_after_refunds
FROM orders o
JOIN order_items oi ON oi.order_id = o.order_id
LEFT JOIN item_refunds ir ON ir.item_id = oi.item_id
WHERE o.status = 'completed'
GROUP BY o.customer_id
ORDER BY net_after_refunds DESC, o.customer_id ASC
LIMIT {k}"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t09_fanout_safe_refunds",
        seed=seed, template_id="t09_fanout_safe_refunds", tier="trap",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True,
        expected_columns=["customer_id", "gross_item_rev", "total_refunds", "net_after_refunds"],
    )


def _tpl_10_city_revenue_with_shipping_trap(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "For each customer city (replace NULL city with 'Unknown'), compute total revenue from 'completed' orders "
        "including shipping_fee (each order's shipping_fee must be counted ONCE per order, not once per item). "
        "Only include cities with at least one completed order. "
        "Return columns (city, total_revenue) with total_revenue rounded to 2 decimals, "
        "ordered by total_revenue DESC, city ASC."
    )
    ref_sql = """\
WITH order_rev AS (
    SELECT
        o.order_id,
        o.customer_id,
        SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))) + o.shipping_fee AS rev
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.status = 'completed'
    GROUP BY o.order_id, o.customer_id, o.shipping_fee
)
SELECT
    COALESCE(c.city, 'Unknown') AS city,
    ROUND(SUM(orv.rev), 2) AS total_revenue
FROM order_rev orv
JOIN customers c ON c.customer_id = orv.customer_id
GROUP BY COALESCE(c.city, 'Unknown')
ORDER BY total_revenue DESC, city ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t10_city_shipping_trap",
        seed=seed, template_id="t10_city_shipping_trap", tier="trap",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["city", "total_revenue"],
    )


def _tpl_11_zero_sale_products_profit(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "For EVERY product in the products table (including products with zero completed sales), compute: "
        "units_sold (total quantity in 'completed' orders, 0 if none) and "
        "gross_profit = ROUND(SUM(quantity * (order_items.unit_price * (1 - COALESCE(discount_pct, 0)) - products.cost_price)), 2) "
        "across 'completed' orders (0.0 if none). "
        "Return columns (product_id, name, units_sold, gross_profit) ordered by gross_profit DESC, product_id ASC."
    )
    ref_sql = """\
WITH completed_sales AS (
    SELECT
        oi.product_id,
        SUM(oi.quantity) AS units_sold,
        SUM(oi.quantity * (oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0)) - p.cost_price)) AS profit
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    JOIN products p ON p.product_id = oi.product_id
    WHERE o.status = 'completed'
    GROUP BY oi.product_id
)
SELECT
    p.product_id,
    p.name,
    COALESCE(cs.units_sold, 0) AS units_sold,
    ROUND(COALESCE(cs.profit, 0.0), 2) AS gross_profit
FROM products p
LEFT JOIN completed_sales cs ON cs.product_id = p.product_id
ORDER BY gross_profit DESC, p.product_id ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t11_zero_sale_profit",
        seed=seed, template_id="t11_zero_sale_profit", tier="trap",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["product_id", "name", "units_sold", "gross_profit"],
    )


def _tpl_12_second_highest_per_tier(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "For each customer tier, find the customer with the 2nd highest total net item spend "
        "on 'completed' orders (count customers with no completed orders as 0.0 spend; exclude shipping_fee). "
        "Use strict ranking (ROW_NUMBER) breaking ties by smaller customer_id first. "
        "Return columns (tier, customer_id, name, total_spend) with total_spend rounded to 2 decimals, "
        "ordered by tier ASC."
    )
    ref_sql = """\
WITH cust_spend AS (
    SELECT
        c.tier,
        c.customer_id,
        c.name,
        COALESCE(SUM(CASE WHEN o.status = 'completed'
            THEN oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))
            ELSE 0.0 END), 0.0) AS spend
    FROM customers c
    LEFT JOIN orders o ON o.customer_id = c.customer_id
    LEFT JOIN order_items oi ON oi.order_id = o.order_id
    GROUP BY c.tier, c.customer_id, c.name
),
ranked AS (
    SELECT
        tier,
        customer_id,
        name,
        ROUND(spend, 2) AS total_spend,
        ROW_NUMBER() OVER (PARTITION BY tier ORDER BY spend DESC, customer_id ASC) AS rn
    FROM cust_spend
)
SELECT tier, customer_id, name, total_spend
FROM ranked
WHERE rn = 2
ORDER BY tier ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t12_second_highest_per_tier",
        seed=seed, template_id="t12_second_highest_per_tier", tier="trap",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True, expected_columns=["tier", "customer_id", "name", "total_spend"],
    )


def _tpl_13_mom_revenue_growth(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "Compute month-over-month net item revenue growth for 'completed' orders (excluding shipping_fee). "
        "Group by order_month = strftime('%Y-%m', order_date). "
        "For each month, compute: monthly_revenue (ROUND to 2 decimals), "
        "prev_month_revenue (unrounded previous month's revenue rounded to 2 decimals, NULL for the first month), "
        "and mom_growth_pct = ROUND(100.0 * (rev - prev_rev) / prev_rev, 2) using unrounded monthly revenues "
        "(NULL for the first month or if prev_rev = 0). "
        "Return columns (order_month, monthly_revenue, prev_month_revenue, mom_growth_pct) ordered by order_month ASC."
    )
    ref_sql = """\
WITH monthly AS (
    SELECT
        strftime('%Y-%m', o.order_date) AS order_month,
        SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))) AS rev
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.status = 'completed'
    GROUP BY strftime('%Y-%m', o.order_date)
),
with_prev AS (
    SELECT
        order_month,
        rev,
        LAG(rev) OVER (ORDER BY order_month ASC) AS prev_rev
    FROM monthly
)
SELECT
    order_month,
    ROUND(rev, 2) AS monthly_revenue,
    ROUND(prev_rev, 2) AS prev_month_revenue,
    CASE
        WHEN prev_rev IS NULL OR prev_rev = 0 THEN NULL
        ELSE ROUND(100.0 * (rev - prev_rev) / prev_rev, 2)
    END AS mom_growth_pct
FROM with_prev
ORDER BY order_month ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t13_mom_revenue_growth",
        seed=seed, template_id="t13_mom_revenue_growth", tier="hard",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True,
        expected_columns=["order_month", "monthly_revenue", "prev_month_revenue", "mom_growth_pct"],
    )


def _tpl_14_consecutive_month_buyers(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "Find all customers who placed 'completed' orders in at least TWO consecutive calendar months "
        "(e.g., 2025-01 and 2025-02; multiple orders in the same month count as one active month). "
        "For each qualifying customer, compute: customer_id, name, active_months (distinct calendar months with completed orders), "
        "and max_streak (longest consecutive-month streak of completed orders). "
        "Return columns (customer_id, name, active_months, max_streak) "
        "ordered by max_streak DESC, active_months DESC, customer_id ASC."
    )
    ref_sql = """\
WITH cust_months AS (
    SELECT DISTINCT
        o.customer_id,
        CAST(strftime('%Y', o.order_date) AS INTEGER) * 12 + CAST(strftime('%m', o.order_date) AS INTEGER) AS ym_idx
    FROM orders o
    WHERE o.status = 'completed'
),
numbered AS (
    SELECT
        customer_id,
        ym_idx,
        ym_idx - ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY ym_idx ASC) AS grp
    FROM cust_months
),
streaks AS (
    SELECT customer_id, grp, COUNT(*) AS streak_len
    FROM numbered
    GROUP BY customer_id, grp
),
cust_agg AS (
    SELECT
        cm.customer_id,
        COUNT(*) AS active_months,
        (SELECT MAX(s.streak_len) FROM streaks s WHERE s.customer_id = cm.customer_id) AS max_streak
    FROM cust_months cm
    GROUP BY cm.customer_id
)
SELECT
    c.customer_id,
    c.name,
    ca.active_months,
    ca.max_streak
FROM cust_agg ca
JOIN customers c ON c.customer_id = ca.customer_id
WHERE ca.max_streak >= 2
ORDER BY ca.max_streak DESC, ca.active_months DESC, c.customer_id ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t14_consecutive_month_buyers",
        seed=seed, template_id="t14_consecutive_month_buyers", tier="trap",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True,
        expected_columns=["customer_id", "name", "active_months", "max_streak"],
    )


def _tpl_15_double_fanout_net_margin(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "For each customer tier with at least one 'completed' order, compute true net_margin across 'completed' orders:\n"
        "- item_net_rev = SUM(quantity * order_items.unit_price * (1 - COALESCE(discount_pct, 0)))\n"
        "- item_cogs = SUM(quantity * products.cost_price)\n"
        "- total_refunds = SUM(returns.refund_amount) for items in those completed orders (0.0 if none; an item may have multiple returns!)\n"
        "- total_shipping = SUM(orders.shipping_fee) counted ONCE per completed order (NOT once per item!)\n"
        "- net_margin = item_net_rev - item_cogs - total_refunds - total_shipping\n"
        "Round net_margin to 2 decimal places. "
        "Return columns (tier, completed_orders, net_margin) ordered by net_margin DESC, tier ASC."
    )
    ref_sql = """\
WITH item_refunds AS (
    SELECT item_id, SUM(refund_amount) AS item_refund
    FROM returns
    GROUP BY item_id
),
order_financials AS (
    SELECT
        o.order_id,
        o.customer_id,
        o.shipping_fee,
        SUM(oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))) AS item_net_rev,
        SUM(oi.quantity * p.cost_price) AS item_cogs,
        SUM(COALESCE(ir.item_refund, 0.0)) AS order_refunds
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    JOIN products p ON p.product_id = oi.product_id
    LEFT JOIN item_refunds ir ON ir.item_id = oi.item_id
    WHERE o.status = 'completed'
    GROUP BY o.order_id, o.customer_id, o.shipping_fee
)
SELECT
    c.tier,
    COUNT(ofin.order_id) AS completed_orders,
    ROUND(SUM(ofin.item_net_rev - ofin.item_cogs - ofin.order_refunds - ofin.shipping_fee), 2) AS net_margin
FROM order_financials ofin
JOIN customers c ON c.customer_id = ofin.customer_id
GROUP BY c.tier
ORDER BY net_margin DESC, c.tier ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t15_double_fanout_net_margin",
        seed=seed, template_id="t15_double_fanout_net_margin", tier="trap",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True,
        expected_columns=["tier", "completed_orders", "net_margin"],
    )


def _tpl_16_inactive_vs_active_share(rng: random.Random, seed: int) -> SQLTask:
    question = (
        "For EVERY product category, compute:\n"
        "- total_cat_rev: total net item revenue from 'completed' orders across ALL products (active and inactive) in that category (0.0 if none)\n"
        "- inactive_rev: total net item revenue from 'completed' orders for INACTIVE products (is_active = 0) only in that category (0.0 if none)\n"
        "- inactive_share_pct: ROUND(100.0 * inactive_rev / total_cat_rev, 2) if total_cat_rev > 0 else 0.0\n"
        "Round total_cat_rev and inactive_rev to 2 decimal places (compute inactive_share_pct from unrounded sums). "
        "Return columns (category, total_cat_rev, inactive_rev, inactive_share_pct) "
        "ordered by inactive_share_pct DESC, category ASC."
    )
    ref_sql = """\
WITH cat_rev AS (
    SELECT
        p.category,
        COALESCE(SUM(CASE WHEN o.status = 'completed'
            THEN oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))
            ELSE 0.0 END), 0.0) AS total_rev,
        COALESCE(SUM(CASE WHEN o.status = 'completed' AND p.is_active = 0
            THEN oi.quantity * oi.unit_price * (1.0 - COALESCE(oi.discount_pct, 0.0))
            ELSE 0.0 END), 0.0) AS inact_rev
    FROM products p
    LEFT JOIN order_items oi ON oi.product_id = p.product_id
    LEFT JOIN orders o ON o.order_id = oi.order_id
    GROUP BY p.category
)
SELECT
    category,
    ROUND(total_rev, 2) AS total_cat_rev,
    ROUND(inact_rev, 2) AS inactive_rev,
    CASE WHEN total_rev > 0 THEN ROUND(100.0 * inact_rev / total_rev, 2) ELSE 0.0 END AS inactive_share_pct
FROM cat_rev
ORDER BY inactive_share_pct DESC, category ASC"""
    return SQLTask(
        task_id=f"seed{seed:04d}_t16_inactive_rev_share",
        seed=seed, template_id="t16_inactive_rev_share", tier="trap",
        question=question, schema_ddl=SCHEMA_DDL, reference_sql=ref_sql,
        order_sensitive=True,
        expected_columns=["category", "total_cat_rev", "inactive_rev", "inactive_share_pct"],
    )


TEMPLATES = [
    _tpl_01_net_rev_by_category,
    _tpl_02_tier_aov,
    _tpl_03_top_customers_overall,
    _tpl_04_category_return_rate,
    _tpl_05_top_product_per_category,
    _tpl_06_monthly_running_revenue,
    _tpl_07_repeat_buyers,
    _tpl_08_above_category_avg,
    _tpl_09_fanout_safe_net_after_refunds,
    _tpl_10_city_revenue_with_shipping_trap,
    _tpl_11_zero_sale_products_profit,
    _tpl_12_second_highest_per_tier,
    _tpl_13_mom_revenue_growth,
    _tpl_14_consecutive_month_buyers,
    _tpl_15_double_fanout_net_margin,
    _tpl_16_inactive_vs_active_share,
]

TEMPLATE_BY_ID = {
    fn(random.Random(0), 0).template_id: idx for idx, fn in enumerate(TEMPLATES)
}

CALIBRATED_TEMPLATE_IDS = [
    "t08_above_category_avg",
    "t09_fanout_safe_refunds",
    "t10_city_shipping_trap",
    "t11_zero_sale_profit",
    "t12_second_highest_per_tier",
    "t13_mom_revenue_growth",
    "t14_consecutive_month_buyers",
    "t15_double_fanout_net_margin",
    "t16_inactive_rev_share",
]


def generate_task(
    seed: int,
    template_idx: int | None = None,
    template_id: str | None = None,
) -> SQLTask:
    """Deterministically generate a SQLTask from `seed`."""
    rng = random.Random(seed * 7919 + 17)
    if template_id is not None:
        idx = TEMPLATE_BY_ID[template_id]
    elif template_idx is not None:
        idx = template_idx
    else:
        idx = seed % len(TEMPLATES)
    return TEMPLATES[idx](rng, seed)


class SQLEnv:
    """Interactive SQLite environment with reset / step / trajectory logging."""

    def __init__(self, max_steps: int = 2):
        self.max_steps = max_steps
        self.conn: sqlite3.Connection | None = None
        self.task: SQLTask | None = None
        self.step_count: int = 0
        self.trajectory: list[dict[str, Any]] = []

    def reset(self, seed: int, template_idx: int | None = None) -> dict[str, Any]:
        if self.conn is not None:
            self.conn.close()
        self.conn = build_database(seed)
        self.task = generate_task(seed, template_idx=template_idx)
        self.step_count = 0
        self.trajectory = []
        return {
            "task_id": self.task.task_id,
            "seed": seed,
            "tier": self.task.tier,
            "schema_ddl": self.task.schema_ddl,
            "question": self.task.question,
            "expected_columns": self.task.expected_columns,
        }

    def step(self, sql: str) -> dict[str, Any]:
        """Execute a read-only preview of candidate SQL and record the step."""
        from src.verifier import execute_readonly_sql

        if self.conn is None or self.task is None:
            raise RuntimeError("Call reset(seed) before step().")
        self.step_count += 1
        ok, rows, err = execute_readonly_sql(self.conn, sql)
        obs = {
            "step": self.step_count,
            "ok": ok,
            "row_count": len(rows) if ok else 0,
            "preview_rows": rows[:5] if ok else [],
            "error": err,
        }
        self.trajectory.append({"step": self.step_count, "sql": sql, "obs": obs})
        return obs

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None
