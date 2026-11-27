# IoT设备数据接入与协议适配平台

面向IoT设备注册、多协议适配、消息路由与时序数据归集的设备数据接入平台。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 设备注册 | `device_registry` | 设备档案 | 设备编号、设备类型、协议类型 |
| 协议配置 | `protocol_cfg` | 协议配置 | 配置编号、协议名称、传输方式 |
| 报文解码 | `msg_decode` | 解码规则 | 规则编号、协议类型、报文标识 |
| 消息路由 | `msg_router` | 路由规则 | 规则编号、匹配Topic、目标Topic |
| 时序测点 | `ts_point` | 测点定义 | 测点编号、设备编号、测点名称 |
| 时序存储 | `ts_store` | 存储策略 | 策略编号、测点编号、存储引擎 |
| 降采样 | `downsample` | 降采样任务 | 任务编号、源测点、目标粒度 |
| 告警触发 | `alarm_trigger` | 告警规则 | 规则编号、关联测点、告警条件 |
| 固件升级 | `firmware_ota` | 升级任务 | 任务编号、目标设备、固件版本 |
| 网关管理 | `gateway_mgmt` | 网关节点 | 网关编号、网关地址、挂载设备数 |
| 设备影子 | `shadow_dev` | 影子记录 | 记录编号、设备编号、期望状态 |
| 数据断点 | `data_gap` | 断点记录 | 记录编号、设备编号、测点编号 |
| 批量导出 | `batch_export` | 导出任务 | 任务编号、设备范围、测点列表 |
| 规则引擎 | `rule_engine` | 联动规则 | 规则编号、触发条件、执行动作 |
| 边缘缓存 | `edge_cache` | 缓存配置 | 配置编号、网关编号、缓存大小 |
| 标签绑定 | `tag_binding` | 标签关系 | 关系编号、设备编号、标签键 |
| 数据流管道 | `data_stream` | 流管道 | 管道编号、输入源、处理算子链 |
| 聚合分发 | `aggregate_sink` | 分发任务 | 任务编号、数据窗口、聚合函数 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`；纯前端保留
  `frontend/src/domain/<模块>.ts`，用于承载真实业务差异并维持36题位容量。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

领域：数据工程
子方向：数据采集、爬虫与RPA

## 事故复核档案（报文解析依据封存与重演）

协议规则停用、归档或改版偏移后，历史报文无法再按当时的规则解释。报文解码页
（`/msg_decode`）顶部的「事故复核档案 · 解析依据封存与重演」工作台用于把
**同一次成功解析**的原帧、字段值与规则版本整体冻结：

- **封存依据自洽**：档案保存 `parse_snapshot.rule_snapshot`（偏移/长度/类型/版本），
  历史重演只用该快照重新解码，绝不回查现行生效规则，因此版本 A（偏移 2 → 温度 12）
  封存后，即便版本 B 改偏移得到 28，档案重演仍是 12，而「当前解释」给出 28。
- **两阶段办理**：`留证中` 草稿可在「未完成留证」里继续办理；`已封存` 档案承诺可重演。
  协议配置 `归档` 与在办留证相遇时，归档接口可返回 `409 evidence_in_progress`，
  页面仍可凭冻结快照完成该草稿。
- **断网重试不重复**：前端为每一帧生成并在 localStorage 持久化稳定的
  `Idempotency-Key`，工作台草稿也会本地留存；半回复断开后点「重试」携带同一令牌，
  后端返回同一档案号。服务端同时按请求幂等键与「同帧已有封存档案」做去重。

温度对照示例（工作台「载入温度对照示例」按钮，或
`POST /api/review-archives/demo/version {"version":"A"|"B"}`）：

- 原帧 HEX：`A55A0C1C`
- 版本 A：`字段偏移=2, uint8` → `0x0C = 12`
- 版本 B：`字段偏移=3, uint8` → `0x1C = 28`

主要 HTTP 接口（同时注册了 `review_archive(s)`、`accident_review(s)`、
`accident_archive(s)`、`incident_*`、`decode_archive(s)`、`evidence_archive(s)`、
`archives` 等多种命名，下划线/连字符/camelCase 均可）：

| 方法与路径 | 说明 |
| --- | --- |
| `POST /api/msg_decode/parse` | 按现行已启用规则解析（body/query 参数，兼容 `raw_hex`/`raw_message`） |
| `POST /api/review-archives/drafts` | 创建「留证中」草稿（支持 `Idempotency-Key`） |
| `POST /api/review-archives/seal` | 一步封存为「已封存」档案（幂等） |
| `GET  /api/review-archives/drafts` | 未完成留证列表（续办入口） |
| `GET  /api/review-archives/{编号}` | 档案详情（记录在 `archive`/`entry` 字段内） |
| `POST /api/review-archives/{编号}/confirm` | 确认完成；版本/锁冲突返回 409，`use_snapshot=true` 按冻结依据完成 |
| `GET/POST /api/review-archives/{编号}/replay` | 历史重演（冻结依据 → 12） |
| `GET/POST /api/review-archives/{编号}/current` | 当前解释（现行规则 → 28） |
| `GET  /api/review-archives/{编号}/compare` | 一次返回历史值与当前值对照 |
| `POST /api/protocol_cfg/archive-version` | 协议配置归档；有在办留证时默认 409，`force=true` 可强制 |

领域实现：`backend/app/services/review_archive.py`（含多命名别名服务），
HTTP 适配：`backend/app/routers/review_archive.py`，
前端工作台：`frontend/src/components/ReviewArchivePanel.vue`。

