import logging
import uuid

from stockmesh.db.database import Database
from stockmesh.services.analysis import refresh_alerts
from stockmesh.services.job_lease import acquire_job_lease, release_job_lease


logger = logging.getLogger(__name__)


def run_scheduled_alert_refresh(database: Database) -> dict:
    owner_id = str(uuid.uuid4())
    job_name = "inventory-alert-refresh"
    if not acquire_job_lease(database, job_name, owner_id):
        logger.info("Skipping inventory alert refresh because another worker owns the lease")
        return {"acquired": False, "shops_processed": 0, "alerts_created": 0}

    try:
        with database.connection() as connection:
            shops = database.execute(
                connection, "SELECT shop_id FROM shops ORDER BY shop_id"
            ).fetchall()
        alerts_created = 0
        for shop in shops:
            alerts_created += refresh_alerts(database, int(shop["shop_id"]))
        return {
            "acquired": True,
            "shops_processed": len(shops),
            "alerts_created": alerts_created,
        }
    finally:
        if not release_job_lease(database, job_name, owner_id):
            logger.warning("Inventory alert refresh lease was not held at release time")
