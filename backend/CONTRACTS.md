# 预测登记版本化契约（v1 → v2）

预测登记原先只有通用自由字典入口 `POST /api/prediction`（报文 `{"values": {...}}`，
字段任意）。本次迁移把**新归因端**的登记改为基于 Pydantic **2.14.3** 的版本化
模型结果契约，同时**完整保留旧接口、旧字段与旧查询响应**：仍在用旧格式（字符串
分数）的归因端无需改造，可继续按原接口追查真实存量。

## 契约版本

| 版本 | 标识 | 分数形态 | 登记方式 |
| --- | --- | --- | --- |
| v1 旧契约 | `prediction.contract/v1` | `置信度` 为**字符串**，如 `"0.87"`、`"87%"`，逐字落库 | `POST /api/prediction` 的 `{values:{...}}` |
| v2 新契约 | `prediction.contract/v2` | `score` 为数值（ratio `[0,1]` 或 percent `[0,100]`） | `POST /api/prediction/v2`，信封含 `result` + `credential` |

字段映射版本：`prediction-field-mapping/1.0`（`app/contracts/versions.py`）。

## 新归因端登记报文

```json
{
  "result": {
    "contract": "prediction.contract/v2",
    "prediction_id": "PRED-RUN-20261203-001",
    "case_ref": "CASE-S11-001",
    "category": "账单逾期归属咨询",
    "score": 0.87,
    "score_scale": "ratio",
    "model": { "model_id": "attribution-text-cls", "model_version": "2.4.1" },
    "source": "source-b-structured-model",
    "request_id": "NEW-REQ-001"
  },
  "credential": {
    "credential_id": "CRED-20261203-001",
    "prediction_id": "PRED-RUN-20261203-001",
    "case_ref": "CASE-S11-001",
    "legacy": {
      "case_ref": "CASE-S11-001",
      "category": "账单逾期归属咨询",
      "score_raw": "0.87",
      "model_version": "legacy-string-scorer/1.0.0",
      "source": "source-a-legacy-attribution"
    },
    "structured": {
      "prediction_id": "PRED-RUN-20261203-001",
      "case_ref": "CASE-S11-001",
      "category": "账单逾期归属咨询",
      "score": 0.87,
      "score_scale": "ratio",
      "model_id": "attribution-text-cls",
      "model_version": "2.4.1"
    },
    "issuer": "contract-migration-gateway",
    "claimed_verdict": "compatible"
  }
}
```

- `result` 是可校验的模型输出（Pydantic 模型 `StructuredPredictionResult`）；
- `credential` 是**新旧预测契约对照凭据**（`ContractComparisonCredential`），把 v1
  字符串分数与 v2 结构化结果逐字段对照；
- 服务端**独立重算**对照结论，不采信凭据的 `claimed_verdict`。

## 采纳核验（模型身份、分数、类别属于同一预测）

`app/contracts/verify.py::verify_registration` 逐项核验，任一失败即拒签并生成
可核对回执：

| 原因码 | 含义 | 待补材料 |
| --- | --- | --- |
| `PREDICTION_IDENTITY_LINK` | `result` / 凭据顶层 / `credential.structured` 的 `prediction_id` 不一致 | 同一预测关联凭据 |
| `MODEL_IDENTITY_MISMATCH` | 模型输出与凭据记录的 `model_id@model_version` 不一致 | 模型身份一致性材料 |
| `MODEL_NOT_REGISTERED` | 模型身份不在模型目录（`app/contracts/catalog.py`，并同步到 `model` 模块） | 模型身份注册证明 |
| `SCORE_MISMATCH` / `LEGACY_SCORE_UNPARSEABLE` | 三方分数归一化后不一致 / 旧字符串无法解析 | 分数溯源材料 / 旧分数格式 |
| `CATEGORY_MISMATCH` | 类别在输出与对照两侧不一致 | 类别一致性材料 |
| `CASE_REF_MISMATCH` | 案例编号不一致 | 案例编号核对材料 |

核验通过后：按对照凭据把真实模型结果**回写旧列**（`案例编号/预测类别/置信度`
沿用凭据中的字符串分数、`模型版本` 写 `model_id@model_version`），因此原有
列表、详情、CSV 导出与前端表格继续可读；记录同时携带 `contract_version=
prediction.contract/v2`、`prediction_id`、`credential_id`、核验明细与签收编号。

核验失败后：返回 **HTTP 409** 的 `IncompatibilityReceipt`（含 `receipt_id`、
原因码、期望值/实际值、`pending_materials`），并在 `prediction` 模块落一条
`status="挂起待补"` 的单据，持久化回执；可用回执接口与待补材料接口复查。

## 接口清单

| 方法与路径 | 作用 |
| --- | --- |
| `POST /api/prediction` | 原登记接口；`{values}` 旧自由字典走 v1 幂等签收；顶层或 `values` 内带 `result`+`credential` 时自动分派 v2 契约 |
| `GET /api/prediction` / `GET /api/prediction/{id}` | 原列表/详情，旧字段与新增契约元数据同时返回 |
| `GET /api/prediction/{id}/contract` | 单笔单据的契约版本、幂等键、签收台账（原始请求 + 原回包）或拒签回执 |
| `POST /api/prediction/v2`（别名 `/api/prediction/structured`、`POST /api/contract/predictions`） | 新归因端版本化登记 |
| `GET /api/contract/info` | 契约版本、字段映射、模型目录、端点说明 |
| `GET/POST /api/contract/compatibility` | 版本兼容校验报告（构建脚本同源） |
| `GET /api/contract/phase` | 当前阶段（`legacy` / `versioned`）与流转历史 |
| `POST /api/contract/switch` | 切到 versioned；**先跑兼容闸门，失败则中止** |
| `POST /api/contract/rollback` | 回退到 legacy 阶段；签收台账与回执保留 |
| `POST /api/contract/restore` | 回退后恢复 versioned（同样过闸门） |
| `GET /api/contract/receipts` / `GET /api/contract/receipts/{id}` | 不相容回执列表/详情 |
| `GET /api/contract/pending-materials?case_ref=` | 被拒单的待补材料 |
| `GET /api/contract/cases/{case_ref}/trace` | 同一案例跨来源的案例本体、各单来源与实际状态、签收/回执摘要 |
| `GET /api/contract/reconcile?phase=&contract_version=&case_ref=` | 新旧依赖阶段对账：按契约版本分组对出已签收原请求/原回包 |

## 幂等与重投

- v1：优先用 `请求编号/request_id/幂等键`；缺省时按
  `案例编号|预测类别|字符串置信度|模型版本|来源` 的规范化哈希生成键。同一旧单
  重投返回原记录与 `idempotent_replay=true`，不重复落库。
- v2：优先用 `result.request_id` / 信封 `delivery_id`，否则用 `prediction_id`。
  已签收重投对出原签收回包；已拒单重投对出原不相容回执。

## 持久化与回滚

所有数据在同一个 SQLite 库（默认 `backend/runtime/workbench.sqlite3`，可用
`WORKBENCH_DB` 覆盖）：

- `modules`：原有 20 个业务模块的 JSON 记录（旧入口登记字段原样保存在这里）；
- `contract_signoffs`：签收台账（契约版本、阶段、entry_id、来源、幂等键、
  原始请求、原始回包）；
- `contract_receipts`：不相容回执；
- `contract_state`：契约阶段与流转历史。

回滚契约阶段或回退代码后，上述表与 `modules` 中的签收仍然可访问；
`/api/contract/reconcile` 可按 v1/v2 分别对出已受理的原结果。

## 构建与上线闸门

```bash
make check-contracts     # 8 项 Pydantic 契约兼容校验（退出码非 0 即失败）
make test-contracts      # 12 个标准库 unittest
make verify-scenario     # 端到端场景验收（自动拉起 uvicorn 并跑任务书全流程）
make check               # 兼容校验 + 单元测试
```

同一闸门已接入：

- `backend/run.sh`：启动 uvicorn 前执行 `scripts/check_contract_compat.py`；
- `backend/Dockerfile`：镜像 `COPY` 后执行同一校验；
- `.github/workflows/contract-compat.yml`：CI 跑校验、单测与可选场景验收。

兼容校验脚本：`backend/scripts/check_contract_compat.py`；
端到端验收：`backend/scripts/verify_scenario.py`
（也可对已运行服务执行 `python scripts/verify_scenario.py --base-url http://127.0.0.1:8000`）。
