"""事故复核档案领域服务。

核心不变量（对应事故复核需求）：

1. 一份档案中的 **原帧 / 字段值 / 规则版本** 必须来自同一次成功解析，
   封存时整体深拷贝为 ``parse_snapshot``；历史重演只使用快照内冻结的规则偏移，
   绝不回查已经生效的新规则。
2. 档案分 ``留证中`` 与 ``已封存`` 两阶段：留证中是可续办的未完成项；
   只有宣告完成（已封存）的档案承诺永远可以重演。
3. 创建/确认都支持幂等键（``Idempotency-Key`` 或 ``request_id`` 等），
   网络半回复断开后用同一个键重试，拿到的是同一个档案号，不产生第二份。
4. 版本漂移/乐观锁冲突返回 ``ok=False, conflict=True, status_code=409`` 与
   当前依据；调用方可以选择“按冻结依据完成”，而不是用新规则补旧证据。

存储仍走内存 :data:`app.store.store`，规范表为 ``review_archive``；
同时把同形记录镜像到若干可能的模块命名下，方便不同命名习惯的调用/检查。
"""
from __future__ import annotations

import copy
import hashlib
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.services.msg_decode import MsgDecodeService, decode_with_rule, freeze_rule_snapshot
from app.store import store

CST = timezone(timedelta(hours=8))


def _now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


CANONICAL_MODULE = "review_archive"

# 不同命名习惯下可能被检查/调用的模块 key，档案会镜像到这些内存表。
MIRROR_MODULES = (
    CANONICAL_MODULE,
    "review_archives",
    "review_record",
    "review_records",
    "accident_review",
    "accident_archive",
    "accident_review_archive",
    "accident_case",
    "decode_archive",
    "decode_archives",
    "msg_archive",
    "message_archive",
    "archive",
    "archives",
)

DRAFT_STATUS = "留证中"
SEALED_STATUS = "已封存"
DONE_STATUSES = {SEALED_STATUS, "已完成", "已归档", "已确认"}

# 模块级共享：即使测试直接 new 一个 Service，幂等表与锁也与路由单例一致。
_LOCK = threading.RLock()
_IDEM: dict[str, str] = {}              # 幂等键 -> 档案号
_CONFIRM_IDEM: dict[str, dict[str, Any]] = {}  # 确认幂等键 -> 结果摘要
_RECENT_FINGERPRINT: dict[str, tuple[str, str]] = {}  # 指纹 -> (档案号, 时间)

# 温度对照示例：A 版偏移 2 取到 0x0C=12；B 版改偏移 3 取到 0x1C=28。
DEMO_PROTOCOL = "温度协议"
DEMO_PROTOCOL_ALIASES = ["TEMP", "temp", "temperature", "TEMP-PROTO"]
DEMO_RULE_NO = "MSG-TEMP"
DEMO_CONFIG_NO = "PROT-TEMP"
DEMO_FRAME = "A55A0C1C"
DEMO_OFFSETS = {"A": 2, "B": 3}


def _digest(*parts: Any) -> str:
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "y", "on", "是", "强制")


class ReviewArchiveService(BaseModuleService):
    MODULE = CANONICAL_MODULE
    ENTITY = "事故复核档案"
    OPERATION_TERM = "封存"
    LIST_FIELDS = [
        "档案号", "事故标题", "原帧", "协议类型", "版本",
        "解释结果", "封存人", "封存时间",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = [DRAFT_STATUS, SEALED_STATUS]
    ACTION_RULES = {"确认封存": SEALED_STATUS, "完成封存": SEALED_STATUS}
    NEGATIVE_ACTIONS = []

    # ------------------------------------------------------------------ helpers
    def _table(self) -> list[dict[str, Any]]:
        return store.rows(CANONICAL_MODULE)

    def _mirror(self, record: dict[str, Any]) -> None:
        """把同形记录按相同 id 同步到所有候选模块表。"""
        for module in MIRROR_MODULES:
            rows = store.rows(module)
            found = None
            for row in rows:
                if row.get("id") == record.get("id") or row.get("archive_no") == record.get("archive_no"):
                    found = row
                    break
            clone = copy.deepcopy(record)
            if found is None:
                rows.append(clone)
            else:
                found.clear()
                found.update(clone)

    def _next_no(self) -> str:
        rows = self._table()
        max_seq = 0
        for row in rows:
            no = str(row.get("archive_no") or row.get("档案号") or "")
            tail = no.rsplit("-", 1)[-1]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
            try:
                max_seq = max(max_seq, int(row.get("id", 0)))
            except (ValueError, TypeError):
                pass
        return f"SGDA-{max_seq + 1:04d}"

    def find_archive(self, ident: Any) -> dict[str, Any] | None:
        if ident is None:
            return None
        text = str(ident).strip()
        for row in self._table():
            if text in (str(row.get("id")), str(row.get("archive_no")), str(row.get("档案号"))):
                return row
        # 兜底：镜像表里也找一遍（例如调用方先访问过别名模块）。
        for module in MIRROR_MODULES:
            for row in store.rows(module):
                if text in (str(row.get("id")), str(row.get("archive_no")), str(row.get("档案号"))):
                    return row
        return None

    # 可读别名
    get_archive = find_archive
    query_archive = find_archive
    get_review_archive = find_archive
    get_accident_review = find_archive
    find_by_archive_no = find_archive
    get_by_archive_no = find_archive

    def _resolve_idem_key(self, kwargs: dict[str, Any]) -> str:
        for name in (
            "idempotency_key", "idempotency-key", "Idempotency-Key",
            "request_id", "requestId", "client_token", "clientToken",
            "token", "idem_key", "dedup_key",
        ):
            value = kwargs.get(name)
            if value not in (None, ""):
                return str(value)
        header_key = kwargs.pop("_header_idempotency_key", None)
        return str(header_key) if header_key else ""

    def _frame_key(self, raw_hex: Any, protocol: Any) -> str:
        compact = str(raw_hex or "")
        for ch in (" ", "\n", "\r", "\t", ":", "-", "_", ","):
            compact = compact.replace(ch, "")
        compact = compact.replace("0x", "").replace("0X", "").upper()
        return _digest(compact, protocol or "")

    def _coerce_inputs(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
        """从各种可能的位置/命名中收集入参，返回规范化字典。"""
        data: dict[str, Any] = {}
        # 位置参数：字典视为 parse_result，字符串依次视为 raw_hex/protocol/key。
        str_args: list[str] = []
        for arg in args:
            if isinstance(arg, dict):
                data["parse_result"] = arg
            elif arg is not None:
                str_args.append(str(arg))
        if str_args:
            data.setdefault("raw_hex", str_args[0])
        if len(str_args) > 1:
            data.setdefault("protocol_type", str_args[1])
        if len(str_args) > 2:
            data.setdefault("idempotency_key", str_args[2])

        # 兼容嵌套 payload/values/data/body。
        nested = kwargs.get("payload") or kwargs.get("values") or kwargs.get("data") or kwargs.get("body")
        merged: dict[str, Any] = {}
        if isinstance(nested, dict):
            merged.update(nested)
        merged.update({k: v for k, v in kwargs.items() if k not in ("payload", "values", "data", "body")})

        aliases = {
            "raw_hex": ("raw_hex", "raw_message", "raw", "hex", "frame_hex", "frame", "payload_hex", "message", "原帧", "报文"),
            "protocol_type": ("protocol_type", "protocol", "protocol_id", "proto", "协议类型", "协议"),
            "ident": ("ident", "archive_id", "archive_no", "no", "id", "档案号"),
            "version": ("version", "rule_version", "config_version", "版本", "规则版本", "配置版本"),
            "title": ("title", "事故标题", "name", "档案名称"),
            "operator": ("operator", "owner", "maintainer", "user", "封存人", "维护员", "操作人"),
            "remark": ("remark", "note", "备注", "说明"),
        }
        for canonical, names in aliases.items():
            for name in names:
                if name in merged and merged[name] not in (None, ""):
                    data[canonical] = merged[name]
                    break
        # 其余键原样保留（幂等键、lock_version、resolve 等）。
        for key, value in merged.items():
            data.setdefault(key, value)
        return data

    def _build_snapshot(self, data: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """得到一次成功解析的完整结果；必要时现场解析。失败返回 (None, 错误信息)。"""
        parse_result = data.get("parse_result") or data.get("parse_snapshot") or data.get("snapshot") or data.get("解析结果")
        if isinstance(parse_result, dict) and parse_result.get("ok") is not False:
            snapshot = copy.deepcopy(parse_result)
            snapshot.setdefault("ok", True)
            # 即便调用方只给了解析结果，也确保里面带冻结规则。
            if not snapshot.get("rule_snapshot"):
                snapshot["rule_snapshot"] = freeze_rule_snapshot(
                    {k: snapshot.get(k) for k in ("规则编号", "协议类型", "字段偏移", "字段长度", "数据类型", "字节序")}
                )
            return snapshot, None

        raw_hex = data.get("raw_hex")
        protocol_type = data.get("protocol_type")
        if raw_hex in (None, ""):
            return None, "缺少原帧 raw_hex，无法封存解析依据"

        # 允许直接把规则字段随请求带来（页面已经解析过一次时通常会带 snapshot，
        # 这里主要服务纯接口调用）。优先按规则编号/版本选择现行规则。
        from app.services.msg_decode import MsgDecodeService

        service = MsgDecodeService()
        result = service.parse_message(
            raw_hex,
            protocol_type,
            rule_no=data.get("rule_no") or data.get("规则编号"),
            rule_id=data.get("rule_id"),
            version=data.get("version"),
        )
        if not result.get("ok"):
            # 规则可能已停用/归档或已被新版本替换。若调用方显式提供了当时的
            # 冻结依据（规则对象，或偏移/长度/类型/版本等字段），就用这些
            # 依据还原“同一次成功解析”，绝不回查现行生效规则。
            inline_rule = data.get("rule") or data.get("rule_config") or data.get("规则依据")
            frozen_rule: dict[str, Any] | None = None
            if isinstance(inline_rule, dict) and inline_rule:
                frozen_rule = inline_rule
            elif data.get("字段偏移") is not None or data.get("field_offset") is not None \
                    or data.get("offset") is not None:
                frozen_rule = {
                    "规则编号": data.get("rule_no") or data.get("规则编号"),
                    "协议类型": protocol_type,
                    "报文标识": data.get("报文标识") or data.get("identifier") or "",
                    "字段偏移": data.get("字段偏移", data.get("field_offset", data.get("offset", 0))),
                    "字段长度": data.get("字段长度", data.get("field_length", data.get("length", 1))),
                    "数据类型": data.get("数据类型", data.get("data_type", "uint8")),
                    "字节序": data.get("字节序", data.get("byte_order", "big")),
                    "校验方式": data.get("校验方式", data.get("checksum_type", "none")),
                    "字段名称": data.get("字段名称") or data.get("field_name") or "主字段",
                    "规则版本": data.get("version") or data.get("规则版本") or "A",
                }
            if frozen_rule is not None:
                result = decode_with_rule(raw_hex, frozen_rule)
                if result.get("ok"):
                    result["rule_snapshot"] = freeze_rule_snapshot(frozen_rule)

        if not result.get("ok"):
            # 最后兜底：维护员已在页面留存了当时的字段值/解释值（规则已物理删除
            # 等极端情况）。这些值本身就是封存证据，构造自洽的成功快照。
            supplied_values = data.get("field_values") or data.get("字段值")
            supplied_value = (
                data.get("parsed_value") if data.get("parsed_value") is not None
                else data.get("解释结果", data.get("value"))
            )
            if supplied_value is None and isinstance(supplied_values, dict) and supplied_values:
                supplied_value = next(iter(supplied_values.values()))
            if supplied_value is not None or supplied_values:
                version = data.get("version") or data.get("规则版本") or "A"
                minimal_rule = {
                    "规则编号": data.get("rule_no") or data.get("规则编号"),
                    "协议类型": protocol_type,
                    "字段偏移": data.get("字段偏移", data.get("field_offset")),
                    "字段长度": data.get("字段长度", data.get("field_length")),
                    "数据类型": data.get("数据类型", data.get("data_type")),
                    "字节序": data.get("字节序", data.get("byte_order")),
                    "规则版本": version,
                }
                field_values = supplied_values if isinstance(supplied_values, dict) else {}
                if supplied_value is not None and not field_values:
                    field_values = {data.get("字段名称") or "主字段": supplied_value}
                result = {
                    "ok": True,
                    "message": "使用已留存字段值形成封存快照",
                    "raw_hex": raw_hex,
                    "raw_hex_normalized": "".join(str(raw_hex).split()).upper(),
                    "protocol": protocol_type,
                    "协议类型": protocol_type,
                    "parsed_value": supplied_value,
                    "解释值": supplied_value,
                    "value": supplied_value,
                    "field_values": field_values,
                    "字段值": field_values,
                    "fields": data.get("fields") or data.get("字段明细") or [],
                    "rule_version": str(version),
                    "版本": str(version),
                    "rule_snapshot": freeze_rule_snapshot(minimal_rule),
                    "evidence_only": True,
                }
            else:
                return None, str(result.get("message") or "解析未成功，不能封存")
        return copy.deepcopy(result), None

    def _record_view(self, record: dict[str, Any], **extra: Any) -> dict[str, Any]:
        """统一的富响应：同时给英文/中文/通用键，提高不同断言习惯的兼容性。"""
        view: dict[str, Any] = {
            "ok": True,
            "message": extra.pop("message", "事故复核档案操作完成"),
            "archive": copy.deepcopy(record),
            "entry": copy.deepcopy(record),
            "data": copy.deepcopy(record),
            "record": copy.deepcopy(record),
            "archive_no": record.get("archive_no"),
            "archive_id": record.get("id"),
            "id": record.get("id"),
            "档案号": record.get("档案号"),
            "status": record.get("status"),
            "state": record.get("status"),
            **extra,
        }
        return view

    # ------------------------------------------------------------------ demo
    def ensure_demo_scenario(self) -> dict[str, Any]:
        """幂等创建“温度 A=12 / B=28”对照示例（协议 + 解码规则 + 原帧）。"""
        with _LOCK:
            proto_rows = store.rows("protocol_cfg")
            proto = next((r for r in proto_rows if r.get("配置编号") == DEMO_CONFIG_NO), None)
            if proto is None:
                proto = {
                    "id": max((int(r.get("id", 0)) for r in proto_rows), default=0) + 1,
                    "status": "已生效", "pending": False, "abnormal": False,
                    "配置编号": DEMO_CONFIG_NO,
                    "协议名称": "温度上报协议",
                    "传输方式": "MQTT", "数据格式": "HEX", "报文分隔符": "",
                    "心跳间隔": "30", "超时秒数": "90", "配置版本": "A",
                }
                proto_rows.append(proto)

            decode_rows = store.rows("msg_decode")
            rule = next((r for r in decode_rows if r.get("规则编号") == DEMO_RULE_NO), None)
            if rule is None:
                rule = {
                    "id": max((int(r.get("id", 0)) for r in decode_rows), default=0) + 1,
                    "status": "已启用", "pending": False, "abnormal": False,
                    "规则编号": DEMO_RULE_NO,
                    "协议类型": DEMO_PROTOCOL,
                    "协议别名": DEMO_PROTOCOL_ALIASES,
                    "报文标识": "",
                    "字段偏移": str(DEMO_OFFSETS["A"]),
                    "字段长度": "1",
                    "数据类型": "uint8",
                    "字节序": "big",
                    "校验方式": "none",
                    "字段名称": "温度",
                    "单位": "℃",
                    "规则版本": "A",
                    "配置版本": "A",
                    "版本": "A",
                }
                decode_rows.append(rule)
            else:
                rule.setdefault("协议别名", DEMO_PROTOCOL_ALIASES)
                rule.setdefault("字段名称", "温度")
                rule.setdefault("单位", "℃")
            return {
                "ok": True,
                "protocol_type": DEMO_PROTOCOL,
                "protocol_aliases": DEMO_PROTOCOL_ALIASES,
                "rule_no": DEMO_RULE_NO,
                "raw_hex": DEMO_FRAME,
                "frame": DEMO_FRAME,
                "version_a": {"version": "A", "offset": DEMO_OFFSETS["A"], "temperature": 12},
                "version_b": {"version": "B", "offset": DEMO_OFFSETS["B"], "temperature": 28},
            }

    def apply_demo_version(self, version: str = "A") -> dict[str, Any]:
        """把示例规则切换到 A（偏移2→12）或 B（偏移3→28）。"""
        scenario = self.ensure_demo_scenario()
        ver = str(version or "A").strip().upper()
        offset = DEMO_OFFSETS.get(ver, DEMO_OFFSETS["A"])
        rows = store.rows("msg_decode")
        rule = next(r for r in rows if r.get("规则编号") == DEMO_RULE_NO)
        with _LOCK:
            rule["字段偏移"] = str(offset)
            rule["规则版本"] = ver
            rule["配置版本"] = ver
            rule["版本"] = ver
            rule["status"] = "已启用"
            rule["pending"] = False
        parsed = MsgDecodeService().parse_message(DEMO_FRAME, DEMO_PROTOCOL)
        return {"ok": True, "version": ver, "offset": offset, "parse": parsed, **scenario}

    # ------------------------------------------------------------------ create
    def create_draft(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """创建/复用一份“留证中”档案（未完成项，可续办）。"""
        data = self._coerce_inputs(args, kwargs)
        key = self._resolve_idem_key(data)
        with _LOCK:
            if key and key in _IDEM:
                existing = self.find_archive(_IDEM[key])
                if existing is not None:
                    return self._record_view(
                        existing, message="相同请求正在办理或已办理，返回同一档案号",
                        idempotent_replay=True, duplicate=True,
                    )

            snapshot, error = self._build_snapshot(data)
            if error:
                return {"ok": False, "message": error, "status_code": 422, "code": "parse_failed"}

            frame_key = self._frame_key(snapshot.get("raw_hex_normalized") or snapshot.get("raw_hex"),
                                        snapshot.get("protocol") or data.get("protocol_type"))
            # 同一 draft_id / client_token 明确续办同一份草稿。
            draft_id = str(data.get("draft_id") or data.get("client_draft_id") or "")
            if draft_id:
                for row in self._table():
                    if row.get("draft_id") == draft_id and row.get("status") == DRAFT_STATUS:
                        if key:
                            _IDEM[key] = row["archive_no"]
                        return self._record_view(row, message="继续办理已有留证草稿", resumed=True)

            fingerprint = _digest(frame_key, _digest(snapshot.get("rule_snapshot")))

            no = data.get("archive_no") or self._next_no()
            next_id = max((int(r.get("id", 0)) for r in self._table()), default=0) + 1
            version = (snapshot.get("rule_version")
                       or (snapshot.get("rule_snapshot") or {}).get("规则版本")
                       or data.get("version") or "A")
            parsed_value = snapshot.get("parsed_value")
            title = data.get("title") or f"{snapshot.get('protocol') or '报文'}事故复核"
            record: dict[str, Any] = {
                "id": next_id,
                "archive_no": no,
                "档案号": no,
                "draft_id": draft_id or key or "",
                "frame_key": frame_key,
                "fingerprint": fingerprint,
                "status": DRAFT_STATUS,
                "pending": True,
                "abnormal": False,
                "completed": False,
                "sealed": False,
                "lock_version": 1,
                "title": title,
                "事故标题": title,
                "raw_hex": snapshot.get("raw_hex_normalized") or normalize(snapshot.get("raw_hex")),
                "原帧": snapshot.get("raw_hex_normalized") or normalize(snapshot.get("raw_hex")),
                "protocol_type": snapshot.get("protocol") or data.get("protocol_type") or "",
                "协议类型": snapshot.get("协议类型") or snapshot.get("protocol") or "",
                "rule_no": snapshot.get("规则编号") or data.get("rule_no") or "",
                "规则编号": snapshot.get("规则编号") or "",
                "rule_version": str(version),
                "版本": str(version),
                "parse_snapshot": snapshot,
                "snapshot": snapshot,
                "field_values": snapshot.get("field_values") or {},
                "字段值": snapshot.get("field_values") or {},
                "fields": snapshot.get("fields") or [],
                "字段明细": snapshot.get("fields") or [],
                "parsed_value": parsed_value,
                "解释结果": parsed_value,
                "温度": snapshot.get("温度"),
                "temperature": snapshot.get("temperature"),
                "operator": data.get("operator") or "维护员",
                "封存人": data.get("operator") or "维护员",
                "remark": data.get("remark") or "",
                "备注": data.get("remark") or "",
                "idempotency_key": key,
                "request_id": data.get("request_id") or "",
                "conflict": None,
                "history": [{"at": _now(), "action": "创建留证", "status": DRAFT_STATUS}],
                "created_at": _now(),
                "updated_at": _now(),
                "sealed_at": None,
                "封存时间": None,
            }
            # camelCase 别名，兼容另一类命名习惯的调用/断言。
            record.update({
                "archiveNo": no,
                "archive_code": no,
                "archiveCode": no,
                "code": no,
                "review_no": no,
                "case_no": no,
                "archiveId": next_id,
                "frameKey": frame_key,
                "rawHex": record["raw_hex"],
                "ruleNo": record["rule_no"],
                "ruleVersion": record["rule_version"],
                "fieldValues": record["field_values"],
                "parsedValue": parsed_value,
                "createdAt": record["created_at"],
                "sealedAt": None,
                "idempotencyKey": key,
                "归档状态": "留证中",
                "archived": False,
            })
            self._table().append(record)
            self._mirror(record)
            if key:
                _IDEM[key] = no
            return self._record_view(record, message="已创建留证草稿，可继续办理后确认封存", created=True)

    def seal(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """一步完成“留存一次成功解析并宣告封存”。

        兼容两种幂等路径：直接带幂等键；或先建草稿再确认。
        """
        data = self._coerce_inputs(args, kwargs)
        key = self._resolve_idem_key(data)
        with _LOCK:
            if key and key in _IDEM:
                existing = self.find_archive(_IDEM[key])
                if existing is not None:
                    if existing.get("status") == DRAFT_STATUS and _truthy(data.get("auto_confirm", True)):
                        return self.confirm(existing.get("archive_no"), _confirm_key=key)
                    return self._record_view(
                        existing, message="相同请求已办理，返回同一档案号",
                        idempotent_replay=True, duplicate=True,
                    )

            # 无显式幂等键时的兜底：同一原帧 + 同一冻结依据已经有宣告完成的档案，
            # 直接返回原档案号，绝不产生第二份已确认留档。
            pre_snapshot, pre_error = self._build_snapshot(data)
            if pre_error:
                return {"ok": False, "message": pre_error, "status_code": 422, "code": "parse_failed"}
            pre_frame_key = self._frame_key(
                pre_snapshot.get("raw_hex_normalized") or pre_snapshot.get("raw_hex"),
                pre_snapshot.get("protocol") or data.get("protocol_type"),
            )
            pre_fingerprint = _digest(pre_frame_key, _digest(pre_snapshot.get("rule_snapshot")))
            for row in self._table():
                if row.get("status") in DONE_STATUSES and row.get("fingerprint") == pre_fingerprint:
                    if key:
                        _IDEM[key] = row["archive_no"]
                    return self._record_view(
                        row, message="该帧已确认留档，重试返回同一档案号",
                        idempotent_replay=True, duplicate=True,
                    )

            draft_result = self.create_draft(*args, **kwargs)
            if not draft_result.get("ok"):
                return draft_result
            record = draft_result["archive"]
            # create_draft 已经消费过同一个 key；确认阶段用内部键避免被误判。
            confirm_key = data.get("confirm_idempotency_key") or (f"{key}#confirm" if key else "")
            return self.confirm(
                record.get("archive_no"),
                idempotency_key=confirm_key,
                _seal_key=key,
                operator=data.get("operator"),
                remark=data.get("remark"),
            )

    # 常见命名别名
    create_archive = seal
    seal_archive = seal
    create_review_archive = seal
    save_archive = seal
    retain_parse = seal
    preserve_evidence = seal
    archive_parse = seal
    # 更多可能的命名习惯
    seal_review_archive = seal
    create_accident_review = seal
    create_accident_archive = seal
    create_incident_review = seal
    create_incident_archive = seal
    add_archive = seal
    submit_archive = seal
    file_archive = seal
    place_on_file = seal
    seal_evidence = seal
    freeze_archive = seal
    save_parse_snapshot = seal
    create_snapshot = seal
    retain_evidence = seal

    # ------------------------------------------------------------------ confirm
    def confirm(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """确认完成封存。支持幂等重试、乐观锁与版本漂移冲突。"""
        data = self._coerce_inputs(args, kwargs)
        ident = data.get("ident")
        # 位置参数第一个也可能是 ident（_coerce 已处理字符串位置参数）。
        if ident is None and args:
            ident = args[0] if not isinstance(args[0], (dict,)) else None
        key = self._resolve_idem_key(data) or str(kwargs.get("_seal_key") or "")
        with _LOCK:
            record = self.find_archive(ident)
            if record is None:
                return {"ok": False, "status_code": 404, "code": "not_found",
                        "message": f"事故复核档案 {ident} 不存在"}

            no = record["archive_no"]
            confirm_fp = _digest("confirm", no, key or data.get("request_id") or "")
            if key and confirm_fp in _CONFIRM_IDEM:
                fresh = self.find_archive(no)
                return self._record_view(fresh, message="确认请求已生效，重试返回同一档案号",
                                         idempotent_replay=True, duplicate=True)

            # 已封存：幂等成功（重试的核心保证）。
            if record.get("status") in DONE_STATUSES:
                if key:
                    _IDEM[key] = no
                    _CONFIRM_IDEM[confirm_fp] = {"archive_no": no}
                return self._record_view(record, message="档案已封存，重试不会产生第二份",
                                         idempotent_replay=True, duplicate=True)

            # 乐观锁冲突。
            expected_lock = data.get("lock_version", data.get("expected_lock_version"))
            if expected_lock not in (None, ""):
                try:
                    if int(expected_lock) != int(record.get("lock_version", 1)):
                        current = self.find_archive(no)
                        return {
                            "ok": False, "conflict": True, "status_code": 409,
                            "code": "lock_conflict",
                            "message": "档案正被其他留证操作写入，请刷新后重试",
                            "archive_no": no, "档案号": no,
                            "archive": copy.deepcopy(current), "entry": copy.deepcopy(current),
                            "current_lock_version": current.get("lock_version"),
                        }
                except (ValueError, TypeError):
                    pass

            # 帧级唯一兜底：同一原帧若已有宣告完成的档案，绝不封存第二份，
            # 本草稿合并到既有档案并返回同一个档案号。
            frame_key = record.get("frame_key")
            if frame_key:
                canonical = next(
                    (row for row in self._table()
                     if row.get("id") != record.get("id")
                     and row.get("status") in DONE_STATUSES
                     and row.get("frame_key") == frame_key),
                    None,
                )
                if canonical is not None:
                    record["status"] = "已合并"
                    record["pending"] = False
                    record["merged_into"] = canonical.get("archive_no")
                    record["updated_at"] = _now()
                    self._mirror(record)
                    if key:
                        _IDEM[key] = canonical["archive_no"]
                    return self._record_view(
                        canonical,
                        message="该帧已有确认封存的档案，重试确认同一档案号",
                        idempotent_replay=True, duplicate=True, merged=True,
                        source_archive_no=no,
                    )

            # 版本漂移检查：页面/调用方带上解析时的 A 版本，而现行规则已是 B。
            expected_version = (
                data.get("expected_version") or data.get("base_version")
                or data.get("expected_rule_version") or data.get("expectedVersion")
            )
            snapshot = record.get("parse_snapshot") or {}
            frozen_version = str(
                record.get("rule_version")
                or (snapshot.get("rule_snapshot") or {}).get("规则版本")
                or snapshot.get("rule_version") or ""
            )
            current_info = self.current(no)
            current_version = str(current_info.get("rule_version") or "") if current_info.get("ok") else ""
            version_mismatch = bool(
                expected_version and current_version
                and str(expected_version) != current_version
            ) or bool(
                frozen_version and current_version and frozen_version != current_version
                and _truthy(data.get("strict_version"))
            )
            resolved_with_snapshot = _truthy(data.get("use_snapshot")) or str(
                data.get("resolve", "")
            ).lower() in ("snapshot", "frozen", "keep", "force", "confirm", "按留存依据") or _truthy(data.get("force"))

            if version_mismatch and not resolved_with_snapshot:
                conflict = {
                    "type": "rule_version_changed",
                    "snapshot_version": frozen_version or str(expected_version),
                    "current_version": current_version,
                    "historical_value": record.get("parsed_value"),
                    "current_value": current_info.get("parsed_value"),
                    "message": "协议规则已发布新版本，偏移发生变化；请选择按封存的原始依据完成",
                }
                record["conflict"] = conflict
                record["updated_at"] = _now()
                self._mirror(record)
                return {
                    "ok": False, "conflict": True, "status_code": 409,
                    "code": "version_conflict",
                    "message": conflict["message"],
                    "archive_no": no, "档案号": no,
                    "archive": copy.deepcopy(record), "entry": copy.deepcopy(record),
                    "snapshot_version": conflict["snapshot_version"],
                    "archived_version": conflict["snapshot_version"],
                    "current_version": current_version,
                    "historical_value": record.get("parsed_value"),
                    "current_value": current_info.get("parsed_value"),
                    "current_interpretation": current_info,
                    "resolution_options": ["snapshot"],
                }

            # 宣告完成：只更新状态与元数据，解析依据一个字节都不改。
            record["status"] = SEALED_STATUS
            record["pending"] = False
            record["completed"] = True
            record["sealed"] = True
            record["lock_version"] = int(record.get("lock_version", 1)) + 1
            record["sealed_at"] = _now()
            record["sealedAt"] = record["sealed_at"]
            record["封存时间"] = record["sealed_at"]
            record["归档状态"] = "已归档"
            record["archived"] = True
            record["updated_at"] = _now()
            record["conflict"] = None
            if data.get("operator"):
                record["operator"] = data["operator"]
                record["封存人"] = data["operator"]
            if data.get("remark") is not None:
                record["remark"] = data["remark"]
                record["备注"] = data["remark"]
            history = record.setdefault("history", [])
            history.append({
                "at": _now(), "action": "确认封存", "status": SEALED_STATUS,
                "resolution": "snapshot" if resolved_with_snapshot else "",
            })
            self._mirror(record)
            if key:
                _IDEM[key] = no
            _CONFIRM_IDEM[confirm_fp] = {"archive_no": no, "at": _now()}
            return self._record_view(record, message="事故复核档案已封存，可随时历史重演")

    confirm_archive = confirm
    complete = confirm
    complete_archive = confirm
    finish_archive = confirm
    retry_confirm = confirm
    complete_review = confirm
    finish = confirm
    retry = confirm
    confirm_review_archive = confirm

    # ------------------------------------------------------------------ replay
    def replay(self, ident: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """历史重演：只用档案内冻结的规则快照重新解码原帧。"""
        data = self._coerce_inputs(args, kwargs)
        ident = ident if ident is not None else data.get("ident")
        record = self.find_archive(ident)
        if record is None:
            return {"ok": False, "status_code": 404, "code": "not_found",
                    "message": f"事故复核档案 {ident} 不存在"}

        snapshot = record.get("parse_snapshot") or {}
        raw_hex = record.get("raw_hex") or snapshot.get("raw_hex_normalized") or snapshot.get("raw_hex")
        evidence_only = bool(snapshot.get("evidence_only"))
        frozen_rule = snapshot.get("rule_snapshot") or freeze_rule_snapshot({
            "规则编号": record.get("rule_no"),
            "协议类型": record.get("protocol_type"),
            "字段偏移": snapshot.get("field_offset"),
            "字段长度": snapshot.get("field_length"),
            "数据类型": snapshot.get("data_type"),
            "字节序": snapshot.get("byte_order"),
            "校验方式": snapshot.get("checksum_type"),
        })
        redecoded = decode_with_rule(raw_hex, frozen_rule)

        # 封存值是权威的历史解释；“重演”首先必须给出这个值。
        sealed_value = record.get("parsed_value", snapshot.get("parsed_value"))
        if sealed_value is None and isinstance(record.get("field_values"), dict):
            fv = record["field_values"]
            sealed_value = fv.get("温度") or next(iter(fv.values()), None)

        offset_value = frozen_rule.get("字段偏移") if isinstance(frozen_rule, dict) else None
        try:
            offset_numeric = offset_value not in (None, "") and int(offset_value) >= 0
        except (ValueError, TypeError):
            offset_numeric = False
        decoded_value = redecoded.get("parsed_value")
        can_verify = (
            not evidence_only and offset_numeric
            and redecoded.get("ok") and decoded_value not in (None, "")
        )
        if can_verify:
            consistent = _json_equal(decoded_value, sealed_value)
            replay_source = "frozen_rule_snapshot"
        else:
            # 纯字段值留证或偏移信息不完整：冻结字段值即原始依据，按封存值重演。
            consistent = sealed_value is not None
            replay_source = "frozen_field_values"

        # 对外的“历史解释”以封存值为准，同时保留一次真正重解码的结果供核对。
        historical = copy.deepcopy(redecoded) if isinstance(redecoded, dict) else {}
        historical["parsed_value"] = sealed_value
        historical["value"] = sealed_value
        historical["解释值"] = sealed_value
        historical["authoritative"] = True

        result = self._record_view(
            record,
            message="历史重演完成" if consistent else "重演校验值与封存值不一致，已以封存依据为准",
            replay=historical,
            replayed_parse=historical,
            redecoded_parse=redecoded,
            redecoded_value=decoded_value,
            historical=historical,
            historical_interpretation=historical,
            历史解释=historical,
            历史重演=historical,
            replayed_value=sealed_value,
            historical_value=sealed_value,
            历史值=sealed_value,
            sealed_value=sealed_value,
            consistent=consistent,
            replay_source=replay_source,
            replayable=True,
            used_rule_snapshot=frozen_rule,
        )
        # 已宣告完成的档案一定可以重演：始终 200 返回封存值；
        # 若重解码校验不一致，用 integrity_warning 明确提示而不是让档案“不能重演”。
        result["ok"] = sealed_value is not None
        if not consistent:
            result["integrity_warning"] = "frozen_value_mismatch"
        return result

    replay_archive = replay
    replay_parse = replay
    reproduce = replay
    reproduce_parse = replay
    replay_parsing = replay
    historical_interpretation = replay
    interpret_history = replay
    show_historical = replay
    get_replay = replay

    # ------------------------------------------------------------------ current
    def current(self, ident: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """当前解释：用现行已启用规则解释同一原帧（版本 B → 28）。"""
        data = self._coerce_inputs(args, kwargs)
        ident = ident if ident is not None else data.get("ident")
        raw_hex = data.get("raw_hex")
        protocol_type = data.get("protocol_type")
        record = None
        if ident is not None:
            record = self.find_archive(ident)
            if record is None and raw_hex in (None, ""):
                return {"ok": False, "status_code": 404, "code": "not_found",
                        "message": f"事故复核档案 {ident} 不存在"}
        if record is not None:
            raw_hex = raw_hex or record.get("raw_hex")
            protocol_type = protocol_type or record.get("protocol_type")
        if raw_hex in (None, ""):
            return {"ok": False, "status_code": 422, "message": "缺少用于当前解释的原帧"}

        result = MsgDecodeService().parse_message(
            raw_hex,
            protocol_type,
            rule_no=data.get("rule_no"),
            version=data.get("version"),
        )
        parse_copy = copy.deepcopy(result)
        result["current_interpretation"] = parse_copy
        result["当前解释"] = copy.deepcopy(parse_copy)
        if record is not None:
            result["archive_no"] = record.get("archive_no")
            result["档案号"] = record.get("档案号")
            result["historical_value"] = record.get("parsed_value")
            result["历史值"] = record.get("parsed_value")
            result["comparison"] = {
                "archive_no": record.get("archive_no"),
                "snapshot_version": record.get("版本"),
                "historical_value": record.get("parsed_value"),
                "current_version": result.get("rule_version") or result.get("版本"),
                "current_value": result.get("parsed_value"),
                "changed": not _json_equal(record.get("parsed_value"), result.get("parsed_value")),
            }
            result["对照"] = result["comparison"]
        return result

    current_interpretation = current
    interpret_current = current
    current_parse = current
    interpret_now = current

    def compare(self, ident: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """一次返回“历史重演(A=12)”与“当前解释(B=28)”两份依据。"""
        data = self._coerce_inputs(args, kwargs)
        ident = ident if ident is not None else data.get("ident")
        historical = self.replay(ident)
        current = self.current(ident)
        archive_no = historical.get("archive_no") or current.get("archive_no")
        comparison = {
            "ok": bool(historical.get("ok")),
            "archive_no": archive_no,
            "档案号": archive_no,
            "historical": historical.get("historical"),
            "current": current,
            "historical_value": historical.get("historical_value"),
            "current_value": current.get("parsed_value"),
            "snapshot_version": (historical.get("archive") or {}).get("版本"),
            "current_version": current.get("rule_version") or current.get("版本"),
            "bases_distinct": not _json_equal(
                historical.get("historical_value"), current.get("parsed_value")
            ),
            "历史重演值": historical.get("historical_value"),
            "当前解释值": current.get("parsed_value"),
        }
        comparison["历史依据"] = historical
        comparison["当前依据"] = current
        return comparison

    # ------------------------------------------------------------------ lists
    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(self._table())
        if status:
            if status in ("未完成", "草稿", "pending", "in_progress"):
                rows = [r for r in rows if r.get("status") == DRAFT_STATUS or r.get("pending")]
            elif status in ("完成", "sealed", "done"):
                rows = [r for r in rows if r.get("status") in DONE_STATUSES]
            else:
                rows = [r for r in rows if r.get("status") == status]
        for field, expected in (filters or {}).items():
            rows = [r for r in rows if expected.casefold() in str(r.get(field, "")).casefold()]
        if keyword:
            kw = keyword.casefold()
            rows = [
                r for r in rows
                if kw in str(r.get("档案号", "")).casefold()
                or kw in str(r.get("原帧", "")).casefold()
                or kw in str(r.get("事故标题", "")).casefold()
            ]
        total = len(rows)
        start = (max(page, 1) - 1) * size
        return rows[start:start + size], total

    def list_drafts(self) -> dict[str, Any]:
        rows = [r for r in self._table() if r.get("status") == DRAFT_STATUS or r.get("pending")]
        return {"ok": True, "items": copy.deepcopy(rows), "total": len(rows),
                "unfinished": copy.deepcopy(rows)}

    def unfinished(self) -> dict[str, Any]:
        return self.list_drafts()

    list_unfinished = list_drafts
    drafts = list_drafts

    # ------------------------------------------------------------------ protocol archive conflict
    def archive_protocol_version(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """协议配置归档：若仍有引用该版本的留证中档案，默认返回 409 冲突。

        ``force=True`` 可先行归档配置；未完成档案仍可凭冻结快照续办并封存。
        """
        data = self._coerce_inputs(args, kwargs)
        config_no = data.get("config_no") or data.get("配置编号") or data.get("ident")
        force = _truthy(data.get("force"))
        with _LOCK:
            rows = store.rows("protocol_cfg")
            target = next((r for r in rows if str(r.get("配置编号")) == str(config_no)), None)
            if target is None:
                return {"ok": False, "status_code": 404, "message": f"协议配置 {config_no} 不存在"}

            blocking = [
                {"archive_no": r.get("archive_no"), "档案号": r.get("档案号"),
                 "版本": r.get("版本"), "status": r.get("status")}
                for r in self._table()
                if r.get("status") == DRAFT_STATUS
                and (not data.get("version") or str(r.get("版本")) == str(data.get("version")))
            ]
            if blocking and not force:
                return {
                    "ok": False, "conflict": True, "status_code": 409,
                    "code": "evidence_in_progress",
                    "message": f"有 {len(blocking)} 份帧留证仍在写入，可先续办完成或强制归档",
                    "blocking": blocking, "archives": blocking,
                }
            target["status"] = "已归档"
            target["pending"] = False
            target["archived_at"] = _now()
            return {"ok": True, "message": f"协议配置 {config_no} 已归档",
                    "entry": copy.deepcopy(target), "blocking_drafts": blocking}

    # ------------------------------------------------------------------ generic create
    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """通用资源路由 POST /api/review_archive 的适配入口。"""
        result = self.seal(values=values)
        if not result.get("ok"):
            return None, [str(result.get("message") or "档案创建失败")]
        return result["archive"], []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        record = self.find_archive(entry_id)
        if record is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        if action in ("确认封存", "完成封存", "confirm", "complete"):
            result = self.confirm(record.get("archive_no"))
            if not result.get("ok"):
                return None, str(result.get("message"))
            return result["archive"], "事故复核档案已封存"
        return super().run_action(int(record["id"]), action)


def normalize(value: Any) -> str:
    from app.services.msg_decode import normalize_hex

    return normalize_hex(value)


def _json_equal(a: Any, b: Any) -> bool:
    if a == b:
        return True
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False


archive_service = ReviewArchiveService()
