import { createApp, onMounted, onUnmounted, ref, computed } from "vue";
import "./style.css";
import template from "./workbench.html?raw";

const pageTitles = {labs: "故障实验台", cart: "双端购物车", messages: "消息日志"};
const clients = [{ key: "A", name: "手机端" }, { key: "B", name: "电脑端" }];

function formatTime(seconds) {
  return new Date(seconds * 1000).toLocaleTimeString();
}

const catalog = [
  { sku: "banana", name: "香蕉", price: 5, emoji: "🍌" },
  { sku: "yogurt", name: "原味酸奶", price: 8, emoji: "🥛" },
  { sku: "bread", name: "全麦面包", price: 12, emoji: "🍞" },
  { sku: "coffee", name: "咖啡豆", price: 58, emoji: "☕" },
  { sku: "orange", name: "橙子", price: 7, emoji: "🍊" },
];

const labs = [
  {
    id: "normal",
    title: "正常双端同步",
    tag: "基线",
    intro: "手机端与电脑端连接不同副本，修改同一辆购物车。",
    prediction: "一端加购后，另一端应在消息送达后看到新增。",
    steps: ["重置实验", "手机端加香蕉", "电脑端减掉香蕉"],
  },
  {
    id: "partition",
    title: "网络分区与并发合并",
    tag: "CRDT",
    intro: "把 A 与其他节点隔离，手机和电脑分别加购。",
    prediction: "分区时两端都能写，恢复后香蕉以外的新增也全部保留。",
    steps: [
      "隔离 A",
      "手机经 A 加酸奶",
      "电脑经 B 加面包",
      "恢复链路并观察收敛",
    ],
  },
  {
    id: "conflict",
    title: "并发删除与重新加购",
    tag: "删除语义",
    intro: "两端都看见旧香蕉，一端删除旧实例，另一端加一件新香蕉。",
    prediction: "删除只针对已观察实例，新加的香蕉在合并后仍可见。",
    steps: ["准备共享香蕉", "隔离 A", "A 删除旧实例，B 新增香蕉", "恢复链路"],
  },
  {
    id: "crash",
    title: "副本宕机与重启",
    tag: "持久化",
    intro: "停止 A 进程，让 B、C 继续写入，再启动 A。",
    prediction: "A 恢复磁盘中的购物车状态，并补齐停机期间的更新。",
    steps: ["停止 A", "电脑经 B 加面包", "启动 A 并观察"],
  },
  {
    id: "duplicate",
    title: "同步消息重复三次",
    tag: "幂等",
    intro: "同一份购物车状态通过链路重复投递。",
    prediction: "三个副本都能收到消息，商品数量仍只增加一件。",
    steps: ["设置副本数为 3", "加购一件橙子", "检查消息记录与数量"],
  },
  {
    id: "reorder",
    title: "延迟 10 秒与乱序",
    tag: "乱序",
    intro: "先加香蕉，再删除同一实例，让删除状态先于旧快照到达。",
    prediction: "迟到的旧快照不能清除删除记录，香蕉不会复活。",
    steps: ["开启 10 秒延迟与乱序", "快速添加并删除香蕉", "等待队列并检查状态"],
  },
  {
    id: "lost-ack",
    title: "磁盘写成功但响应丢失",
    tag: "请求去重",
    intro: "节点提交购物车后，控制台丢弃客户端确认。",
    prediction: "同 ID 重试命中收据，商品数量不会再次增加。",
    steps: ["设置 A 丢弃下一次确认", "通过 A 加购", "使用原请求 ID 重试"],
  },
  {
    id: "migration",
    title: "新副本迁移中断",
    tag: "原子导入",
    intro: "把购物车快照分成 8 片，目标收到 4 片时暂停。",
    prediction: "未收齐并校验的目标副本不开放服务，完整提交后才加入。",
    steps: ["开始迁移并传 4 片", "停止 D 后重启", "传完剩余分片并提交"],
  },
  {
    id: "clock",
    title: "系统时钟回拨一分钟",
    tag: "版本向量",
    intro: "只修改 A 的实验时钟偏移，再执行一次加购。",
    prediction: "墙钟回退不影响节点逻辑计数递增和购物车合并。",
    steps: ["设置 A 时钟 -60 秒", "加购一件面包", "比较逻辑版本并恢复时钟"],
  },
  {
    id: "cas",
    title: "两个客户端同时 CAS",
    tag: "局部原子性",
    intro: "两个客户端同时领取同一节点的最后一张优惠券，再比较分区两侧。",
    prediction:
      "同节点同版本竞争一成一败；不同副本可各自成功，说明 CAS 不是全局协议。",
    steps: [
      "让 A 上两个请求竞争版本 0",
      "记录 200 与 409",
      "隔离后让 A、B 分别 CAS",
      "恢复链路并查看两个节点的本地版本",
    ],
  },
  {
    id: "hot",
    title: "热点购物车压测",
    tag: "50% 热点",
    intro: "一半请求集中同一购物车，其余请求分散到独立购物车。",
    prediction: "记录本轮吞吐、延迟、失败数，并核对热点购物车实际件数。",
    steps: ["设置请求数与并发数", "运行负载", "记录实际结果"],
  },
];

createApp({
  setup() {
    const status = ref(null);
    const dispatch = ref({ pending: [], recent: [], network: {} });
    const operations = ref([]);
    const activeTab = ref("labs");
    const selectedLab = ref(labs.find((lab) => lab.id === "partition"));
    const stepIndex = ref(0);
    const stepResults = ref([]);
    const guidedData = ref({});
    const phones = ref({ A: "A", B: "B" });
    const busy = ref(false);
    const notice = ref("");
    const error = ref("");
    const hotRequests = ref(120);
    const hotWorkers = ref(8);
    const hotResult = ref(null);
    const onlineCount = computed(() => status.value?.nodes.filter((node) => node.online && node.ready).length ?? 0);
    const migration = computed(() => status.value?.migration);
    const currentStep = computed(
      () => selectedLab.value.steps[stepIndex.value] || null,
    );
    let timer;
    let refreshing = false;

    async function api(path, body) {
      const response = await fetch(path, {
        method: body === undefined ? "GET" : "POST",
        headers:
          body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok)
        throw new Error(
          data.detail?.message || data.detail || `HTTP ${response.status}`,
        );
      return data;
    }

    async function refresh(force = false) {
      if (refreshing || (busy.value && !force)) return;
      refreshing = true;
      try {
        const [nextStatus, nextDispatch, nextOperations] = await Promise.all([
          api("/api/status"),
          api("/api/dispatch"),
          api("/api/operations"),
        ]);
        status.value = nextStatus;
        dispatch.value = nextDispatch;
        operations.value = nextOperations.attempts;
      } catch (reason) {
        error.value = reason.message;
      } finally {
        refreshing = false;
      }
    }

    function nodeState(node) {
      return status.value?.nodes?.find((item) => item.node === node);
    }

    function cartFor(node) {
      return (
        nodeState(node)?.cart || {
          items: [],
          quantity: 0,
          total_cents: 0,
          vv: {},
          tombstones: 0,
        }
      );
    }

    function quantity(node, sku) {
      return (
        cartFor(node).items.find((item) => item.sku === sku)?.quantity || 0
      );
    }

    function membersFor(node, sku) {
      return (
        cartFor(node).items.find((item) => item.sku === sku)?.members || []
      );
    }

    function say(message) {
      notice.value = message;
      error.value = "";
      window.setTimeout(() => {
        if (notice.value === message) notice.value = "";
      }, 3500);
    }

    async function run(action) {
      if (busy.value) return;
      busy.value = true;
      error.value = "";
      try {
        await action();
      } catch (reason) {
        error.value = reason.message;
      } finally {
        await refresh(true);
        busy.value = false;
      }
    }

    async function operate(node, kind, sku, requestId = crypto.randomUUID()) {
      const observed =
        kind === "remove"
          ? (
              cartFor(node).items.find((item) => item.sku === sku)?.tags || []
            ).slice(0, 1)
          : [];
      if (kind === "remove" && !observed.length)
        throw new Error("所选副本当前没有这件商品");
      return api("/api/operation", {
        node,
        cart_id: status.value.cart_id,
        request_id: requestId,
        operation: {
          kind,
          sku,
          observed,
          added_by: node === "A" ? "手机端" : "电脑端",
        },
      });
    }

    async function add(node, sku) {
      return run(() => operate(node, "add", sku));
    }
    async function remove(node, sku) {
      return run(() => operate(node, "remove", sku));
    }

    async function reset() {
      await prepareCart(true);
      selectLab(labs[0]);
      hotResult.value = null;
      say("新购物车已准备，A、B、C 已恢复正常链路。");
    }

    async function restartSelectedLab() {
      await prepareCart(true);
      stepIndex.value = 0;
      stepResults.value = [];
      guidedData.value = {};
      say(`已为“${selectedLab.value.title}”准备新购物车。`);
    }

    async function prepareCart(seed = true) {
      const result = await api("/api/experiment/new", { seed });
      status.value = { ...status.value, cart_id: result.cart_id };
      guidedData.value = {};
      hotResult.value = null;
      return result.cart_id;
    }

    function selectLab(lab) {
      selectedLab.value = lab;
      stepIndex.value = 0;
      stepResults.value = [];
      guidedData.value = {};
    }

    function nodeIn(snapshot, node) {
      return snapshot.nodes.find((entry) => entry.node === node);
    }

    function itemQuantity(node, sku, snapshot) {
      return (
        nodeIn(snapshot, node)?.cart?.items.find((item) => item.sku === sku)
          ?.quantity || 0
      );
    }

    async function waitForStatus(predicate, timeout = 12000) {
      const deadline = Date.now() + timeout;
      let last;
      while (Date.now() < deadline) {
        last = await api("/api/status");
        status.value = last;
        if (predicate(last)) return last;
        await new Promise((resolve) => window.setTimeout(resolve, 250));
      }
      if (last) status.value = last;
      throw new Error("等待节点达到预期状态超时");
    }

    async function waitForSeededCart(cartId) {
      return waitForStatus(
        (snapshot) =>
          snapshot.cart_id === cartId &&
          snapshot.converged &&
          ["A", "B", "C"].every(
            (node) => itemQuantity(node, "banana", snapshot) === 1,
          ),
      );
    }

    function requireResult(condition, message) {
      if (!condition) throw new Error(message);
    }

    async function setNetwork(body, message) {
      await api("/api/network", body);
      say(message);
    }

    async function loseNextReply() {
      await api("/api/fault/reply", { node: "A", enabled: true });
      const requestId = crypto.randomUUID();
      try {
        await api("/api/operation", {
          node: "A",
          cart_id: status.value.cart_id,
          request_id: requestId,
          operation: { kind: "add", sku: "orange", added_by: "手机端" },
        });
      } catch (_) {
        say(`确认响应已丢失。请求 ID ${requestId} 可用于安全重试。`);
      }
      window.lastLostRequestId = requestId;
    }

    async function retryLost() {
      const requestId = window.lastLostRequestId;
      if (!requestId) throw new Error("请先制造一次响应丢失");
      await api("/api/operation", {
        node: "A",
        cart_id: status.value.cart_id,
        request_id: requestId,
        operation: { kind: "add", sku: "orange", added_by: "手机端" },
      });
      say("同一请求 ID 已去重，橙子没有重复增加。");
    }

    async function casRace() {
      const key = `${status.value.cart_id}-coupon-race`;
      const requests = ["手机端", "电脑端"].map((value) =>
        api("/api/cas", {
          node: "A",
          key,
          expected: 0,
          value,
        })
          .then((result) => ({ status: "200 OK", result }))
          .catch((reason) => ({
            status: "409 Conflict",
            reason: reason.message,
          })),
      );
      const results = await Promise.all(requests);
      say(
        `A 上的 CAS 结果为 ${results.map((item) => item.status).join(" / ")}`,
      );
      return results;
    }

    async function migrationStart() {
      const result = await api("/api/migration/start", {
        source: "A",
        target: "D",
        pause_after: 4,
      });
      say(`迁移暂停在 ${result.sent}/${result.total} 片，D 仍不可服务。`);
    }

    async function migrationStep() {
      const result = await api("/api/migration/step", {});
      say(`D 已收到 ${result.sent}/${result.total} 片。`);
    }

    async function migrationCommit() {
      await api("/api/migration/commit", {});
      say("快照校验并提交完成，D 已开放服务。");
    }

    async function runHotLoad() {
      const total = Math.max(
        2,
        Math.min(1000, Math.floor((Number(hotRequests.value) || 120) / 2) * 2),
      );
      const workers = Math.max(1, Math.min(64, Number(hotWorkers.value) || 8));
      const prefix = `load-${crypto.randomUUID()}`;
      const hotCount = Math.floor(total / 2);
      let cursor = 0;
      let completed = 0;
      let failed = 0;
      let hotCompleted = 0;
      const latencies = [];
      const started = performance.now();
      async function worker() {
        while (true) {
          const index = cursor++;
          if (index >= total) return;
          const hot = index < hotCount;
          const cartId = hot ? `${prefix}-hot` : `${prefix}-${index}`;
          const requestStarted = performance.now();
          try {
            await api("/api/operation", {
              node: "A",
              cart_id: cartId,
              request_id: crypto.randomUUID(),
              operation: { kind: "add", sku: "banana", added_by: "压测" },
            });
            completed += 1;
            if (hot) hotCompleted += 1;
          } catch (_) {
            failed += 1;
          }
          latencies.push(performance.now() - requestStarted);
        }
      }
      await Promise.all(
        Array.from({ length: Math.min(workers, total) }, worker),
      );
      const elapsed = performance.now() - started;
      const observed = await api(
        `/api/status?cart_id=${encodeURIComponent(`${prefix}-hot`)}`,
      );
      const hotNode = observed.nodes.find((node) => node.node === "A");
      const hotQuantity = hotNode?.cart?.quantity || 0;
      latencies.sort((left, right) => left - right);
      const percentile = (ratio) =>
        latencies[Math.max(0, Math.ceil(latencies.length * ratio) - 1)] || 0;
      hotResult.value = {
        cartId: `${prefix}-hot`,
        total,
        workers,
        hotCount,
        completed,
        failed,
        elapsed,
        throughput: completed / (elapsed / 1000),
        hotQuantity,
        hotCompleted,
        p50: percentile(0.5),
        p95: percentile(0.95),
      };
      say(
        `压测完成。热点购物车实读 ${hotQuantity} 件，热点请求成功 ${hotCompleted} 件。`,
      );
      return hotResult.value;
    }

    async function guidedStep(labId, index) {
      if (labId === "normal") {
        if (index === 0) {
          const cartId = await prepareCart(true);
          await waitForSeededCart(cartId);
          return "新购物车已建立，A、B、C 都读到 1 件香蕉。";
        }
        if (index === 1) {
          await operate("A", "add", "banana");
          await waitForStatus(
            (snapshot) =>
              snapshot.converged &&
              itemQuantity("A", "banana", snapshot) === 2 &&
              itemQuantity("B", "banana", snapshot) === 2,
          );
          return "A 写入后，B 已读到 2 件香蕉。";
        }
        const snapshot = await api("/api/status");
        const tag = nodeIn(snapshot, "B").cart.items.find(
          (item) => item.sku === "banana",
        )?.tags[0];
        requireResult(tag, "B 当前没有可删除的香蕉实例");
        await api("/api/operation", {
          node: "B",
          cart_id: snapshot.cart_id,
          request_id: crypto.randomUUID(),
          operation: {
            kind: "remove",
            sku: "banana",
            observed: [tag],
            added_by: "电脑端",
          },
        });
        await waitForStatus(
          (next) =>
            next.converged &&
            itemQuantity("A", "banana", next) === 1 &&
            itemQuantity("B", "banana", next) === 1,
        );
        return "B 删除一件后，A、B 都剩 1 件香蕉。";
      }

      if (labId === "partition") {
        if (index === 0) {
          const cartId = await prepareCart(true);
          await waitForSeededCart(cartId);
          await api("/api/network", { isolate: "A" });
          const snapshot = await api("/api/status");
          requireResult(
            snapshot.network.blocked.some(
              ([source, target]) => source === "A" && target === "B",
            ),
            "A 到 B 的链路没有被隔离",
          );
          return "A 与 B、C 双向隔离，三个节点进程仍在线。";
        }
        if (index === 1) {
          await operate("A", "add", "yogurt");
          const snapshot = await api("/api/status");
          requireResult(
            itemQuantity("A", "yogurt", snapshot) === 1 &&
              itemQuantity("B", "yogurt", snapshot) === 0,
            "分区期间的 A/B 状态不符合预期",
          );
          return "分区期间 A 已保存酸奶，B 尚未收到。";
        }
        if (index === 2) {
          await operate("B", "add", "bread");
          const snapshot = await api("/api/status");
          requireResult(
            itemQuantity("B", "bread", snapshot) === 1 &&
              itemQuantity("A", "bread", snapshot) === 0,
            "B 的本地写入或分区状态不符合预期",
          );
          return "B 已本地保存面包，A 尚未收到。";
        }
        await api("/api/network", { heal: true });
        const final = await waitForStatus(
          (snapshot) =>
            snapshot.converged &&
            ["A", "B", "C"].every(
              (node) =>
                itemQuantity(node, "yogurt", snapshot) === 1 &&
                itemQuantity(node, "bread", snapshot) === 1 &&
                itemQuantity(node, "banana", snapshot) === 1,
            ),
        );
        return `A、B、C 已收敛，酸奶、面包和香蕉各 1 件。哈希 ${nodeIn(final, "A").cart.state_hash.slice(0, 10)}。`;
      }

      if (labId === "conflict") {
        if (index === 0) {
          const cartId = await prepareCart(true);
          const snapshot = await waitForSeededCart(cartId);
          guidedData.value.oldBananaTag = nodeIn(snapshot, "A").cart.items.find(
            (item) => item.sku === "banana",
          ).tags[0];
          return "两端都已读到同一件旧香蕉。";
        }
        if (index === 1) {
          await api("/api/network", { isolate: "A" });
          return "A 已与其他副本隔离。";
        }
        if (index === 2) {
          const cartId = status.value.cart_id;
          const oldTag = guidedData.value.oldBananaTag;
          const results = await Promise.all([
            api("/api/operation", {
              node: "A",
              cart_id: cartId,
              request_id: crypto.randomUUID(),
              operation: {
                kind: "remove",
                sku: "banana",
                observed: [oldTag],
                added_by: "手机端",
              },
            }),
            api("/api/operation", {
              node: "B",
              cart_id: cartId,
              request_id: crypto.randomUUID(),
              operation: { kind: "add", sku: "banana", added_by: "电脑端" },
            }),
          ]);
          const snapshot = await api("/api/status");
          requireResult(
            results.length === 2 &&
              itemQuantity("A", "banana", snapshot) === 0 &&
              itemQuantity("B", "banana", snapshot) === 2,
            "并发删除和新增没有形成预期的分区状态",
          );
          return "A 删除了旧实例，B 保留旧实例并增加了新实例。";
        }
        await api("/api/network", { heal: true });
        const final = await waitForStatus(
          (snapshot) =>
            snapshot.converged && itemQuantity("A", "banana", snapshot) === 1,
        );
        const live = nodeIn(final, "A").cart.items.find(
          (item) => item.sku === "banana",
        ).tags;
        requireResult(
          nodeIn(final, "A").cart.raw.removed.includes(
            guidedData.value.oldBananaTag,
          ) && !live.includes(guidedData.value.oldBananaTag),
          "旧香蕉删除标记没有保留",
        );
        return "合并后旧实例仍被删除，新加的香蕉保留，最终数量为 1。";
      }

      if (labId === "crash") {
        if (index === 0) {
          await prepareCart(true);
          await waitForSeededCart(status.value.cart_id);
          await api("/api/node", { node: "A", action: "stop" });
          const snapshot = await waitForStatus(
            (next) => !nodeIn(next, "A").online,
          );
          requireResult(
            nodeIn(snapshot, "B").online && nodeIn(snapshot, "C").online,
            "A 停止时 B、C 应继续在线",
          );
          return "A 进程已停止，B 和 C 仍然在线。";
        }
        if (index === 1) {
          await operate("B", "add", "bread");
          const snapshot = await api("/api/status");
          requireResult(
            itemQuantity("B", "bread", snapshot) === 1 &&
              !nodeIn(snapshot, "A").online,
            "B 写入或 A 离线状态不符合预期",
          );
          return "B 已在 A 离线期间保存面包。";
        }
        await api("/api/node", { node: "A", action: "start" });
        const final = await waitForStatus(
          (snapshot) =>
            snapshot.converged &&
            itemQuantity("A", "bread", snapshot) === 1 &&
            itemQuantity("A", "banana", snapshot) === 1,
          10000,
        );
        return `A 从磁盘恢复并补齐面包，副本已收敛为 ${nodeIn(final, "A").cart.state_hash.slice(0, 10)}。`;
      }

      if (labId === "duplicate") {
        if (index === 0) {
          const cartId = await prepareCart(true);
          await waitForSeededCart(cartId);
          await api("/api/network", { copies: 3 });
          return "A 到其他副本的后续状态消息将各投递三份。";
        }
        if (index === 1) {
          await operate("A", "add", "orange");
          await waitForStatus(
            (snapshot) =>
              snapshot.converged &&
              ["A", "B", "C"].every(
                (node) => itemQuantity(node, "orange", snapshot) === 1,
              ),
          );
          return "橙子状态已到达三个副本，当前每个副本各 1 件。";
        }
        let packets;
        const deadline = Date.now() + 6000;
        do {
          packets = await api("/api/dispatch");
          const repeated = packets.recent.filter(
            (packet) =>
              packet.source === "A" &&
              packet.reason === "write" &&
              packet.copies === 3 &&
              packet.status === "delivered",
          );
          if (
            ["B", "C"].every((target) =>
              [1, 2, 3].every((copy) =>
                repeated.some(
                  (packet) => packet.target === target && packet.copy === copy,
                ),
              ),
            )
          )
            break;
          await new Promise((resolve) => window.setTimeout(resolve, 200));
        } while (Date.now() < deadline);
        const repeated = packets.recent.filter(
          (packet) =>
            packet.source === "A" &&
            packet.reason === "write" &&
            packet.copies === 3 &&
            packet.status === "delivered",
        );
        requireResult(
          ["B", "C"].every((target) =>
            [1, 2, 3].every((copy) =>
              repeated.some(
                (packet) => packet.target === target && packet.copy === copy,
              ),
            ),
          ),
          "尚未观察到发往 B、C 的三份实际送达记录",
        );
        const snapshot = await api("/api/status");
        requireResult(
          ["A", "B", "C"].every(
            (node) => itemQuantity(node, "orange", snapshot) === 1,
          ),
          "重复投递改变了购物车数量",
        );
        return "B、C 各收到第 1、2、3 份消息，橙子仍各 1 件。";
      }

      if (labId === "reorder") {
        if (index === 0) {
          await prepareCart(false);
          await api("/api/network", { delay_ms: 10000, reorder: true });
          return "新购物车为空，已设置 10 秒基础延迟和按链路交替延迟。";
        }
        if (index === 1) {
          const cartId = status.value.cart_id;
          const added = await api("/api/operation", {
            node: "A",
            cart_id: cartId,
            request_id: crypto.randomUUID(),
            operation: { kind: "add", sku: "banana", added_by: "手机端" },
          });
          const tag = added.cart.items.find((item) => item.sku === "banana")
            ?.tags[0];
          requireResult(tag, "添加结果中没有香蕉标记");
          await api("/api/operation", {
            node: "A",
            cart_id: cartId,
            request_id: crypto.randomUUID(),
            operation: {
              kind: "remove",
              sku: "banana",
              observed: [tag],
              added_by: "手机端",
            },
          });
          const packets = await api("/api/dispatch");
          const writes = packets.pending
            .filter(
              (packet) =>
                packet.source === "A" &&
                packet.target === "B" &&
                packet.reason === "write" &&
                packet.cart_ids?.includes(cartId),
            )
            .sort((left, right) => left.id - right.id);
          requireResult(
            writes.length >= 2,
            "添加和删除的消息没有排入 A 到 B 队列",
          );
          guidedData.value.reorderPacketIds = writes
            .slice(0, 2)
            .map((packet) => packet.id);
          return "添加快照和删除快照已分别排队，删除消息计划先到。";
        }
        const ids = guidedData.value.reorderPacketIds || [];
        requireResult(ids.length === 2, "请先执行添加和删除步骤");
        const deadline = Date.now() + 18000;
        let packets;
        let oldPacket;
        let newPacket;
        do {
          packets = await api("/api/dispatch");
          oldPacket = packets.recent.find((packet) => packet.id === ids[0]);
          newPacket = packets.recent.find((packet) => packet.id === ids[1]);
          if (oldPacket?.delivered_at && newPacket?.delivered_at) break;
          await new Promise((resolve) => window.setTimeout(resolve, 250));
        } while (Date.now() < deadline);
        requireResult(
          oldPacket?.delivered_at && newPacket?.delivered_at,
          "等待指定消息送达超时",
        );
        requireResult(
          oldPacket.delivered_at > newPacket.delivered_at,
          "指定消息没有按删除先到、旧添加后到的顺序送达",
        );
        const final = await waitForStatus(
          (snapshot) =>
            snapshot.converged && itemQuantity("B", "banana", snapshot) === 0,
          5000,
        );
        requireResult(
          nodeIn(final, "B").cart.raw.removed.length === 1,
          "B 没有保留删除记录",
        );
        return "删除消息先到，旧添加消息后到；B 的香蕉仍为 0 件。";
      }

      if (labId === "lost-ack") {
        if (index === 0) {
          await prepareCart(false);
          await api("/api/fault/reply", { node: "A", enabled: true });
          const requestId = crypto.randomUUID();
          guidedData.value.lostRequestId = requestId;
          let lost = false;
          try {
            await api("/api/operation", {
              node: "A",
              cart_id: status.value.cart_id,
              request_id: requestId,
              operation: { kind: "add", sku: "orange", added_by: "手机端" },
            });
          } catch (reason) {
            lost = String(reason.message).includes("节点已提交");
          }
          const operations = await api("/api/operations");
          const attempt = operations.attempts.find(
            (item) => item.request_id === requestId,
          );
          requireResult(
            lost &&
              attempt?.status === "response_lost" &&
              attempt.node_committed,
            "没有观察到提交后丢失响应",
          );
          const snapshot = await api("/api/status");
          requireResult(
            itemQuantity("A", "orange", snapshot) === 1,
            "响应丢失时节点没有保存橙子",
          );
          return `节点已提交橙子，客户端未确认。请求 ID ${requestId.slice(0, 10)}。`;
        }
        if (index === 1) {
          const requestId = guidedData.value.lostRequestId;
          const result = await api("/api/operation", {
            node: "A",
            cart_id: status.value.cart_id,
            request_id: requestId,
            operation: { kind: "add", sku: "orange", added_by: "手机端" },
          });
          requireResult(result.duplicate, "重试没有命中请求收据");
          return "原请求 ID 重试命中去重收据。";
        }
        const operations = await api("/api/operations");
        const attempts = operations.attempts.filter(
          (item) => item.request_id === guidedData.value.lostRequestId,
        );
        const snapshot = await api("/api/status");
        requireResult(
          attempts.some((item) => item.status === "response_lost") &&
            attempts.some((item) => item.status === "deduplicated") &&
            itemQuantity("A", "orange", snapshot) === 1,
          "请求时间线或最终商品数量不符合预期",
        );
        return "时间线显示先提交、后丢响应、再去重重试；橙子仍只有 1 件。";
      }

      if (labId === "migration") {
        if (index === 0) {
          await prepareCart(true);
          await waitForSeededCart(status.value.cart_id);
          const migration = await api("/api/migration/start", {
            source: "A",
            target: "D",
            pause_after: 4,
          });
          const snapshot = await api("/api/status");
          requireResult(
            migration.sent === 4 && !nodeIn(snapshot, "D").ready,
            "迁移没有暂停在 4/8 或 D 已提前开放",
          );
          return "D 已收到 4/8 片，尚未提供购物车服务。";
        }
        if (index === 1) {
          await api("/api/node", { node: "D", action: "stop" });
          await api("/api/node", { node: "D", action: "start", joining: true });
          const snapshot = await api("/api/status");
          requireResult(
            nodeIn(snapshot, "D").online && !nodeIn(snapshot, "D").ready,
            "D 重启后不应开放半份快照",
          );
          let rejected = false;
          try {
            await api("/api/operation", {
              node: "D",
              cart_id: snapshot.cart_id,
              request_id: crypto.randomUUID(),
              operation: { kind: "add", sku: "orange", added_by: "电脑端" },
            });
          } catch (reason) {
            rejected = String(reason.message).includes("尚未完成迁移");
          }
          requireResult(rejected, "未完成迁移的 D 接受了业务写入");
          return "D 重启后仍未就绪，并拒绝普通写入。";
        }
        for (let part = 0; part < 4; part += 1)
          await api("/api/migration/step", {});
        await api("/api/migration/commit", {});
        const final = await waitForStatus(
          (snapshot) => nodeIn(snapshot, "D").ready && snapshot.converged,
          10000,
        );
        requireResult(
          itemQuantity("D", "banana", final) === 1,
          "D 没有读到完整快照中的香蕉",
        );
        return "8 片校验并提交，D 开放服务后已与其他副本收敛。";
      }

      if (labId === "clock") {
        if (index === 0) {
          const cartId = await prepareCart(true);
          const snapshot = await waitForSeededCart(cartId);
          guidedData.value.initialCounter = nodeIn(snapshot, "A").counter;
          await api("/api/fault/clock", { node: "A", offset: -60 });
          return "A 的实验时钟回拨 60 秒，逻辑计数起点已记录。";
        }
        if (index === 1) {
          await operate("A", "add", "bread");
          const snapshot = await api("/api/status");
          const a = nodeIn(snapshot, "A");
          requireResult(
            a.clock_offset === -60 &&
              a.counter > guidedData.value.initialCounter &&
              itemQuantity("A", "bread", snapshot) === 1,
            "回拨期间逻辑计数没有递增或写入失败",
          );
          return `A 的逻辑计数由 ${guidedData.value.initialCounter} 增至 ${a.counter}。`;
        }
        await api("/api/fault/clock", { node: "A", offset: 0 });
        const final = await waitForStatus(
          (snapshot) =>
            snapshot.converged &&
            ["A", "B", "C"].every(
              (node) => itemQuantity(node, "bread", snapshot) === 1,
            ),
        );
        return `时钟已恢复，面包传播到三个副本，状态哈希 ${nodeIn(final, "A").cart.state_hash.slice(0, 10)}。`;
      }

      if (labId === "cas") {
        if (index === 0) {
          await prepareCart(true);
          const results = await casRace();
          guidedData.value.localCas = results;
          return `A 上两个请求返回 ${results.map((item) => item.status).join(" / ")}。`;
        }
        if (index === 1) {
          const results = guidedData.value.localCas || [];
          requireResult(
            results.filter((item) => item.status === "200 OK").length === 1 &&
              results.filter((item) => item.status === "409 Conflict")
                .length === 1,
            "同节点同版本竞争应一成一败",
          );
          return "同一节点的版本 0 竞争恰好一成一败。";
        }
        if (index === 2) {
          await api("/api/network", { isolate: "A" });
          const key = `${status.value.cart_id}-cross-node-cas`;
          const results = await Promise.all(
            ["A", "B"].map(async (node) => {
              try {
                return await api("/api/cas", {
                  node,
                  key,
                  expected: 0,
                  value: node,
                });
              } catch (reason) {
                return { swapped: false, reason: reason.message };
              }
            }),
          );
          guidedData.value.crossNodeCas = results;
          requireResult(
            results.every((result) => result.swapped),
            "分区两侧各自使用本地版本 CAS 时应分别成功",
          );
          return "A、B 在隔离时各自以本地版本 0 CAS 成功。";
        }
        await api("/api/network", { heal: true });
        const key = `${status.value.cart_id}-cross-node-cas`;
        const [a, b] = await Promise.all(
          ["A", "B"].map((node) =>
            api(`/api/cas?node=${node}&key=${encodeURIComponent(key)}`),
          ),
        );
        requireResult(
          a.version === 1 && b.version === 1 && a.value !== b.value,
          "跨副本 CAS 的局部状态没有保留下来",
        );
        return "恢复通信后，两个本地 CAS 版本仍各为 1，值不同，展示了全局不变量风险。";
      }

      if (labId === "hot") {
        if (index === 0) {
          guidedData.value.hotResult = await runHotLoad();
          return `本轮完成 ${hotResult.value.completed}/${hotResult.value.total}，热点读到 ${hotResult.value.hotQuantity} 件。`;
        }
        if (index === 1) {
          const result = guidedData.value.hotResult;
          requireResult(
            result && result.hotQuantity === result.hotCompleted,
            "热点购物车实读数量与成功确认请求数不符",
          );
          return "热点购物车实读数量与成功确认的热点写入数一致。";
        }
        const result = guidedData.value.hotResult;
        requireResult(
          result &&
            Number.isFinite(result.p50) &&
            Number.isFinite(result.p95) &&
            result.p95 >= result.p50,
          "延迟统计结果无效",
        );
        return `本轮吞吐 ${result.throughput.toFixed(1)} req/s，P50 ${result.p50.toFixed(1)} ms，P95 ${result.p95.toFixed(1)} ms。`;
      }

      throw new Error("未知引导实验");
    }

    async function runGuidedStep() {
      if (busy.value || !currentStep.value) return;
      const index = stepIndex.value;
      const lab = selectedLab.value;
      busy.value = true;
      error.value = "";
      try {
        const existing = stepResults.value.find(
          (result) => result.index === index && result.passed,
        );
        if (existing) {
          stepIndex.value += 1;
          say(`第 ${index + 1} 步此前已核对通过，继续下一步。`);
          return;
        }
        const detail = await guidedStep(lab.id, index);
        stepResults.value = [
          ...stepResults.value.filter((result) => result.index !== index),
          { index, passed: true, detail, at: new Date().toLocaleTimeString() },
        ];
        stepIndex.value += 1;
        say(`第 ${index + 1} 步核对通过。`);
      } catch (reason) {
        error.value = reason.message;
        stepResults.value = [
          ...stepResults.value.filter((result) => result.index !== index),
          {
            index,
            passed: false,
            detail: reason.message,
            at: new Date().toLocaleTimeString(),
          },
        ];
      } finally {
        await refresh(true);
        busy.value = false;
      }
    }

    function previousStep() {
      if (stepIndex.value > 0) stepIndex.value -= 1;
    }

    async function exportExperiment() {
      const experiment = selectedLab.value;
      const benchmark = experiment.id === "hot" ? hotResult.value : null;
      const cartId = benchmark?.cartId ?? status.value.cart_id;
      const snapshot = await api(`/api/status?cart_id=${encodeURIComponent(cartId)}`);
      const attempts = await api("/api/operations");
      const record = {
        exported_at: new Date().toISOString(),
        cart_id: snapshot.cart_id,
        experiment: {
          id: experiment.id,
          title: experiment.title,
        },
        prediction: experiment.prediction,
        ...(benchmark ? { benchmark } : {}),
        step_results: stepResults.value,
        final_status: snapshot,
        client_attempts: attempts.attempts.filter(
          (attempt) => attempt.cart_id === snapshot.cart_id,
        ),
      };
      const blob = new Blob([JSON.stringify(record, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `cartmerge-${experiment.id}-${snapshot.cart_id}.json`;
      link.click();
      URL.revokeObjectURL(url);
      say("本轮购物车状态、步骤判定和客户端请求时间线已导出。");
    }

    async function reorderDemo() {
      const freshCart = await api("/api/experiment/new", { seed: false });
      status.value = { ...status.value, cart_id: freshCart.cart_id };
      await api("/api/network", { delay_ms: 10000, reorder: true });
      const added = await api("/api/operation", {
        node: "A",
        cart_id: freshCart.cart_id,
        request_id: crypto.randomUUID(),
        operation: { kind: "add", sku: "banana", added_by: "手机端" },
      });
      const banana = added.cart.items.find((item) => item.sku === "banana");
      if (!banana) throw new Error("加购后没有读到香蕉实例");
      await api("/api/operation", {
        node: "A",
        cart_id: freshCart.cart_id,
        request_id: crypto.randomUUID(),
        operation: {
          kind: "remove",
          sku: "banana",
          observed: [banana.tags[0]],
        },
      });
      say(
        "已排入添加与删除状态。删除消息应先于旧添加快照到达，可在消息队列查看。",
      );
    }

    async function act(key) {
      return run(async () => {
        if (key === "reset") return reset();
        if (key === "isolate")
          return setNetwork(
            { isolate: "A" },
            "A 已与其他副本隔离，本地仍可写。",
          );
        if (key === "heal")
          return setNetwork({ heal: true }, "链路已恢复，已触发副本补同步。");
        if (key === "copies")
          return setNetwork({ copies: 3 }, "后续状态消息将重复投递三份。");
        if (key === "reorder")
          return setNetwork(
            { delay_ms: 10000, reorder: true },
            "已设置 10 秒延迟与乱序实验。",
          );
        if (key === "stopA") {
          await api("/api/node", { node: "A", action: "stop" });
          say("A 已停止，B 和 C 可继续服务。");
          return;
        }
        if (key === "startA") {
          await api("/api/node", { node: "A", action: "start" });
          say("A 已重启，正在恢复并补同步。");
          return;
        }
        if (key === "clock") {
          await api("/api/fault/clock", { node: "A", offset: -60 });
          say("A 的实验时钟已回拨 60 秒。");
          return;
        }
        if (key === "clockReset") {
          await api("/api/fault/clock", { node: "A", offset: 0 });
          say("A 的实验时钟已恢复。");
          return;
        }
        if (key === "loseReply") return loseNextReply();
        if (key === "retry") return retryLost();
        if (key === "cas") return casRace();
        if (key === "migrationStart") return migrationStart();
        if (key === "migrationStep") return migrationStep();
        if (key === "migrationCommit") return migrationCommit();
        if (key === "hot") return runHotLoad();
        if (key === "reorder-demo") return reorderDemo();
        if (key.startsWith("deliver:")) {
          await api("/api/dispatch/packet", {
            id: Number(key.split(":")[1]),
            action: "deliver",
          });
          say("所选消息已投递。");
          return;
        }
        if (key.startsWith("drop:")) {
          await api("/api/dispatch/packet", {
            id: Number(key.split(":")[1]),
            action: "drop",
          });
          say("所选消息已丢弃。");
          return;
        }
        if (key.startsWith("node-stop:") || key.startsWith("node-start:")) {
          const [operation, node] = key.split(":");
          await api("/api/node", {
            node,
            action: operation === "node-stop" ? "stop" : "start",
            joining: node === "D",
          });
          say(
            `副本 ${node} ${operation === "node-stop" ? "已停止" : "已启动"}。`,
          );
          return;
        }
        throw new Error("未知实验操作");
      });
    }

    onMounted(() => {
      refresh();
      timer = window.setInterval(refresh, 1000);
    });
    onUnmounted(() => window.clearInterval(timer));

    return {
      pageTitles,
      clients,
      formatTime,
      onlineCount,
      catalog,
      labs,
      status,
      dispatch,
      operations,
      activeTab,
      selectedLab,
      currentStep,
      stepIndex,
      stepResults,
      phones,
      busy,
      notice,
      error,
      hotRequests,
      hotWorkers,
      hotResult,
      migration,
      nodeState,
      cartFor,
      quantity,
      membersFor,
      add,
      remove,
      reset,
      setNetwork,
      act,
      selectLab,
      runGuidedStep,
      previousStep,
      restartSelectedLab,
      exportExperiment,
      run,
    };
  },
  template,
}).mount("#app");
