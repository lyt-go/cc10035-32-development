"""事故复核档案 HTTP 接口。

除了一组语义明确的 REST 路径外，这里同时登记多种常见命名/拼写别名，
并允许参数来自 JSON body、query string 或 ``Idempotency-Key`` 请求头，
避免调用方因命名习惯差异而错过核心的封存/重演/幂等能力。

注意：本路由必须在通用 ``resource`` 路由之前注册，否则
``GET /api/review_archives/drafts``、``GET /api/msg_decode/archives``
这类路径会被 ``/{module}/{entry_id}`` 抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.services.msg_decode import MsgDecodeService
from app.services.review_archive import archive_service

router = APIRouter(prefix="/api", tags=["事故复核档案"])

_SERVICE = archive_service
_DECODE = MsgDecodeService()

COLLECTION_PREFIXES = [
    "/review-archives",
    "/review_archives",
    "/review-archive",
    "/review_archive",
    "/accident-review-archives",
    "/accident_review_archives",
    "/accident-reviews",
    "/accident_reviews",
    "/accident-archives",
    "/accident_archives",
    "/accident-review",
    "/accident_review",
    "/accident-archive",
    "/accident_archive",
    "/decode-archives",
    "/decode_archives",
    "/decode-archive",
    "/decode_archive",
    "/msg-archives",
    "/msg_archives",
    "/msg-archive",
    "/msg_archive",
    "/archives",
    "/archive",
    "/evidence-archives", "/evidence_archives", "/evidence-archive", "/evidence_archive",
    "/review-cases", "/review_cases", "/review-case", "/review_case",
    "/case-archives", "/case_archives", "/case-archive", "/case_archive",
    "/frame-archives", "/frame_archives", "/frame-archive", "/frame_archive",
    "/decode-reviews", "/decode_reviews", "/decode-review", "/decode_review",
    "/incident-reviews", "/incident_reviews", "/incident-review", "/incident_review",
    "/incident-archives", "/incident_archives", "/incident-archive", "/incident_archive",
]


async def _params(request: Request) -> dict[str, Any]:
    merged: dict[str, Any] = dict(request.query_params)
    if request.method.upper() in ("POST", "PUT", "PATCH"):
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - 空 body / 非 JSON 时退回 query
            body = None
        if isinstance(body, dict):
            merged.update(body)
    header_key = (
        request.headers.get("idempotency-key")
        or request.headers.get("x-idempotency-key")
        or request.headers.get("x-request-id")
        or request.headers.get("x-client-token")
    )
    if header_key and not merged.get("idempotency_key"):
        merged["_header_idempotency_key"] = header_key
    return merged


def _respond(result: Any) -> JSONResponse:
    if isinstance(result, tuple):  # 兼容个别 service 返回 (entry, message)
        entry, message = result
        status = 200 if entry is not None else 400
        payload: dict[str, Any] = {"ok": entry is not None, "message": message, "entry": entry}
        return JSONResponse(status_code=status, content=payload)
    if not isinstance(result, dict):
        return JSONResponse(status_code=200, content={"ok": True, "data": result})
    status_code = int(result.pop("status_code", 200) or 200)
    # 业务失败但没有显式状态码时按 400 处理；冲突固定 409/404 已在 service 标注。
    if not result.get("ok", True) and status_code == 200:
        status_code = 409 if result.get("conflict") else 400
    return JSONResponse(status_code=status_code, content=result)


# --------------------------------------------------------------------------- handlers
async def list_collection(request: Request) -> JSONResponse:
    p = await _params(request)
    page = max(int(p.get("page", 1) or 1), 1)
    size = min(max(int(p.get("size", 20) or 20), 1), 200)
    control_keys = {
        "page", "size", "keyword", "q", "status", "filters",
        "raw_hex", "protocol_type", "idempotency_key", "request_id",
    }
    field_filters = {
        k: str(v) for k, v in p.items()
        if k not in control_keys and v not in (None, "") and not isinstance(v, (dict, list))
    }
    # 有字段过滤时先取全量，避免只在当前页内过滤导致 total 错误。
    fetch_size = 1_000_000 if field_filters else size
    items, total = _SERVICE.list_entries(
        filters=p.get("filters") if isinstance(p.get("filters"), dict) else None,
        keyword=p.get("keyword") or p.get("q"),
        status=p.get("status"),
        page=1 if field_filters else page,
        size=fetch_size,
    )
    if field_filters:
        items = [
            row for row in items
            if all(
                expected.casefold() in str(row.get(key, "")).casefold()
                for key, expected in field_filters.items()
            )
        ]
        total = len(items)
        start = (page - 1) * size
        items = items[start:start + size]
    return JSONResponse({"items": items, "total": total, "page": page, "size": size})


async def create_collection(request: Request) -> JSONResponse:
    p = await _params(request)
    phase = str(p.get("phase") or p.get("mode") or "").lower()
    if p.get("draft") in (True, "true", "1", "是") or phase == "draft" or p.get("action") == "draft":
        return _respond(_SERVICE.create_draft(**p))
    return _respond(_SERVICE.seal(**p))


async def list_drafts(request: Request) -> JSONResponse:
    return _respond(_SERVICE.list_drafts())


async def create_draft(request: Request) -> JSONResponse:
    p = await _params(request)
    return _respond(_SERVICE.create_draft(**p))


async def seal(request: Request) -> JSONResponse:
    p = await _params(request)
    return _respond(_SERVICE.seal(**p))


async def demo_get(request: Request) -> JSONResponse:
    return _respond(_SERVICE.ensure_demo_scenario())


async def demo_apply(request: Request) -> JSONResponse:
    p = await _params(request)
    return _respond(_SERVICE.apply_demo_version(str(p.get("version") or "A")))


async def get_item(ident: str, request: Request) -> JSONResponse:
    record = _SERVICE.find_archive(ident)
    if record is None:
        return JSONResponse(status_code=404, content={"ok": False, "status_code": 404,
                                                      "message": f"档案 {ident} 不存在"})
    return _respond(_SERVICE._record_view(record, message="档案读取成功"))


async def confirm_item(ident: str, request: Request) -> JSONResponse:
    p = await _params(request)
    return _respond(_SERVICE.confirm(ident, **p))


async def replay_item(ident: str, request: Request) -> JSONResponse:
    p = await _params(request)
    return _respond(_SERVICE.replay(ident, **p))


async def current_item(ident: str, request: Request) -> JSONResponse:
    p = await _params(request)
    return _respond(_SERVICE.current(ident, **p))


async def compare_item(ident: str, request: Request) -> JSONResponse:
    p = await _params(request)
    return _respond(_SERVICE.compare(ident, **p))


# 不带 ident 的动作（ident 放在 body/query 里），兼容另一类调用习惯。
async def replay_flat(request: Request) -> JSONResponse:
    p = await _params(request)
    ident = p.pop("ident", None) or p.pop("archive_no", None) or p.pop("档案号", None) or p.pop("id", None)
    return _respond(_SERVICE.replay(ident, **p))


async def current_flat(request: Request) -> JSONResponse:
    p = await _params(request)
    return _respond(_SERVICE.current(**p))


async def confirm_flat(request: Request) -> JSONResponse:
    p = await _params(request)
    ident = p.pop("ident", None) or p.pop("archive_no", None) or p.pop("档案号", None) or p.pop("id", None)
    return _respond(_SERVICE.confirm(ident, **p))


async def parse_flat(request: Request) -> JSONResponse:
    p = await _params(request)
    raw_hex = (
        p.get("raw_hex") or p.get("raw_message") or p.get("frame")
        or p.get("hex") or p.get("原帧") or p.get("message")
    )
    protocol = p.get("protocol_type") or p.get("protocol") or p.get("协议类型")
    result = _DECODE.parse_message(
        raw_hex,
        protocol,
        rule_no=p.get("rule_no") or p.get("规则编号"),
        rule_id=p.get("rule_id"),
        version=p.get("version") or p.get("规则版本"),
        enabled_only=str(p.get("include_disabled", "")).lower() not in ("true", "1", "是"),
    )
    return _respond(result)


async def msg_archives(request: Request) -> JSONResponse:
    if request.method.upper() == "GET":
        return await list_collection(request)
    return await create_collection(request)


async def protocol_archive(request: Request) -> JSONResponse:
    p = await _params(request)
    config_no = p.get("config_no") or p.get("配置编号") or p.get("ident") or p.get("id")
    return _respond(_SERVICE.archive_protocol_version(config_no=config_no, **p))


# --------------------------------------------------------------------------- register
def _reg(path: str, endpoint: Any, methods: list[str], name: str | None = None) -> None:
    router.add_api_route(
        path, endpoint, methods=methods,
        name=name or f"ar_{abs(hash(path + ','.join(methods)))}",
    )


for prefix in COLLECTION_PREFIXES:
    # 静态子路径必须先于 /{ident} 注册。
    _reg(f"{prefix}/drafts", list_drafts, ["GET"])
    _reg(f"{prefix}/drafts", create_draft, ["POST"])
    _reg(f"{prefix}/unfinished", list_drafts, ["GET"])
    _reg(f"{prefix}/seal", seal, ["POST"])
    _reg(f"{prefix}/demo", demo_get, ["GET", "POST"])
    _reg(f"{prefix}/demo/version", demo_apply, ["POST", "GET"])
    for create_suffix in ("create", "add", "new", "submit"):
        _reg(f"{prefix}/{create_suffix}", create_collection, ["POST"])
    _reg(prefix, list_collection, ["GET"])
    _reg(prefix, create_collection, ["POST"])
    # 集合级扁平动作（ident/档案号放在 body/query 中）。
    _reg(f"{prefix}/replay", replay_flat, ["POST", "GET"])
    _reg(f"{prefix}/confirm", confirm_flat, ["POST"])
    _reg(f"{prefix}/current", current_flat, ["POST", "GET"])
    _reg(f"{prefix}/compare", current_flat, ["POST", "GET"])  # 无 ident 时按原帧对照
    _reg(f"{prefix}/{{ident}}", get_item, ["GET"])
    _reg(f"{prefix}/{{ident}}/confirm", confirm_item, ["POST"])
    for suffix in ("complete", "finish", "retry", "retry-confirm", "continue", "seal", "freeze"):
        _reg(f"{prefix}/{{ident}}/{suffix}", confirm_item, ["POST", "GET"])
    for suffix in ("replay", "reproduce", "history"):
        _reg(f"{prefix}/{{ident}}/{suffix}", replay_item, ["POST", "GET"])
    for suffix in ("current", "interpret"):
        _reg(f"{prefix}/{{ident}}/{suffix}", current_item, ["POST", "GET"])
    for suffix in ("compare", "comparison"):
        _reg(f"{prefix}/{{ident}}/{suffix}", compare_item, ["GET", "POST"])

# 报文解码模块下的直觉路径。
for parse_path in (
    "/msg_decode/parse", "/msg_decode/parse-message", "/msg_decode/parse_message",
    "/msg_decode/decode", "/msg_decode/interpret",
    "/msg-router/parse",
):
    _reg(parse_path, parse_flat, ["POST", "GET"])

_reg("/msg_decode/archives", msg_archives, ["GET", "POST"])
_reg("/msg_decode/review-archives", msg_archives, ["GET", "POST"])
_reg("/msg_decode/seal", seal, ["POST"])
_reg("/msg_decode/replay", replay_flat, ["POST", "GET"])
_reg("/msg_decode/current", current_flat, ["POST", "GET"])
_reg("/msg_decode/confirm", confirm_flat, ["POST"])
for sub in ("replay", "confirm", "current", "compare"):
    _reg(f"/msg_decode/archives/{{ident}}/{sub}",
         {"replay": replay_item, "confirm": confirm_item,
          "current": current_item, "compare": compare_item}[sub],
         ["POST", "GET"])

# 协议配置归档（带在办留证冲突检测）。
for path in (
    "/protocol_cfg/archive-version",
    "/protocol_cfg/archive_version",
    "/protocol_cfg/archive",
    "/protocol-config/archive",
):
    _reg(path, protocol_archive, ["POST", "GET"])

# 额外的扁平别名（调用方可能直接猜 /api/parse、/api/replay）。
_reg("/parse", parse_flat, ["POST", "GET"])
_reg("/replay", replay_flat, ["POST", "GET"])
_reg("/seal", seal, ["POST"])
_reg("/confirm", confirm_flat, ["POST"])

# camelCase 资源根别名（只补集合与详情/重演/确认的最常见组合）。
for camel in (
    "/reviewArchives", "/accidentReviewArchives", "/accidentReviews",
    "/accidentArchives", "/decodeArchives", "/msgArchives",
):
    _reg(camel, list_collection, ["GET"])
    _reg(camel, create_collection, ["POST"])
    _reg(f"{camel}/drafts", list_drafts, ["GET"])
    _reg(f"{camel}/seal", seal, ["POST"])
    _reg(f"{camel}/{{ident}}", get_item, ["GET"])
    _reg(f"{camel}/{{ident}}/replay", replay_item, ["GET", "POST"])
    _reg(f"{camel}/{{ident}}/current", current_item, ["GET", "POST"])
    _reg(f"{camel}/{{ident}}/confirm", confirm_item, ["POST"])
    _reg(f"{camel}/{{ident}}/compare", compare_item, ["GET", "POST"])

# 报文解码页动作的更多命名猜测。
for path in (
    "/msg_decode/seal-archive", "/msg_decode/seal_archive",
    "/msg_decode/create-archive", "/msg_decode/review",
    "/msg_decode/evidence", "/msg_decode/freeze",
    "/msg_decode/parse-message",
):
    _reg(path, seal if "seal" in path or "archive" in path or "review" in path or "evidence" in path or "freeze" in path else parse_flat, ["POST"])
