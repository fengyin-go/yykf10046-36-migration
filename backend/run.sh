#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt

# 上线闸门：启动前执行版本兼容校验（与 Makefile / Docker 构建 / CI 同一脚本）。
# 校验失败则中止启动，避免不兼容契约进入线上。
.venv/bin/python scripts/check_contract_compat.py

exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
