.PHONY: install backend frontend check check-contracts test-contracts verify-scenario check-frontend ci

PYTHON ?= python3
BACKEND_DIR := $(CURDIR)/backend

# 优先使用后端虚拟环境里的解释器（依赖已按 requirements 锁定），
# 没有虚拟环境时回退到系统 python3（需自行安装依赖）。
# 用绝对路径，因为各配方会先 cd backend。
PY := $(shell if [ -x "$(BACKEND_DIR)/.venv/bin/python" ]; then echo "$(BACKEND_DIR)/.venv/bin/python"; else echo "$(PYTHON)"; fi)

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

# 版本兼容校验：v1 字符串契约 / v2 Pydantic 结构化契约 / 字段映射 / 正反例核验。
# 纳入构建与上线流程：run.sh 启动前、Docker 镜像构建中、CI 中都会执行同一脚本。
check-contracts:
	cd backend && $(PY) scripts/check_contract_compat.py

# 契约层单元测试（标准库 unittest，无需额外依赖）。
test-contracts:
	cd backend && $(PY) tests/test_contracts.py

# 端到端验收：自动拉起 uvicorn 并按任务书场景演练旧单/重投/新契约/错模型回执/回滚恢复。
verify-scenario:
	cd backend && $(PY) scripts/verify_scenario.py

# 前端类型检查与构建（确认共享工作台在后端契约扩展后仍可构建）。
check-frontend:
	cd frontend && npm run typecheck && npm run build

# 构建/上线前的完整闸门：契约兼容 + 单元测试。
check: check-contracts test-contracts

# CI 入口。
ci: check
