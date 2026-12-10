# CartMerge：网络分区下的分布式购物车

CartMerge 是一个用于并行与分布式计算课程的购物车实验系统。手机端和电脑端连接不同副本，同时修改同一个购物车。实验通过消息层注入分区、重复投递、延迟、乱序、丢弃响应和节点宕机，观察副本合并与恢复。

## 系统结构

```text
Vue 3 页面
    │ HTTP
    ▼
FastAPI 控制服务 :8760
    ├── 副本 A :8761 / SQLite A
    ├── 副本 B :8762 / SQLite B
    ├── 副本 C :8763 / SQLite C
    └── 副本 D :8764 / SQLite D（迁移实验加入）
```

控制服务负责页面 API、节点进程管理、故障规则和消息队列。每个副本是独立 Python 进程，各自保存 SQLite 数据库。复制消息经控制服务转发，便于按链路控制投递。写入成功表示一个本地 SQLite 事务已提交，其他副本异步追赶。

## 核心状态

购物车状态由四类记录组成。

- `adds` 为每件商品保存唯一标记、SKU 和添加人。
- `removed` 保存已删除的商品标记。
- `vv` 保存各副本的逻辑计数。
- `requests` 保存请求 ID 与操作摘要，供安全重试使用。

商品实例按“添加事实减去已删除事实”计算。加购生成新标记；删除只引用当前读到的标记；合并对添加、删除和请求收据取并集，对版本向量逐项取最大值。删除记录暂不做垃圾回收，适合教学规模的数据量。

## 本机启动

需要 Python 3.11 以上和 Node.js 20 以上。

终端一，在项目目录中安装后端依赖并启动控制服务。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m cartmerge.controller
```

终端二，启动 Vue 开发服务器。

```powershell
cd web
npm install
npm run dev
```

打开 <http://127.0.0.1:5173>。API 服务为 <http://127.0.0.1:8760>。默认启动 A、B、C，D 在迁移实验时启动。按 `Ctrl+C` 关闭控制服务及它启动的副本进程。SQLite 数据保存在 `.cartmerge-data/`。

运行 CRDT 与 SQLite 单元测试。

```powershell
python -X utf8 -m unittest discover -s tests -v
```

## Docker 启动

```powershell
docker compose -f compose.yaml up --build
```

打开 <http://127.0.0.1:8760>。停止容器时保留命名卷中的副本数据库。

如果 Docker Hub 拉取基础镜像超时，可从 Amazon ECR Public 的 Docker 官方镜像库构建。

```powershell
docker compose build --build-arg CARTMERGE_NODE_IMAGE=public.ecr.aws/docker/library/node:22-alpine --build-arg CARTMERGE_PYTHON_IMAGE=public.ecr.aws/docker/library/python:3.12-slim
docker compose up --no-build
```

Docker 配置在一个容器中启动控制服务和多个独立副本进程。课程演示的网络分区由控制服务的有向消息链路模拟，节点宕机由停止实际副本进程模拟。

## 引导实验

实验页提供以下主题。每一步按钮会执行对应操作并读取实际副本状态、消息队列或请求时间线，满足判据后才推进步骤。通过记录可导出为 JSON，包含最终副本状态和当前购物车的客户端请求时间线。

1. 正常双端同步
2. 网络分区与并发合并
3. 并发删除与重新加购
4. 副本宕机与重启
5. 同步消息重复三次
6. 延迟 10 秒与乱序
7. 写入成功但响应丢失
8. 新副本迁移中断
9. 系统时钟回拨一分钟
10. 两个客户端同时 CAS
11. 热点购物车压测

热点压测把一半加购请求集中到同一购物车，另一半分散到独立购物车。页面记录请求成功与失败、总耗时、吞吐、P50、P95，并读取热点购物车的最终数量。该实验导出的 JSON 包含压测指标与热点购物车的副本状态。结果只描述本机、本轮参数和当前实现。

也可以从命令行运行相同的 50% 热点负载。

```powershell
python tools/benchmark.py --requests 120 --workers 8
```

脚本输出 JSON，核对热点购物车实读数量是否等于成功确认的热点请求数。

## 答辩时说明

- 分区期间可以对可达副本提交本地写入，确认范围是一个副本。
- 更新传播完成后，合法 CRDT 状态会收敛；分区期间允许读取到旧状态。
- 版本向量帮助解释因果关系和并发，物理时钟回拨不改变逻辑计数。
- 响应丢失可能发生在写入提交之后，安全重试应沿用原请求 ID 和操作内容。
- CAS 只保证一个副本本地的比较并交换。不同副本各自成功不构成全局唯一名额。
- 当前状态页并发读取多个节点，不是原子分布式快照。
- 客户端请求时间线保存在控制服务内存中，控制服务重启后会清空；购物车副本数据保存在各自 SQLite 文件中。
- 控制服务负责实验控制和消息转发，是教学原型中的控制面单点。
- 删除记录与请求收据没有压缩机制，全量快照适合小规模实验。

## 目录

```text
cartmerge/
  cartmerge/
    crdt.py        购物车实例、观察删除、版本向量与合并
    store.py       SQLite 事务、CAS 与分片导入
    replica.py     独立副本 HTTP 服务
    controller.py  节点管理、实验 API 和故障消息队列
  web/
    src/main.js    Vue 页面与实验控制
    src/style.css  页面样式
  Dockerfile
  compose.yaml
  requirements.txt
```

课程报告和 PPT 应使用本机重新运行后得到的截图与指标，并记录实际遇到的问题和改动过程。仓库中的 README 用于帮助复现，不替代个人对算法、故障结果和设计边界的说明。

