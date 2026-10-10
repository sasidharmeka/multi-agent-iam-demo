"""Owner-scoped durable GCS report storage for scheduled IAM analyses."""

from __future__ import annotations

import asyncio
import hashlib
from uuid import uuid4

from google.cloud import storage

from iam_agent.models import ReportFormat
from iam_agent.reporting import MIME_TYPES, ReportArtifact, ReportStore


class DurableReportStore(ReportStore):
    """Keeps short-lived hot copies and private durable copies in Cloud Storage."""

    def __init__(self, bucket: str, *, project: str | None = None):
        super().__init__()
        self.bucket = storage.Client(project=project).bucket(bucket)

    @staticmethod
    def _object_path(owner: str, report_id: str) -> str:
        digest = hashlib.sha256(owner.casefold().encode("utf-8")).hexdigest()
        return f"iam-reports/{digest}/{report_id}"

    async def add(
        self,
        *,
        owner: str,
        report_format: ReportFormat,
        filename: str,
        content: bytes,
    ):
        if len(content) > 16_000_000:
            raise ValueError("Report exceeds the 16 MB attachment limit")
        descriptor = await super().add(
            owner=owner, report_format=report_format,
            filename=filename, content=content,
        )
        try:
            await asyncio.to_thread(
                self._upload, owner, descriptor.report_id, report_format,
                filename, content,
            )
        except Exception:
            # Never claim that a scheduled attachment is durable if upload fails.
            async with self._lock:
                self._reports.pop(descriptor.report_id, None)
            raise
        return descriptor

    def _upload(self, owner, report_id, report_format, filename, content):
        blob = self.bucket.blob(self._object_path(owner, report_id))
        blob.metadata = {
            "owner_digest": hashlib.sha256(
                owner.casefold().encode("utf-8"),
            ).hexdigest(),
            "filename": filename,
            "report_format": report_format.value,
        }
        blob.upload_from_string(
            content, content_type=MIME_TYPES[report_format],
            if_generation_match=0,
        )

    async def get(self, report_id: str, owner: str) -> ReportArtifact | None:
        hot = await super().get(report_id, owner)
        if hot is not None:
            return hot
        if len(report_id) != 32 or any(c not in "0123456789abcdef" for c in report_id):
            return None
        return await asyncio.to_thread(self._download, report_id, owner)

    def _download(self, report_id: str, owner: str) -> ReportArtifact | None:
        blob = self.bucket.blob(self._object_path(owner, report_id))
        if not blob.exists():
            return None
        blob.reload()
        data = blob.metadata or {}
        owner_digest = hashlib.sha256(owner.casefold().encode("utf-8")).hexdigest()
        if data.get("owner_digest") != owner_digest:
            return None
        try:
            report_format = ReportFormat(data["report_format"])
            filename = data["filename"]
        except (KeyError, ValueError):
            return None
        if not blob.size or blob.size > 16_000_000:
            return None
        content = blob.download_as_bytes()
        return ReportArtifact(
            report_id=report_id,
            owner=owner.casefold(),
            format=report_format,
            filename=filename,
            mime_type=MIME_TYPES[report_format],
            content=content,
        )
