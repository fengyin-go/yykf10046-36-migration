"""案例归因台 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.contracts.intake import sync_catalog_models
from app.routers import ROUTERS
from app.store import store

app = FastAPI(title="案例归因台", version="1.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 契约模型目录幂等同步到 model 业务模块（失败不阻断启动，契约核验仍以目录为准）。
try:
    sync_catalog_models()
except Exception:  # pragma: no cover - 启动期健壮性
    pass


@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪、契约版本可查。"""
    from app.contracts.versions import CURRENT_CONTRACT, SUPPORTED_CONTRACTS

    return {
        "ok": True,
        "app": settings.app_name,
        "modules": len(store.module_names()),
        "contracts": list(SUPPORTED_CONTRACTS),
        "current_contract": CURRENT_CONTRACT,
    }


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


# 资源路由含 /api/{module}，必须放在 health / overview 之后注册，
# 否则固定路径会被动态路径抢先匹配。
for module in ROUTERS:
    app.include_router(module.router)
