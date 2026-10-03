const state = {
  candidates: [],
  outbox: [],
  filter: "",
  selectedId: "",
  status: null,
};

const reasonLabels = {
  new_post: "新帖",
  watched_repost: "监控账号转帖",
  priority_source: "优先来源",
  monitored_source: "监控来源",
  discovery_account: "发现账号",
  discovery_query: "发现规则",
  animal_material: "动物素材",
  engagement_burst: "互动增长",
  x_trending: "X 趋势",
};

const channelLabels = {
  priority: "优先来源",
  monitored: "监控来源",
  discovery_account: "发现账号",
  discovery_query: "发现规则",
  discovery: "发现",
};

const stateLabels = {
  ready: "待执行",
  queued: "已编排",
  ignored: "已忽略",
  published: "已发布",
  failed: "失败",
  approved: "旧版队列",
  rejected: "已拒绝",
};

const skipLabels = {
  non_x_source: "不是 X 帖子",
  empty_post: "帖子没有可用文字或媒体",
  existing_contract_promoted: "帖子已经带合约地址",
  no_launchable_subject: "没有识别到可用素材",
};

const treatmentLabels = {
  original: "原始素材",
  alternate_visual: "同名异图",
};

const policyLabels = {
  fixed_release: "固定发布计划",
};

const el = (id) => document.getElementById(id);

function node(tag, className, text) {
  const value = document.createElement(tag);
  if (className) value.className = className;
  if (text !== undefined) value.textContent = text;
  return value;
}

function relativeTime(timestamp) {
  if (!timestamp) return "-";
  const seconds = Math.max(0, Math.floor(Date.now() / 1000) - timestamp);
  if (seconds < 60) return `${seconds} 秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分`;
  return `${Math.floor(seconds / 3600)} 时`;
}

function stateBadge(value) {
  return node("span", `state state-${value}`, stateLabels[value] || value);
}

function filteredCandidates() {
  if (!state.filter) return state.candidates;
  return state.candidates.filter((candidate) => candidate.state === state.filter);
}

function jobsFor(candidateId) {
  return state.outbox.filter((job) => job.candidate_id === candidateId);
}

function renderRows() {
  const container = el("candidate-rows");
  container.replaceChildren();
  const candidates = filteredCandidates();
  el("empty").hidden = candidates.length > 0;

  candidates.forEach((candidate) => {
    const post = candidate.source_posts[0] || {};
    const row = node("button", "candidate-row");
    row.type = "button";
    row.classList.toggle("selected", candidate.candidate_id === state.selectedId);

    const material = node("span", "candidate-title");
    material.append(
      node("strong", "", candidate.suggested_name || "未命名"),
      node("small", "", `$${candidate.suggested_symbol || "-"}`),
    );
    row.append(material);
    row.append(node("span", `category category-${candidate.category}`, candidate.category === "animal" ? "ANIMAL" : "GENERAL"));
    row.append(node("span", "variant-count", String((candidate.variant_plan || []).length || 0)));
    row.append(node("span", "source", `@${post.author || "unknown"}`));
    const badge = node("span");
    badge.append(stateBadge(candidate.state));
    row.append(badge);
    row.append(node("span", "time", relativeTime(candidate.last_seen_at)));

    row.addEventListener("click", () => {
      state.selectedId = candidate.candidate_id;
      renderRows();
      renderDetail(candidate);
    });
    container.append(row);
  });

  if (!state.selectedId && candidates.length) {
    state.selectedId = candidates[0].candidate_id;
    renderRows();
    renderDetail(candidates[0]);
  }
}

function section(title) {
  const value = node("section", "detail-section");
  value.append(node("h3", "", title));
  return value;
}

function renderDetail(candidate) {
  const detail = el("detail");
  detail.replaceChildren();
  const post = candidate.source_posts[0] || {};

  const heading = node("div", "detail-heading");
  const title = node("div");
  title.append(
    node("h2", "", candidate.suggested_name || "未生成素材"),
    node("p", "detail-symbol", `$${candidate.suggested_symbol || "-"}`),
  );
  heading.append(title, stateBadge(candidate.state));
  detail.append(heading);

  if (candidate.selected_image_url) {
    const media = node("div", "media-preview");
    const image = node("img");
    image.src = candidate.selected_image_url;
    image.alt = candidate.suggested_name || "帖子素材";
    image.loading = "lazy";
    media.append(image);
    detail.append(media);
  }

  const decision = section("处理结果");
  const reasons = node("div", "tags");
  const visibleReasonLabels = new Set();
  (candidate.reasons || []).forEach((reason) => {
    const label = reasonLabels[reason] || reason;
    if (!visibleReasonLabels.has(label)) {
      visibleReasonLabels.add(label);
      reasons.append(node("span", "tag", label));
    }
  });
  decision.append(reasons);
  if (candidate.state === "ignored") {
    decision.append(node("p", "decision-note", skipLabels[candidate.skip_reason] || candidate.skip_reason));
  } else {
    decision.append(node("p", "decision-note", candidate.description || post.text || ""));
  }
  detail.append(decision);

  if (candidate.variant_policy && candidate.auto_action === "launch") {
    const policy = candidate.variant_policy;
    const fanout = section("多钱包编排");
    fanout.append(
      node(
        "p",
        "policy-line",
        policyLabels[policy.profile] || policy.profile,
      ),
      node(
        "strong",
        "policy-result",
        `${policy.wallet_count} 个不同钱包按 ${JSON.stringify(policy.cadence_seconds || [])} 秒发布 · 共 ${(candidate.variant_plan || []).length} 个版本`,
      ),
    );
    detail.append(fanout);
  }

  const variants = section("变体编排");
  const jobs = jobsFor(candidate.candidate_id);
  (candidate.variant_plan || []).forEach((variant) => {
    const item = node("div", "variant-row");
    const copy = node("div");
    copy.append(
      node("strong", "", `${variant.index}. ${variant.name}`),
      node(
        "small",
        "",
        `第${variant.wave || 1}波 · +${variant.delay_seconds || 0}秒 · $${variant.symbol} · ${treatmentLabels[variant.treatment] || variant.treatment}`,
      ),
    );
    const job = jobs.find((value) => value.variant_index === variant.index);
    item.append(copy, node("code", "", job ? job.wallet_slot : "未分配"));
    variants.append(item);
  });
  if (!(candidate.variant_plan || []).length) {
    variants.append(node("p", "decision-note", "该帖子不生成发币变体。"));
  }
  detail.append(variants);

  const source = section("来源帖子");
  const link = node("a", "source-link", `@${post.author || "unknown"}`);
  link.href = post.url || "#";
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.append(node("span", "", post.text || ""));
  source.append(link);
  if (post.referenced_post_id) {
    const reference = node("a", "source-link reference", `引用 @${post.referenced_author || "unknown"}`);
    reference.href = post.referenced_url || "#";
    reference.target = "_blank";
    reference.rel = "noopener noreferrer";
    reference.append(node("span", "", post.referenced_text || ""));
    source.append(reference);
  }
  source.append(node("p", "source-channel", channelLabels[post.source_channel] || post.source_channel || "-"));
  detail.append(source);
}

function renderMetrics() {
  const runtime = state.status && state.status.runtime ? state.status.runtime : {};
  const master = runtime.master || runtime.automation || {};
  const publisher = runtime.publisher || {};
  const wallets = runtime.wallet_pool || {};
  const stream = runtime.x_stream || {};

  el("metric-mode").textContent = master.enabled
    ? (publisher.mode === "portal" ? "链上运行" : "模拟运行")
    : (publisher.mode === "portal" ? "链上待机" : "模拟待机");
  el("metric-wallets").textContent = `${wallets.enabled || 0} / ${wallets.wallets || 0}`;
  el("metric-candidates").textContent = String(state.candidates.filter((item) => item.auto_action === "launch").length);
  el("metric-jobs").textContent = String(state.outbox.length);
  el("metric-lag").textContent = Number.isFinite(stream.last_delivery_lag_seconds)
    ? `${stream.last_delivery_lag_seconds}s`
    : "-";

  const connection = el("connection");
  connection.className = master.enabled && stream.configured && !stream.connected
    ? "connection error"
    : "connection";
  connection.textContent = !master.enabled
    ? "系统已停止"
    : (stream.configured
      ? (stream.connected ? "X 实时流已连接" : "X 实时流重连中")
      : "X 实时流未配置");

  const button = el("automation");
  button.dataset.enabled = master.enabled ? "true" : "false";
  button.className = master.enabled ? "button stop" : "button run";
  button.textContent = master.enabled ? "停止全部" : "启动全部";
  el("runtime-strip").classList.toggle("armed", Boolean(master.enabled));
}

function showToast(message) {
  const toast = el("toast");
  toast.textContent = message;
  toast.hidden = false;
  window.setTimeout(() => { toast.hidden = true; }, 2800);
}

async function load() {
  try {
    const responses = await Promise.all([
      fetch("/api/candidates?limit=300"),
      fetch("/api/status"),
      fetch("/api/outbox"),
    ]);
    if (responses.some((response) => !response.ok)) throw new Error("API unavailable");
    const [candidatePayload, statusPayload, outboxPayload] = await Promise.all(responses.map((response) => response.json()));
    state.candidates = candidatePayload.candidates || [];
    state.status = statusPayload;
    state.outbox = outboxPayload.outbox || [];
    renderMetrics();
    renderRows();
    const selected = state.candidates.find((item) => item.candidate_id === state.selectedId);
    if (selected) renderDetail(selected);
  } catch (error) {
    const connection = el("connection");
    connection.className = "connection error";
    connection.textContent = "服务连接失败";
  }
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((item) => item.classList.toggle("active", item === tab));
    state.filter = tab.dataset.state || "";
    state.selectedId = "";
    el("detail").replaceChildren(node("p", "detail-placeholder", "选择一条记录查看处理结果。"));
    renderRows();
  });
});

el("automation").addEventListener("click", async () => {
  const button = el("automation");
  button.disabled = true;
  const action = button.dataset.enabled === "true" ? "stop" : "start";
  button.textContent = action === "start" ? "启动中..." : "停止中...";
  try {
    const response = await fetch(`/api/master/${action}`, { method: "POST" });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "切换失败");
    showToast(action === "start" ? "系统已启动" : "已全部停止");
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : "切换失败");
    await load();
  } finally {
    button.disabled = false;
  }
});

el("refresh").addEventListener("click", async () => {
  await fetch("/api/refresh", { method: "POST" });
  window.setTimeout(load, 500);
});

load();
window.setInterval(load, 2000);
