import pandas as pd

from stockmesh.db.database import Database


def _read_frame(database: Database, connection, query: str) -> pd.DataFrame:
    rows = database.execute(connection, query).fetchall()
    return pd.DataFrame([dict(row) for row in rows])


def load_training_data(database: Database) -> dict[str, pd.DataFrame]:
    with database.connection() as connection:
        sales = _read_frame(database, connection,
            "SELECT hs.shop_product_id, sp.shop_id, sp.canonical_product_id, "
            "hs.sale_date, hs.quantity_sold, hs.is_local_event, hs.is_synthetic "
            "FROM historical_sales hs "
            "JOIN shop_products sp USING (shop_product_id) "
            "ORDER BY hs.sale_date, hs.shop_product_id"
        )
        unmet = _read_frame(database, connection,
            "SELECT u.shop_product_id, u.shop_id, sp.canonical_product_id, "
            "u.occurred_at, u.unmet_quantity, u.is_synthetic "
            "FROM unmet_demand u "
            "LEFT JOIN shop_products sp USING (shop_product_id) "
            "WHERE u.shop_product_id IS NOT NULL "
            "ORDER BY u.occurred_at, u.shop_product_id"
        )
        shops = _read_frame(
            database, connection, "SELECT shop_id, size_tier FROM shops ORDER BY shop_id"
        )
        products = _read_frame(database, connection,
            "SELECT sp.shop_product_id, sp.shop_id, sp.canonical_product_id, cp.category "
            "FROM shop_products sp "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "ORDER BY sp.shop_product_id"
        )
    return {
        "sales": sales,
        "unmet_demand": unmet,
        "shops": shops,
        "products": products,
    }
