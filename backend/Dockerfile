FROM python:3.12-slim
WORKDIR /srv/app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# 构建闸门：镜像构建时执行版本兼容校验（Pydantic 2.14.3 契约 v1/v2、映射、正反例）。
RUN python scripts/check_contract_compat.py
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
