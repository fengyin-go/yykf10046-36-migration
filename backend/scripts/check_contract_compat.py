#!/usr/bin/env python3
"""版本兼容校验闸门：纳入 Makefile / Docker 构建 / 上线启动流程。

用法（在 backend/ 目录下）：

    .venv/bin/python scripts/check_contract_compat.py

退出码 0 表示 v1/v2 契约、Pydantic 版本、字段映射、正向采纳与反向拒签
全部通过；任一失败退出码 1，构建或上线流程应据此中止。

该脚本只依赖仓库内的 app 契约模型与 pydantic，不启动服务、不读写业务库。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.contracts.compat import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
