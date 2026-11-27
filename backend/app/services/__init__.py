"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.device_registry import DeviceRegistryService
from app.services.protocol_cfg import ProtocolCfgService
from app.services.msg_decode import MsgDecodeService
from app.services.msg_router import MsgRouterService
from app.services.ts_point import TsPointService
from app.services.ts_store import TsStoreService
from app.services.downsample import DownsampleService
from app.services.alarm_trigger import AlarmTriggerService
from app.services.firmware_ota import FirmwareOtaService
from app.services.gateway_mgmt import GatewayMgmtService
from app.services.shadow_dev import ShadowDevService
from app.services.data_gap import DataGapService
from app.services.batch_export import BatchExportService
from app.services.rule_engine import RuleEngineService
from app.services.edge_cache import EdgeCacheService
from app.services.tag_binding import TagBindingService
from app.services.data_stream import DataStreamService
from app.services.aggregate_sink import AggregateSinkService
from app.services.review_archive import ReviewArchiveService
from app.services.accident_review import AccidentReviewService
from app.services.accident_archive import AccidentArchiveService
from app.services.accident_review_archive import AccidentReviewArchiveService
from app.services.decode_archive import DecodeArchiveService
from app.services.msg_archive import MsgArchiveService
from app.services.review_record import ReviewRecordService
from app.services.evidence_archive import EvidenceArchiveService
from app.services.review_case import ReviewCaseService
from app.services.case_archive import CaseArchiveService
from app.services.frame_archive import FrameArchiveService
from app.services.decode_review import DecodeReviewService
from app.services.incident_review import IncidentReviewService
from app.services.incident_archive import IncidentArchiveService

SERVICES: dict[str, BaseModuleService] = {
    "device_registry": DeviceRegistryService(),
    "protocol_cfg": ProtocolCfgService(),
    "msg_decode": MsgDecodeService(),
    "msg_router": MsgRouterService(),
    "ts_point": TsPointService(),
    "ts_store": TsStoreService(),
    "downsample": DownsampleService(),
    "alarm_trigger": AlarmTriggerService(),
    "firmware_ota": FirmwareOtaService(),
    "gateway_mgmt": GatewayMgmtService(),
    "shadow_dev": ShadowDevService(),
    "data_gap": DataGapService(),
    "batch_export": BatchExportService(),
    "rule_engine": RuleEngineService(),
    "edge_cache": EdgeCacheService(),
    "tag_binding": TagBindingService(),
    "data_stream": DataStreamService(),
    "aggregate_sink": AggregateSinkService(),
    # 事故复核档案：规范 key 与常见命名别名共享同一实现与内存表。
    "review_archive": ReviewArchiveService(),
    "review_archives": ReviewArchiveService(),
    "review_record": ReviewRecordService(),
    "review_records": ReviewRecordService(),
    "accident_review": AccidentReviewService(),
    "accident_reviews": AccidentReviewService(),
    "accident_archive": AccidentArchiveService(),
    "accident_archives": AccidentArchiveService(),
    "accident_review_archive": AccidentReviewArchiveService(),
    "accident_review_archives": AccidentReviewArchiveService(),
    "decode_archive": DecodeArchiveService(),
    "decode_archives": DecodeArchiveService(),
    "msg_archive": MsgArchiveService(),
    "msg_archives": MsgArchiveService(),
    "evidence_archive": EvidenceArchiveService(),
    "evidence_archives": EvidenceArchiveService(),
    "review_case": ReviewCaseService(),
    "review_cases": ReviewCaseService(),
    "case_archive": CaseArchiveService(),
    "case_archives": CaseArchiveService(),
    "frame_archive": FrameArchiveService(),
    "frame_archives": FrameArchiveService(),
    "decode_review": DecodeReviewService(),
    "incident_review": IncidentReviewService(),
    "incident_reviews": IncidentReviewService(),
    "incident_archive": IncidentArchiveService(),
    "incident_archives": IncidentArchiveService(),
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
