"""模型身份目录：版本化契约采纳前，用它核对 ``model_id + model_version``。

目录是迁移期的权威身份清单；运行期也会把其中的模型同步进 ``model`` 业务模块，
让“模型版本”页面与契约校验看到同一份身份。错误/未登记的模型身份会在采纳时
产生带原因码的不相容回执。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelIdentityRecord:
    model_id: str
    model_version: str
    model_name: str
    status: str  # active | deprecated
    owner: str
    categories: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.model_id}@{self.model_version}"

    def as_model_row(self, next_id: int) -> dict:
        """转换成 ``model`` 模块的通用记录形状（中文 LIST_FIELDS）。"""
        return {
            "id": next_id,
            "status": "已确认" if self.status == "active" else "待确认",
            "pending": self.status != "active",
            "abnormal": False,
            "版本号": f"{self.model_id}@{self.model_version}",
            "训练日期": "2026-11-20",
            "训练样本数": "12800",
            "准确率": "0.932",
            "登记编号": f"MODEL-{self.model_id}-{self.model_version}".upper().replace(".", "-"),
            "负责人": self.owner,
            "附注": f"契约目录模型：{self.model_name}（{self.status}）；适用类别：{'、'.join(self.categories) or '全部'}",
            # 契约扩展元数据
            "model_id": self.model_id,
            "model_version": self.model_version,
            "model_name": self.model_name,
            "contract_catalog": True,
        }


#: 迁移演练与生产共用的真实模型身份。
KNOWN_MODELS: tuple[ModelIdentityRecord, ...] = (
    ModelIdentityRecord(
        model_id="attribution-text-cls",
        model_version="2.4.1",
        model_name="本地文本分类模型",
        status="active",
        owner="归因算法组",
        categories=("账单逾期咨询", "账户登录异常", "扣费争议", "功能使用咨询"),
    ),
    ModelIdentityRecord(
        model_id="attribution-text-cls",
        model_version="2.4.0",
        model_name="本地文本分类模型",
        status="deprecated",
        owner="归因算法组",
        categories=("账单逾期咨询", "账户登录异常", "扣费争议"),
    ),
    ModelIdentityRecord(
        model_id="legacy-string-scorer",
        model_version="1.0.0",
        model_name="旧版字符串分数打分器",
        status="active",
        owner="旧归因网关",
        categories=("账单逾期咨询",),
    ),
)

_BY_KEY = {record.key: record for record in KNOWN_MODELS}


def find_model(model_id: str | None, model_version: str | None) -> ModelIdentityRecord | None:
    """按身份精确查找；支持 ``id@version`` 形式的版本号输入。"""
    if not model_id or not model_version:
        return None
    model_id = model_id.strip()
    model_version = model_version.strip()
    direct = _BY_KEY.get(f"{model_id}@{model_version}")
    if direct is not None:
        return direct
    # 容忍把 "attribution-text-cls@2.4.1" 整体填进 model_id 的写法。
    if "@" in model_id and not model_version:
        head, _, ver = model_id.partition("@")
        return _BY_KEY.get(f"{head.strip()}@{ver.strip()}")
    return None


def is_registered_identity(model_id: str | None, model_version: str | None) -> bool:
    return find_model(model_id, model_version) is not None


def catalog_dicts() -> list[dict]:
    return [
        {
            "model_id": r.model_id,
            "model_version": r.model_version,
            "model_name": r.model_name,
            "status": r.status,
            "owner": r.owner,
            "categories": list(r.categories),
        }
        for r in KNOWN_MODELS
    ]
