# 案例归因台

本地文本分类模型根据标注案例判断问题归属类别，展示判断依据，并将低置信度预测交给人工复核。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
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
│   ├── app/routers/contract.py  版本化预测契约/回执/阶段/对账接口
│   ├── app/contracts/           Pydantic v1/v2 契约、对照核验、入库编排、兼容校验
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   ├── scripts/                契约兼容闸门与 S11 端到端验收脚本
│   ├── tests/                  契约层单元测试
│   ├── CONTRACTS.md            预测契约迁移说明
│   └── app/store.py          内存数据仓库与示例数据（SQLite 持久化）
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
| 案例登记 | `case` | 案例 | 案例描述、收集渠道、收件日期 |
| 分类树 | `category` | 类别 | 类别名称、父级类别、判定说明 |
| 标注样本 | `annotation` | 标注样本 | 案例编号、标注类别、标注人员 |
| 模型版本 | `model` | 模型版本 | 版本号、训练日期、训练样本数 |
| 预测结果 | `prediction` | 预测结果 | 案例编号、预测类别、置信度 |
| 置信度规则 | `confidence` | 置信度规则 | 规则名称、最低阈值、适用类别 |
| 人工复核 | `review` | 人工复核 | 预测编号、复核人员、复核意见 |
| 纠错反馈 | `feedback` | 纠错反馈 | 预测编号、错误说明、正确类别 |
| 性能指标 | `metric` | 性能指标 | 指标名称、当前值、基线值 |
| 实体提取 | `entity` | 实体提取 | 案例编号、实体名称、实体类型 |
| 关键词映射 | `keyword` | 关键词映射 | 关键词、映射类别、权重系数 |
| 批量处理 | `batch` | 批量处理 | 任务名称、案例数量、开始时间 |
| 数据来源 | `source` | 数据来源 | 来源名称、来源类型、接入方式 |
| 导出报告 | `export` | 导出报告 | 报告名称、时间范围、包含类别 |
| 审计追踪 | `audit` | 审计追踪 | 操作时间、操作类型、操作人员 |
| 阈值配置 | `threshold` | 阈值配置 | 配置名称、阈值参数、生效范围 |
| 重训触发 | `retrain` | 重训触发 | 触发原因、触发时间、新增样本数 |
| 对比视图 | `comparison` | 对比视图 | 对比名称、版本A、版本B |
| 标签建议 | `tag` | 标签建议 | 案例编号、建议标签、关联案例 |
| 超时提醒 | `overdue` | 超时提醒 | 案例编号、超时时长、提醒次数 |

## 预测契约迁移（v1 字符串分数 → v2 版本化结构化结果）

预测登记已从自由字典请求迁移到基于 **Pydantic 2.14.3** 的版本化模型结果契约
（详见 [`backend/CONTRACTS.md`](backend/CONTRACTS.md)）：

- **旧归因端不变**：`POST /api/prediction` 仍收 `{values:{...,"置信度":"0.87"}}`
  字符串分数，`GET /api/prediction/{id}` 原查询响应与旧字段完整可读；重投按
  请求编号/内容哈希幂等，不产生重复单。
- **新归因端**：`POST /api/prediction/v2` 提交 `{result: 结构化模型输出,
  credential: 新旧预测契约对照凭据}`；服务端核验模型身份、分数、类别属于同一
  `prediction_id` 且模型身份已登记。通过则采纳真实结果并回写旧列签收；
  身份不相容返回可按 `receipt_id` 核对的 409 回执，单据挂起为“挂起待补”。
- **切换/回滚/对账**：`/api/contract/switch|rollback|restore` 管理契约阶段
  （切换与恢复前先跑兼容闸门）；`/api/contract/reconcile` 按 v1/v2 对出已签收
  原结果与原回包；`/api/contract/pending-materials` 查看待补材料；
  `/api/contract/cases/{case_ref}/trace` 保留同一案例两个来源各自的来源与状态。
- **构建/上线闸门**：`make check-contracts`（8 项兼容校验）、
  `make test-contracts`（12 项单测）、`make verify-scenario`（任务书全流程
  端到端验收）；同一校验已接入 `backend/run.sh` 启动前、`backend/Dockerfile`
  构建期与 `.github/workflows/contract-compat.yml`。

```bash
make check            # 契约兼容校验 + 单元测试
make verify-scenario  # 端到端演练：旧字符串单/重投/新契约/错模型回执/回滚恢复
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
