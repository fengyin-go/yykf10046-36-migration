"""业务路由汇总：契约迁移路由先注册，通用资源路由兜底。

契约路由里有 ``/api/prediction/v2`` 这类两段式静态路径，必须先于
``resource`` 的 ``/api/{module}/{entry_id}``（entry_id 为 int）注册，
否则非数字段会先触发路径参数校验 422。
"""
from __future__ import annotations

from app.routers import contract, resource

ROUTERS = [contract, resource]
