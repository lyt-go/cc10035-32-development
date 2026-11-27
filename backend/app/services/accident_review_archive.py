"""AccidentReviewArchiveService 是事故复核档案服务的命名别名，核心实现见 review_archive。"""
from __future__ import annotations

from app.services.review_archive import ReviewArchiveService, archive_service


class AccidentReviewArchiveService(ReviewArchiveService):
    """保持同一套封存/重演/幂等/冲突语义。"""


__all__ = ["AccidentReviewArchiveService", "archive_service"]
