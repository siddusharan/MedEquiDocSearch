"""
Shared DB connection + generic device lookup, used by all three tools.

Domain-specific SQL (fetch_devices_needing_price/upsert_price,
fetch_oems_needing_contact/upsert_oem_contact, fetch_devices_needing_asset/
upsert_device_asset, ...) lives in each tool's own db.py, not here -- only
get_connection/get_device are genuinely shared, since every tool needs a
connection and get_device is a generic device+OEM+category join with no
domain-specific meaning.
"""
import psycopg2
import psycopg2.extras

from . import config


def get_connection():
    return psycopg2.connect(config.DB_DSN)


def get_device(conn, device_id):
    """Fetch one device by id, or raise if it doesn't exist."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT d.device_id, d.model_name, d.model_number, d.cost, d.oem_id,
                   o.oem_name, c.device_category
            FROM catalog.device_details d
            JOIN catalog.oem_details o ON o.oem_id = d.oem_id
            LEFT JOIN catalog.device_category c ON c.device_category_id = d.device_category_id
            WHERE d.device_id = %s
            """,
            (device_id,),
        )
        row = cur.fetchone()
        if not row:
            raise ValueError(f"device_id {device_id} not found")
        return {
            "device_id": row[0],
            "model_name": row[1],
            "model_number": row[2],
            "current_cost": row[3],
            "oem_id": row[4],
            "oem_name": row[5],
            "device_category": row[6],
        }
