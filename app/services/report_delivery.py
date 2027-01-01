"""Send a finished report file by email or to the org's S3 connector."""
import logging
import mimetypes
import uuid
from email.message import EmailMessage
from pathlib import Path

import aiosmtplib
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.connector import Connector
from app.reporting.schemas import TemplateRuleError
from app.reporting.template_service import validate_delivery_connector
from app.services.s3_client import folder_key, put_file

logger = logging.getLogger(__name__)


class DeliveryError(Exception):
    """Retrying won't help. The message is safe to store on the run."""


async def send_email(path: Path, recipients: list[str], subject: str, body: str) -> None:
    """One message per batch, with recipients hidden from each other.

    A failure part-way is retried from the start, so earlier batches can receive
    the report twice.
    """
    if not (settings.smtp_host and settings.smtp_from):
        raise DeliveryError("Email delivery is not configured.")
    limit = settings.email_max_attachment_mb
    if path.stat().st_size > limit * 1024 * 1024:
        raise DeliveryError(f"Report is larger than the {limit} MB email limit; use S3 delivery.")

    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = settings.smtp_from
    message["Subject"] = " ".join(subject.split())  # no header line breaks
    message.set_content(body)
    maintype, subtype = (mimetypes.guess_type(path.name)[0] or "application/octet-stream").split("/")
    message.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)

    size = settings.smtp_batch_size
    for start in range(0, len(recipients), size):
        refused, _ = await aiosmtplib.send(
            message,
            sender=settings.smtp_from,
            recipients=recipients[start:start + size],
            hostname=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_username or None,
            password=settings.smtp_password or None,
            start_tls=settings.smtp_starttls,
            timeout=120,
        )
        if refused:
            logger.warning("%d recipients refused for %s", len(refused), path.name)


async def upload_to_connector(
    db: AsyncSession, org_id: int, connector_id: uuid.UUID, run_id: uuid.UUID, path: Path
) -> str:
    """Upload under ``reports/<run_id>/`` so a retry overwrites its own file."""
    try:
        await validate_delivery_connector(db, org_id, connector_id)
    except TemplateRuleError as exc:
        raise DeliveryError(str(exc)) from None
    connector = (
        await db.execute(
            select(Connector).where(Connector.id == connector_id, Connector.org_id == org_id)
        )
    ).scalar_one()
    config = connector.connection_config or {}
    if not all(config.get(key) for key in ("bucket", "access_key", "secret_key")):
        raise DeliveryError("Delivery connector has no bucket or credentials.")
    key = folder_key(connector, "reports", f"{run_id}/{path.name}")
    await put_file(connector, key, str(path))
    return key
