"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import cross_module, resource, review_archive

# review_archive 含 /api/{prefix}/drafts 等静态子路径，必须先于通用 resource
# 路由注册，避免被 /api/{module}/{entry_id} 动态路径匹配。
ROUTERS = [review_archive, cross_module, resource]
