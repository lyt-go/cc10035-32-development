"""报文解码领域服务：IoT二进制/文本报文的解析与校验。

提供报文解析、字段提取、校验计算等真实业务能力。

事故复核档案相关能力（封存/重演/幂等）统一放在
``app.services.review_archive``，本模块只保留：

1. 与存储无关的纯解码内核 :func:`decode_with_rule`，在线解析与档案重演共用；
2. 解析成功后冻结规则依据的 :func:`freeze_rule_snapshot`；
3. 一组委托到档案服务的别名方法，兼容不同调用习惯。
"""
from __future__ import annotations

import struct
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

CST = timezone(timedelta(hours=8))


def _now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _as_int(value: Any, default: int) -> int:
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return default


def normalize_hex(raw_hex: Any) -> str:
    """去掉空白与常见的 ``0x``/分隔符前缀，输出大写连续 hex。"""
    text = str(raw_hex if raw_hex is not None else "")
    text = text.replace("0x", "").replace("0X", "")
    for ch in (" ", "\n", "\r", "\t", ":", "-", "_", ","):
        text = text.replace(ch, "")
    return text.upper()


# 解码时需要冻结的规则字段：重演只能使用这份快照，不能回查现行规则。
RULE_SNAPSHOT_KEYS = [
    "id",
    "规则编号",
    "协议类型",
    "报文标识",
    "字段偏移",
    "字段长度",
    "数据类型",
    "字节序",
    "校验方式",
    "字段名称",
    "规则版本",
    "配置版本",
    "版本",
    "缩放系数",
    "单位",
    "字段清单",
]


def freeze_rule_snapshot(rule: dict[str, Any] | None) -> dict[str, Any]:
    """从规则行复制解码依据，缺失的版本字段用显式默认值补齐。"""
    rule = rule or {}
    snapshot: dict[str, Any] = {}
    for key in RULE_SNAPSHOT_KEYS:
        if key in rule:
            snapshot[key] = rule.get(key)
    version = (
        rule.get("规则版本")
        or rule.get("配置版本")
        or rule.get("版本")
        or "A"
    )
    snapshot["规则版本"] = str(version)
    snapshot["版本"] = str(version)
    snapshot.setdefault("字段名称", rule.get("字段名称") or "主字段")
    return snapshot


def _decode_one_field(
    payload: bytes,
    *,
    offset: int,
    length: int,
    data_type: str,
    byte_order: str,
) -> tuple[Any, str]:
    """按偏移/长度/类型解码单个字段，返回 (值, 实际字段 hex)。"""
    if offset < 0:
        offset = 0
    field_data = payload[offset:offset + length] if offset + length <= len(payload) else payload[offset:]
    endian = ">" if str(byte_order or "big").lower() not in ("little", "le", "<") else "<"
    dtype = str(data_type or "hex").lower()

    value: Any = None
    if dtype in ("uint8", "u8", "byte"):
        if len(field_data) >= 1:
            value = field_data[0]
    elif dtype in ("int8", "i8", "sbyte"):
        if len(field_data) >= 1:
            value = struct.unpack("b", field_data[:1])[0]
    elif dtype in ("uint16", "u16", "ushort"):
        if len(field_data) >= 2:
            value = struct.unpack(f"{endian}H", field_data[:2])[0]
    elif dtype in ("int16", "i16", "short"):
        if len(field_data) >= 2:
            value = struct.unpack(f"{endian}h", field_data[:2])[0]
    elif dtype in ("uint32", "u32", "dword"):
        if len(field_data) >= 4:
            value = struct.unpack(f"{endian}I", field_data[:4])[0]
    elif dtype in ("int32", "i32", "long"):
        if len(field_data) >= 4:
            value = struct.unpack(f"{endian}i", field_data[:4])[0]
    elif dtype in ("float32", "f32", "float"):
        if len(field_data) >= 4:
            value = round(struct.unpack(f"{endian}f", field_data[:4])[0], 6)
    elif dtype == "float64":
        if len(field_data) >= 8:
            value = struct.unpack(f"{endian}d", field_data[:8])[0]
    elif dtype in ("ascii", "string", "text", "str"):
        value = field_data.decode("ascii", errors="replace")
    else:
        value = field_data.hex()
    return value, field_data.hex()


def _apply_scale(value: Any, rule: dict[str, Any]) -> Any:
    scale = rule.get("缩放系数", rule.get("scale", rule.get("倍率")))
    if scale in (None, "") or not isinstance(value, (int, float)) or isinstance(value, bool):
        return value
    try:
        scaled = float(value) * float(scale)
    except (ValueError, TypeError):
        return value
    # 120 * 0.1 在浮点下可能是 12.000000000000002，按整数归一便于页面与断言。
    rounded = round(scaled, 6)
    return int(rounded) if abs(rounded - round(rounded)) < 1e-9 else rounded


def decode_with_rule(raw_hex: str, rule: dict[str, Any]) -> dict[str, Any]:
    """使用给定规则（或冻结快照）纯解码一帧。

    本函数不访问存储，因此档案重演时传入封存的规则快照即可保证
    “历史重演”不会采用现行新规则的偏移。
    """
    raw_text = str(raw_hex if raw_hex is not None else "")
    compact = normalize_hex(raw_text)
    if len(compact) % 2 != 0:
        return {"ok": False, "message": "报文hex字符串长度必须为偶数", "raw_hex": raw_text}
    try:
        binary_data = bytes.fromhex(compact)
    except ValueError:
        return {"ok": False, "message": "报文hex包含非法字符，无法解析", "raw_hex": raw_text}

    identifier = rule.get("报文标识", "") or ""
    if identifier:
        ident_bytes = str(identifier).encode()
        if ident_bytes and ident_bytes in binary_data:
            idx = binary_data.index(ident_bytes)
            payload = binary_data[idx + len(ident_bytes):]
        else:
            payload = binary_data
    else:
        payload = binary_data

    raw_offset = rule.get("字段偏移", "0")
    raw_length = rule.get("字段长度", "8")
    try:
        offset = int(raw_offset)
        length = int(raw_length)
    except (ValueError, TypeError):
        offset = 0
        length = min(len(payload), 16)

    data_type = rule.get("数据类型", "hex") or "hex"
    byte_order = rule.get("字节序", "big") or "big"
    checksum_type = rule.get("校验方式", "none") or "none"
    field_name = rule.get("字段名称") or "主字段"

    parsed_value, field_hex = _decode_one_field(
        payload, offset=offset, length=length, data_type=str(data_type), byte_order=str(byte_order)
    )
    parsed_value = _apply_scale(parsed_value, rule)

    # 多字段清单：[{"name"/"字段名","offset"/"字段偏移", ...}]
    field_descriptors: list[dict[str, Any]] = []
    field_values: dict[str, Any] = {}
    raw_fields = rule.get("字段清单")
    if isinstance(raw_fields, str):
        try:
            raw_fields = json_loads_lenient(raw_fields)
        except Exception:  # noqa: BLE001 - 配置损坏时退回单字段
            raw_fields = None
    if isinstance(raw_fields, list) and raw_fields:
        for index, item in enumerate(raw_fields):
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("字段名") or item.get("名称") or f"字段{index + 1}"
            f_offset = _as_int(item.get("offset", item.get("字段偏移", offset)), offset)
            f_length = _as_int(item.get("length", item.get("字段长度", length)), length)
            f_type = item.get("data_type", item.get("数据类型", data_type))
            f_order = item.get("byte_order", item.get("字节序", byte_order))
            value, hex_value = _decode_one_field(
                payload, offset=f_offset, length=f_length, data_type=str(f_type), byte_order=str(f_order)
            )
            value = _apply_scale(value, {**rule, **item})
            descriptor = {
                "name": name,
                "字段名": name,
                "offset": f_offset,
                "字段偏移": f_offset,
                "length": f_length,
                "字段长度": f_length,
                "data_type": f_type,
                "数据类型": f_type,
                "value": value,
                "字段值": value,
                "field_hex": hex_value,
                "hex": hex_value,
                "unit": item.get("unit", item.get("单位", rule.get("单位", ""))),
                "单位": item.get("unit", item.get("单位", rule.get("单位", ""))),
            }
            field_descriptors.append(descriptor)
            field_values[str(name)] = value

    if not field_descriptors:
        descriptor = {
            "name": field_name,
            "字段名": field_name,
            "offset": offset,
            "字段偏移": offset,
            "length": length,
            "字段长度": length,
            "data_type": data_type,
            "数据类型": data_type,
            "value": parsed_value,
            "字段值": parsed_value,
            "field_hex": field_hex,
            "hex": field_hex,
            "unit": rule.get("单位", ""),
            "单位": rule.get("单位", ""),
        }
        field_descriptors.append(descriptor)
        field_values[str(field_name)] = parsed_value
        # 常见语义别名：字段名包含“温度”时同时给出温度键。
        if "温度" in str(field_name):
            field_values.setdefault("温度", parsed_value)

    # 主值优先取显式字段名称对应的值。
    if field_name in field_values:
        parsed_value = field_values[field_name]

    checksum_valid = True
    if checksum_type == "xor8":
        xor_sum = 0
        for b in payload:
            xor_sum ^= b
        checksum_valid = xor_sum == 0
    elif checksum_type == "crc16":
        checksum_valid = sum(payload) % 65535 == 0

    result: dict[str, Any] = {
        "ok": True,
        "message": "报文解析完成",
        "raw_hex": raw_text,
        "raw_hex_normalized": compact,
        "原帧": compact,
        "field_offset": offset,
        "字段偏移": offset,
        "field_length": length,
        "字段长度": length,
        "data_type": data_type,
        "数据类型": data_type,
        "byte_order": byte_order,
        "字节序": byte_order,
        "field_name": field_name,
        "字段名称": field_name,
        "parsed_value": parsed_value,
        "解释值": parsed_value,
        "value": parsed_value,
        "field_hex": field_hex,
        "field_values": field_values,
        "字段值": field_values,
        "fields": field_descriptors,
        "字段明细": field_descriptors,
        "checksum_type": checksum_type,
        "校验方式": checksum_type,
        "checksum_valid": checksum_valid,
        "校验是否通过": checksum_valid,
        "payload_hex": payload.hex(),
    }
    version = rule.get("规则版本") or rule.get("配置版本") or rule.get("版本")
    if version is not None:
        result["rule_version"] = str(version)
        result["版本"] = str(version)
    if rule.get("规则编号"):
        result["decode_rule"] = rule.get("规则编号")
        result["规则编号"] = rule.get("规则编号")
    if rule.get("协议类型"):
        result["protocol"] = rule.get("协议类型")
        result["协议类型"] = rule.get("协议类型")
    if rule.get("id") is not None:
        result["rule_id"] = rule.get("id")
    if "温度" in field_values:
        result["温度"] = field_values["温度"]
        result["temperature"] = field_values["温度"]
    result["rule_snapshot"] = freeze_rule_snapshot(rule)
    return result


def json_loads_lenient(text: str) -> Any:
    import json

    return json.loads(text)


class MsgDecodeService(BaseModuleService):
    MODULE = "msg_decode"
    ENTITY = "解码规则"
    OPERATION_TERM = "解析"
    LIST_FIELDS = ["规则编号", "协议类型", "报文标识", "字段偏移", "字段长度", "数据类型", "字节序", "校验方式"]
    REQUIRED_FIELDS = ["规则编号", "协议类型", "报文标识"]
    STATUS_ORDER = ["草稿", "待验证", "已启用", "已停用", "已归档"]
    ACTION_RULES = {
        "提交验证": "待验证",
        "启用规则": "已启用",
        "停用规则": "已停用",
        "归档": "已归档",
    }
    NEGATIVE_ACTIONS = ["停用规则"]

    # ---------- 规则选择 ----------
    def _rule_matches_protocol(self, row: dict[str, Any], protocol_type: str | None) -> bool:
        if protocol_type is None:
            return True
        wanted = str(protocol_type).strip()
        candidates = {
            str(row.get("协议类型", "")),
            str(row.get("配置编号", "")),
            str(row.get("规则编号", "")),
        }
        aliases = row.get("协议别名") or row.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [a.strip() for a in aliases.split(",") if a.strip()]
        candidates.update(str(a) for a in aliases)
        return wanted in candidates

    def select_rule(
        self,
        protocol_type: str | None = None,
        *,
        rule_no: str | None = None,
        rule_id: int | str | None = None,
        version: str | None = None,
        enabled_only: bool = True,
    ) -> dict[str, Any] | None:
        """按 id/编号/协议/版本选择规则；默认只取已启用规则。"""
        rows = store.rows(self.MODULE)
        if rule_id is not None and str(rule_id).strip() != "":
            for row in rows:
                if str(row.get("id")) == str(rule_id):
                    return row
        if rule_no:
            for row in rows:
                if str(row.get("规则编号")) == str(rule_no):
                    return row
        candidates = [row for row in rows if self._rule_matches_protocol(row, protocol_type)]
        if version:
            versioned = [
                row for row in candidates
                if str(row.get("规则版本") or row.get("配置版本") or row.get("版本") or "") == str(version)
            ]
            if versioned:
                candidates = versioned
        enabled = [row for row in candidates if row.get("status") == "已启用"]
        if enabled:
            return enabled[0]
        if not enabled_only and candidates:
            return candidates[0]
        return None

    # ---------- 在线解析 ----------
    def parse_message(
        self,
        raw_hex: str,
        protocol_type: str | None = None,
        *,
        rule_no: str | None = None,
        rule_id: int | str | None = None,
        version: str | None = None,
        enabled_only: bool = True,
        **_extra: Any,
    ) -> dict[str, Any]:
        """解析原始报文：根据协议类型查找已启用解码规则并解析hex报文。"""
        rule = self.select_rule(
            protocol_type,
            rule_no=rule_no,
            rule_id=rule_id,
            version=version,
            enabled_only=enabled_only,
        )
        if rule is None:
            return {
                "ok": False,
                "message": f"未找到协议 {protocol_type} 的已启用解码规则",
                "raw_hex": raw_hex,
                "protocol": protocol_type,
            }

        result = decode_with_rule(raw_hex, rule)
        if result.get("ok"):
            result["message"] = "报文解析完成"
        return result

    # 语义别名：部分调用方使用 decode/parse 命名。
    parse = parse_message
    decode = parse_message

    def parse_with_rule_snapshot(self, raw_hex: str, rule_snapshot: dict[str, Any]) -> dict[str, Any]:
        """用冻结的规则快照重演历史解析，绝不访问现行规则。"""
        return decode_with_rule(raw_hex, rule_snapshot or {})

    # ---------- 事故复核档案：委托到档案服务（延迟导入避免循环依赖） ----------
    def _archive_service(self):
        from app.services.review_archive import archive_service

        return archive_service

    def seal_review_archive(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._archive_service().seal(*args, **kwargs)

    create_review_archive = seal_review_archive
    seal_archive = seal_review_archive
    create_archive = seal_review_archive

    def replay_archive(self, ident: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._archive_service().replay(ident, *args, **kwargs)

    def current_interpretation(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._archive_service().current(*args, **kwargs)

    def confirm_archive(self, ident: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._archive_service().confirm(ident, *args, **kwargs)

    def detect_protocol(self, raw_hex: str) -> dict[str, Any]:
        """自动检测报文协议类型：尝试所有已启用的解码规则。

        返回匹配结果和建议协议类型。
        """
        rows = store.rows(self.MODULE)
        enabled = [row for row in rows if row.get("status") == "已启用"]

        results = []
        raw_bytes = normalize_hex(raw_hex)
        if len(raw_bytes) % 2 != 0:
            return {"ok": False, "message": "报文hex长度必须为偶数"}

        binary_data = bytes.fromhex(raw_bytes)

        for rule in enabled:
            identifier = rule.get("报文标识", "")
            if identifier:
                ident_bytes = str(identifier).encode()
                match = ident_bytes in binary_data
            else:
                match = True  # 无标识的规则默认匹配

            results.append({
                "规则编号": rule.get("规则编号"),
                "协议类型": rule.get("协议类型"),
                "报文标识": identifier,
                "匹配": match,
            })

        matched = [r for r in results if r["匹配"]]
        return {
            "ok": True,
            "total_rules_checked": len(results),
            "matched_count": len(matched),
            "suggested_protocol": matched[0]["协议类型"] if matched else "未知",
            "details": results,
        }
