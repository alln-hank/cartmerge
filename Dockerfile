ARG CARTLAB_NODE_IMAGE=node:22-alpine
ARG CARTLAB_PYTHON_IMAGE=python:3.12-slim

FROM ${CARTLAB_NODE_IMAGE} AS web-build
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM ${CARTLAB_PYTHON_IMAGE}
WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY cartlab/ ./cartlab/
COPY --from=web-build /app/web/dist ./web/dist
ENV PYTHONUNBUFFERED=1
ENV CARTLAB_DATA_DIR=/data
EXPOSE 8760
CMD ["python", "-m", "cartlab.controller", "--host", "0.0.0.0"]

