const state = {
  candidates: [],
  outbox: [],
  filter: "",
  selectedId: "",
  status: null,
};

const reasonLabels = {
  bankr_reply: "Bankr \u90e8\u7f72\u56de\u590d",
  new_post: "新帖",
  watched_repost: "重点账号转帖",
  fast_account: "核心账号",
  priority_account: "核心账号",
  key_account: "重点账号",
  narrative_scout: "叙事账号",
  ecosystem_source: "生态账号",
  ecosystem_discovery: "生态关键词发现",
  bankr_command: "发币口令",
  bankr_reference_noise: "Bankr 旧对话",
  cat_discovery: "猫素材发现",
  meme_discovery: "Meme 实时发现",
  cat_fast_lane: "猫快速通道",
  engagement_burst: "互动增长",
  x_trending: "X 趋势",
  portal_copy_8888: "Portal 8888 原样复制",
};

const channelLabels = {
  bankr_reply: "Bankr \u56de\u590d",
  priority_account: "核心账号",
  key_account: "重点账号",
  narrative_scout: "叙事账号",
  ecosystem: "生态账号",
  ecosystem_discovery: "生态关键词",
  bankr_command: "发币口令",
  bankr_reference_noise: "Bankr 旧对话",
  cat_discovery: "猫素材",
  meme_discovery: "Meme 发现",
  discovery: "发现",
  portal_copy: "Flap Portal 8888",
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
  bankr_not_media_request_or_named_ca_reply: "Bankr \u5e16\u5b50\u4e0d\u662f\u5e26\u56fe\u8bf7\u6c42\uff0c\u4e5f\u6ca1\u6709\u540d\u79f0 + CA",
  non_x_source: "不是 X 帖子",
  bankr_reference_noise: "仅命中引用中的旧 Bankr 指令",
  existing_contract_promoted: "帖子已经带合约地址",
  news_mint_or_launchpad_noise: "行情、Mint 或发射台广告",
  no_concrete_meme_object: "没有可落地的 meme 主体",
  outside_cat_fast_lane: "没有明确的 Meme 主体",
  existing_launch_command: "\u522b\u4eba\u5df2\u7ecf\u63d0\u4ea4\u7684\u53d1\u5e01\u547d\u4ee4",
  existing_token_promoted: "\u5df2\u6709\u4ee3\u5e01\u6216\u884c\u60c5\u63a8\u5e7f",
  news_or_report_noise: "\u65b0\u95fb\u6216\u62a5\u9053\u578b\u5185\u5bb9",
  product_or_program_noise: "\u4ea7\u54c1\u3001\u8282\u76ee\u6216\u6e38\u620f\u516c\u544a",
};

const treatmentLabels = {
  bankr_single_source: "Bankr \u5355\u7248",
  literal_fast_path: "原始语义",
  same_name_alternate_visual: "同名异图",
  alternate_name_and_visual: "异名异图",
  second_wave_alternate_visual: "第二波异图",
  continued_heat_alternate_visual: "持续热度异图",
  portal_exact_cid_copy: "原名称/符号/CID 单版",
};

const policyLabels = {
  bankr_single: "Bankr \u5355\u94b1\u5305\u5355\u7248",
  reference_wallet_fanout: "参考钱包群扇出",
  single_canonical_release: "同一原帖只保留一个版本",
  heat_gated_followups: "热度门控后续版本",
  robinhood_or_launchpad_three: "\u751f\u6001\u76f8\u5173\u56fa\u5b9a\u4e09\u7248",
  cat_two_plus_heat_third: "\u732b Meme \u4e24\u7248 + \u70ed\u5ea6\u7b2c\u4e09\u7248",
  meme_heat_gated_followups: "\u666e\u901a Meme \u6309\u70ed\u5ea6\u8ffd\u52a0",
  portal_8888_exact_single: "8888 原样单钱包单版",
};

const categoryLabels = {
  cat: "CAT",
  animal: "ANIMAL",
  portal_copy: "8888 COPY",
  general: "GENERAL",
};

const walletGroupLabels = {
  active: "当前组",
  standby: "待命组",
  retired: "已退役",
};

const walletStatusLabels = {
  available: "可用",
  underfunded: "Gas 不足",
  limit_reached: "已达 40",
  standby: "待命",
  retired: "已退役",
  disabled: "已停用",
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

function shortAddress(value) {
  if (!value || value.length < 14) return value || "-";
  return `${value.slice(0, 8)}…${value.slice(-6)}`;
}

function renderWalletGroups() {
  const runtime = state.status && state.status.runtime ? state.status.runtime : {};
  const lifecycle = runtime.wallet_groups || {};
  const container = el("wallet-groups");
  container.replaceChildren();

  const refreshedAt = Number(lifecycle.last_balance_refresh_at || 0);
  const balanceStatus = el("wallet-balance-status");
  balanceStatus.textContent = lifecycle.last_balance_error
    ? `余额读取失败：${lifecycle.last_balance_error}`
    : (refreshedAt
      ? `公共 RPC 每 ${lifecycle.balance_refresh_seconds || 30} 秒刷新 · ${relativeTime(refreshedAt)}前`
      : "等待公共 RPC 余额");
  balanceStatus.classList.toggle("error", Boolean(lifecycle.last_balance_error));

  const groups = lifecycle.groups || [];
  if (!groups.length) {
    container.append(node("p", "wallet-empty", "尚未导入钱包组。"));
    return;
  }

  groups.forEach((group) => {
    const block = node("section", `wallet-group wallet-group-${group.state || "standby"}`);
    const heading = node("div", "wallet-group-summary");
    const identity = node("div", "wallet-group-identity");
    const title = node("h3", "", `${group.group_id} · ${walletGroupLabels[group.state] || group.state}`);
    const summary = node(
      "p",
      "",
      `${group.total_balance_eth || "0.00000000"} ETH · ${group.confirmed_launches || 0}/${group.launch_capacity || 0} 已确认`,
    );
    identity.append(title, summary);

    const actions = node("div", "wallet-group-actions");
    if (group.rotation_state) {
      const rotation = node("span", `rotation-state rotation-${group.rotation_state}`, group.rotation_state);
      rotation.title = group.rotation_error || group.rotation_state;
      actions.append(rotation);
    }
    const sweep = node("button", "sweep-button", "归集至中转");
    sweep.type = "button";
    sweep.disabled = !group.sweep_enabled;
    sweep.title = group.sweep_disabled_reason || "将本组可用余额归集到中转钱包";
    sweep.addEventListener("click", async () => {
      const destination = lifecycle.transit_address || "未配置";
      const approved = window.confirm(
        `确认将 ${group.group_id} 的可用 ETH 归集到 ${destination}？`,
      );
      if (!approved) return;
      sweep.disabled = true;
      sweep.textContent = "已提交";
      try {
        const response = await fetch(`/api/wallet-groups/${group.group_id}/sweep`, {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok || payload.accepted !== true) {
          throw new Error(payload.error || "归集任务未接受");
        }
        showToast(`${group.group_id} 已开始归集`);
        await load();
      } catch (error) {
        showToast(error instanceof Error ? error.message : "归集失败");
        await load();
      }
    });
    actions.append(sweep);
    heading.append(identity, actions);
    block.append(heading);

    const table = node("div", "wallet-table");
    const tableHead = node("div", "wallet-row wallet-row-head");
    ["序号", "钱包", "余额", "发币进度", "状态"].forEach((label) => tableHead.append(node("span", "", label)));
    table.append(tableHead);
    (group.wallets || []).forEach((wallet) => {
      const row = node("div", "wallet-row");
      row.append(node("span", "wallet-position", String(wallet.position || "-")));
      const address = node("code", "wallet-address", shortAddress(wallet.address));
      address.title = wallet.address || "";
      row.append(address);
      row.append(node("strong", "wallet-balance", `${wallet.balance_eth || "0.00000000"} ETH`));
      row.append(node("span", "wallet-progress", `${wallet.confirmed_launches || 0} + ${wallet.pending_launches || 0} / ${wallet.launch_limit || 40}`));
      row.append(node("span", `wallet-status wallet-status-${wallet.status}`, walletStatusLabels[wallet.status] || wallet.status));
      table.append(row);
    });
    block.append(table);
    container.append(block);
  });

  const operation = lifecycle.operation || {};
  if (operation.status && operation.status !== "idle") {
    const text = operation.status === "running"
      ? `${operation.group_id || "钱包组"} 资金任务执行中`
      : (operation.status === "failed"
        ? `资金任务失败：${operation.error || "未知错误"}`
        : `资金任务完成 · ${operation.transactions || 0} 笔交易`);
    container.append(node("p", `wallet-operation wallet-operation-${operation.status}`, text));
  }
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
    row.append(node("span", `category category-${candidate.category}`, categoryLabels[candidate.category] || "GENERAL"));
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

  const dynamicMedia = ["animated_gif", "video"].includes(candidate.selected_media_type)
    && candidate.selected_media_url;
  if (candidate.selected_image_url || dynamicMedia) {
    const media = node("div", "media-preview");
    if (dynamicMedia) {
      const video = node("video");
      video.src = candidate.selected_media_url;
      video.poster = candidate.selected_image_url || "";
      video.autoplay = true;
      video.loop = true;
      video.muted = true;
      video.playsInline = true;
      video.preload = "metadata";
      media.append(video);
    } else {
      const image = node("img");
      image.src = candidate.selected_image_url;
      image.alt = candidate.suggested_name || "帖子素材";
      image.loading = "lazy";
      media.append(image);
    }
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
    const policySection = section("版本策略");
    policySection.append(
      node(
        "strong",
        "policy-result",
        policyLabels[policy.profile] || policy.profile,
      ),
    );
    detail.append(policySection);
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
        `第${variant.wave || 1}波 · +${variant.delay_seconds || 0}秒 · $${variant.symbol} · ${treatmentLabels[variant.treatment] || variant.treatment}${variant.heat_gate ? " · 待热度确认" : ""}`,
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
  const portalCopy = runtime.portal_copy || {};

  el("metric-mode").textContent = master.enabled
    ? "链上运行"
    : (publisher.mode === "portal" ? "链上待机" : "未就绪");
  el("metric-wallets").textContent = `${wallets.available || 0} / ${wallets.enabled || 0}`;
  el("metric-cats").textContent = String(state.candidates.filter((item) => item.auto_action === "launch").length);
  el("metric-jobs").textContent = String(state.outbox.length);
  el("metric-lag").textContent = Number.isFinite(stream.last_delivery_lag_seconds)
    ? `${stream.last_delivery_lag_seconds}s`
    : "-";

  const connection = el("connection");
  connection.className = master.enabled && (
    (stream.configured && !stream.connected) || portalCopy.error
  )
    ? "connection error"
    : "connection";
  connection.textContent = !master.enabled
    ? "系统已停止"
    : (stream.configured
      ? (stream.connected
        ? (portalCopy.enabled && portalCopy.thread_alive
          ? "X 实时流已连接 · 8888 监听中"
          : "X 实时流已连接")
        : "X 实时流重连中")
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

async function setAutomation(action) {
  const expectedEnabled = action === "start";
  const response = await fetch(`/api/automation/${action}`, {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: { Accept: "application/json" },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || payload.ok !== true) {
    throw new Error(payload.error || "切换失败");
  }
  if (Boolean(payload.enabled) !== expectedEnabled) {
    throw new Error("服务端状态没有完成切换");
  }
  return payload;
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
    renderWalletGroups();
    renderRows();
    const selected = state.candidates.find((item) => item.candidate_id === state.selectedId);
    if (selected) {
      renderDetail(selected);
    } else if (state.selectedId) {
      state.selectedId = "";
      el("detail").replaceChildren(node("p", "detail-placeholder", "选择一条记录查看处理结果。"));
    }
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
    await setAutomation(action);
    showToast(action === "start" ? "监听与链上发币已全部启动" : "已全部停止");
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

el("wallet-refresh").addEventListener("click", async () => {
  const button = el("wallet-refresh");
  button.disabled = true;
  try {
    const response = await fetch("/api/wallet-groups/refresh", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) throw new Error("余额刷新未接受");
    showToast("余额刷新已提交");
    window.setTimeout(load, 700);
  } catch (error) {
    showToast(error instanceof Error ? error.message : "余额刷新失败");
  } finally {
    button.disabled = false;
  }
});

load();
window.setInterval(load, 2000);
