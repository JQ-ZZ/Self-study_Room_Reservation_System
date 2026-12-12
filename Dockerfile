ARG NODE_IMAGE=node:24-slim
FROM python:3.12-slim AS common
WORKDIR /app
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app
COPY requirements.txt ./
COPY m3/requirements.txt m3/requirements.txt
RUN pip install --no-cache-dir -r m3/requirements.txt
COPY m1_demo m1_demo
COPY m3 m3
COPY shared shared

FROM common AS m1
CMD ["python", "-m", "uvicorn", "m1_demo.app:app", "--host", "0.0.0.0", "--port", "8000"]

FROM common AS m3
CMD ["sh", "-c", "python -m m3.manage migrate && exec python -m uvicorn m3.app:create_app --factory --host 0.0.0.0 --port 8001"]

FROM python:3.12-slim AS m2
WORKDIR /app
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PYTHONUNBUFFERED=1
COPY m2_demo/backend/services/m2/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY m2_demo/backend/services/m2 .
CMD ["sh", "-c", "python -m alembic upgrade head && exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8080"]

FROM ${NODE_IMAGE} AS assistant
WORKDIR /app
ARG NPM_REGISTRY=https://registry.npmmirror.com
COPY agent/package*.json ./
RUN npm ci --omit=dev --registry=$NPM_REGISTRY
COPY agent/*.mjs ./
ENV HOST=0.0.0.0 PORT=8090 NODE_ENV=production
USER node
CMD ["node", "server.mjs"]
