ARG CARTMERGE_NODE_IMAGE=node:22-alpine
ARG CARTMERGE_PYTHON_IMAGE=python:3.12-slim

FROM ${CARTMERGE_NODE_IMAGE} AS web-build
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM ${CARTMERGE_PYTHON_IMAGE}
WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY cartmerge/ ./cartmerge/
COPY --from=web-build /app/web/dist ./web/dist
ENV PYTHONUNBUFFERED=1
ENV CARTMERGE_DATA_DIR=/data
EXPOSE 8760
CMD ["python", "-m", "cartmerge.controller", "--host", "0.0.0.0"]

