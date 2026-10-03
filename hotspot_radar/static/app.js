const state = {
  candidates: [],
  outbox: [],
  filter: "",
  selectedId: "",
  status: null,
  walletGroupView: "active",
  openWalletGroups: new Set(),
  walletGroupsFingerprint: "",
  platformChanging: false,
};

const launchPlatformLabels = {
  flap: "Flap",
  noxa: "NOXA",
};

const reasonLabels = {
  pons_trusted_deployer: "Pons \u53ef\u4fe1\u6765\u6e90\u94b1\u5305",
  pons_initial_buy_gte_threshold: "Pons \u521d\u59cb\u4e70\u5165\u5927\u4e8e\u7b49\u4e8e 0.5 ETH",
  bankr_reply: "Bankr \u90e8\u7f72\u56de\u590d",
  meme_account: "\u56fa\u5b9a Meme \u7d20\u6750\u8d26\u53f7",
  meme_rule_fixed_account: "\u56fa\u5b9a Meme \u8d26\u53f7",
  meme_rule_animal_media: "\u52a8\u7269\u7d20\u6750\u89c4\u5219",
  meme_rule_animal_cat_media: "\u732b\u7d20\u6750\u8865\u5145\u89c4\u5219",
  meme_rule_explicit_meme: "\u660e\u786e Meme \u89c4\u5219",
  meme_rule_reaction_media: "\u53cd\u5e94\u56fe/GIF \u89c4\u5219",
  meme_rule_named_object: "\u5177\u540d\u4e3b\u4f53\u89c4\u5219",
  meme_rule_viral_media: "\u75c5\u6bd2\u4f20\u64ad\u7d20\u6750\u89c4\u5219",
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
  meme_discovery: "Meme \u5b9e\u65f6\u53d1\u73b0",
  cat_fast_lane: "猫快速通道",
  engagement_burst: "互动增长",
  x_trending: "X 趋势",
  portal_copy_8888: "Portal 8888 原样复制",
};

const channelLabels = {
  pons_copy: "Pons \u53d1\u5c04\u642c\u8fd0",
  bankr_reply: "Bankr \u56de\u590d",
  meme_account: "\u56fa\u5b9a Meme \u8d26\u53f7",
  priority_account: "核心账号",
  key_account: "重点账号",
  narrative_scout: "叙事账号",
  ecosystem: "生态账号",
  ecosystem_discovery: "生态关键词",
  bankr_command: "发币口令",
  bankr_reference_noise: "Bankr 旧对话",
  cat_discovery: "猫素材",
  meme_discovery: "Meme \u53d1\u73b0",
  discovery: "发现",
  portal_copy: "Flap Portal 8888",
};

const stateLabels = {
  signal: "\u53ea\u8bfb\u4fe1\u53f7",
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
  bankr_token_identity_unresolved: "Bankr 回复带 CA，但链上和原始口令都没有解析出币名",
  bankr_missing_token_identity: "Bankr 带图请求没有明确名称或 Ticker",
  token_metadata_unavailable: "CA 暂时无法读取代币元数据",
  no_resolved_token_identity: "识别到 Meme 素材，但没有可确认的币名",
  non_x_source: "不是 X 帖子",
  bankr_reference_noise: "仅命中引用中的旧 Bankr 指令",
  existing_contract_promoted: "帖子已经带合约地址",
  news_mint_or_launchpad_noise: "行情、Mint 或发射台广告",
  no_concrete_meme_object: "没有可落地的 meme 主体",
  ordinary_real_world_photo: "普通真人或现实摄影，不作为 Meme 图片",
  outside_cat_fast_lane: "没有明确的 Meme 主体",
  existing_launch_command: "\u522b\u4eba\u5df2\u7ecf\u63d0\u4ea4\u7684\u53d1\u5e01\u547d\u4ee4",
  existing_token_promoted: "\u5df2\u6709\u4ee3\u5e01\u6216\u884c\u60c5\u63a8\u5e7f",
  news_or_report_noise: "\u65b0\u95fb\u6216\u62a5\u9053\u578b\u5185\u5bb9",
  product_or_program_noise: "\u4ea7\u54c1\u3001\u8282\u76ee\u6216\u6e38\u620f\u516c\u544a",
};

const treatmentLabels = {
  bankr_source_first: "Bankr \u7b2c\u4e00\u7248",
  bankr_source_alternate_visual: "Bankr \u7b2c\u4e8c\u7248\u5f02\u56fe",
  literal_fast_path: "原始语义",
  same_name_alternate_visual: "同名异图",
  alternate_name_and_visual: "异名异图",
  second_wave_alternate_visual: "第二波异图",
  continued_heat_alternate_visual: "持续热度异图",
  portal_exact_cid_copy: "原名称/符号/CID 单版",
};

const policyLabels = {
  bankr_two: "Bankr \u4e24\u94b1\u5305\u4e24\u7248",
  reference_wallet_fanout: "参考钱包群扇出",
  single_canonical_release: "同一原帖只保留一个版本",
  heat_gated_followups: "热度门控后续版本",
  robinhood_or_launchpad_three: "\u751f\u6001\u76f8\u5173\u56fa\u5b9a\u4e09\u7248",
  cat_two_plus_heat_third: "\u732b Meme \u4e24\u7248 + \u70ed\u5ea6\u7b2c\u4e09\u7248",
  meme_heat_gated_followups: "\u666e\u901a Meme \u6309\u70ed\u5ea6\u8ffd\u52a0",
  portal_8888_exact_single: "8888 原样单钱包单版",
  pons_exact_single: "Pons \u539f\u6837\u5355\u94b1\u5305\u5355\u7248",
};

const categoryLabels = {
  pons_copy: "PONS COPY",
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
  limit_reached: "已达 50",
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

function compactDuration(value) {
  const seconds = Math.max(0, Math.floor(Number(value) || 0));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (hours) return `${hours}时${minutes}分`;
  if (minutes) return `${minutes}分`;
  return `${seconds}秒`;
}

function shortAddress(value) {
  if (!value || value.length < 14) return value || "-";
  return `${value.slice(0, 8)}…${value.slice(-6)}`;
}

function walletGroupSequence(group) {
  const match = String(group.group_id || "").match(/(\d+)$/);
  return match ? Number(match[1]) : 0;
}

function walletGroupBuckets(groups, activeGroupId) {
  const buckets = { active: [], standby: [], history: [] };
  groups.forEach((group) => {
    if (group.group_id === activeGroupId || group.state === "active") {
      buckets.active.push(group);
    } else if (group.state === "standby") {
      buckets.standby.push(group);
    } else {
      buckets.history.push(group);
    }
  });
  buckets.standby.sort((left, right) => walletGroupSequence(right) - walletGroupSequence(left));
  buckets.history.sort((left, right) => walletGroupSequence(right) - walletGroupSequence(left));
  return buckets;
}

function renderWalletSummary(lifecycle, buckets) {
  const active = buckets.active[0] || null;
  const wallets = active ? (active.wallets || []) : [];
  const available = wallets.filter((wallet) => wallet.status === "available").length;
  const pending = wallets.reduce((total, wallet) => total + Number(wallet.pending_launches || 0), 0);

  el("wallet-summary-group").textContent = active ? active.group_id : "-";
  el("wallet-summary-balance").textContent = active
    ? `${active.total_balance_eth || "0.00000000"} ETH`
    : "0 ETH";
  el("wallet-summary-progress").textContent = active
    ? `${Number(active.confirmed_launches || 0) + pending} / ${active.launch_capacity || 0}`
    : "0 / 0";
  el("wallet-summary-available").textContent = `${available} / ${wallets.length}`;

  ["active", "standby", "history"].forEach((view) => {
    el(`wallet-view-${view}-count`).textContent = String(buckets[view].length);
  });
  document.querySelectorAll("[data-wallet-view]").forEach((tab) => {
    const selected = tab.dataset.walletView === state.walletGroupView;
    tab.classList.toggle("active", selected);
    tab.setAttribute("aria-selected", selected ? "true" : "false");
  });
}

function createSweepButton(group, lifecycle) {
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
  return sweep;
}

function createBalanceRefreshButton(group) {
  const refresh = node("button", "balance-refresh group-balance-refresh", "↻");
  refresh.type = "button";
  refresh.disabled = Boolean(group.balance_refresh_pending);
  refresh.title = group.balance_refresh_pending
    ? `${group.group_id} 余额刷新中`
    : `刷新 ${group.group_id} 余额`;
  refresh.setAttribute("aria-label", refresh.title);
  refresh.addEventListener("click", async () => {
    refresh.disabled = true;
    try {
      const response = await fetch(`/api/wallet-groups/${group.group_id}/refresh`, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || payload.accepted !== true) {
        throw new Error(payload.error || "余额刷新未接受");
      }
      showToast(`${group.group_id} 余额刷新已提交`);
      state.walletGroupsFingerprint = "";
      await load();
    } catch (error) {
      showToast(error instanceof Error ? error.message : "余额刷新失败");
      state.walletGroupsFingerprint = "";
      await load();
    }
  });
  return refresh;
}

function walletGroupIdentity(group, compact = false) {
  const identity = node("div", "wallet-group-identity");
  const title = node("h3", "", `${group.group_id} · ${walletGroupLabels[group.state] || group.state}`);
  const wallets = group.wallets || [];
  const available = wallets.filter((wallet) => wallet.status === "available").length;
  const summaryParts = [
    `${group.total_balance_eth || "0.00000000"} ETH`,
    `${group.confirmed_launches || 0}/${group.launch_capacity || 0} 已确认`,
  ];
  if (!compact) summaryParts.push(`${available}/${wallets.length} 可用`);
  if (group.balance_refresh_pending) {
    summaryParts.push("余额刷新中");
  } else if (group.balance_refresh_error) {
    summaryParts.push("余额刷新失败");
    identity.title = group.balance_refresh_error;
  } else if (group.balance_checked_at) {
    summaryParts.push(`余额 ${relativeTime(Number(group.balance_checked_at))}前`);
  }
  if (group.state === "active" && group.force_rotate_at) {
    summaryParts.push(
      group.force_rotation_due
        ? "已到强制换组时间"
        : `强制换组剩余 ${compactDuration(group.force_rotate_remaining_seconds)}`,
    );
  }
  identity.append(title, node("p", "", summaryParts.join(" · ")));
  return identity;
}

function walletTable(group) {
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
    row.append(node("span", "wallet-progress", `${wallet.confirmed_launches || 0} + ${wallet.pending_launches || 0} / ${wallet.launch_limit || 50}`));
    row.append(node("span", `wallet-status wallet-status-${wallet.status}`, walletStatusLabels[wallet.status] || wallet.status));
    table.append(row);
  });
  return table;
}

function walletOperation(lifecycle) {
  const operation = lifecycle.operation || {};
  if (!operation.status || operation.status === "idle") return null;
  const text = operation.status === "running"
    ? `${operation.group_id || "钱包组"} 资金任务执行中`
    : (operation.status === "failed"
      ? `资金任务失败：${operation.error || "未知错误"}`
      : `资金任务完成 · ${operation.transactions || 0} 笔交易`);
  return node("p", `wallet-operation wallet-operation-${operation.status}`, text);
}

function walletGroupsFingerprint(lifecycle, visibleGroups) {
  const operation = lifecycle.operation || {};
  return JSON.stringify({
    view: state.walletGroupView,
    inventory: (lifecycle.groups || []).map((group) => [group.group_id, group.state]),
    operation: {
      status: operation.status || "idle",
      group_id: operation.group_id || "",
      error: operation.error || "",
      transactions: Number(operation.transactions || 0),
    },
    groups: visibleGroups.map((group) => ({
      group_id: group.group_id,
      state: group.state,
      total_balance_eth: group.total_balance_eth,
      confirmed_launches: group.confirmed_launches,
      launch_capacity: group.launch_capacity,
      rotation_state: group.rotation_state || "",
      rotation_error: group.rotation_error || "",
      sweep_enabled: Boolean(group.sweep_enabled),
      sweep_disabled_reason: group.sweep_disabled_reason || "",
      balance_checked_at: Number(group.balance_checked_at || 0),
      balance_refresh_error: group.balance_refresh_error || "",
      balance_refresh_pending: Boolean(group.balance_refresh_pending),
      force_rotation_due: Boolean(group.force_rotation_due),
      force_rotate_remaining_minute: Math.floor(
        Number(group.force_rotate_remaining_seconds || 0) / 60,
      ),
      wallets: (group.wallets || []).map((wallet) => ({
        position: wallet.position,
        address: wallet.address,
        balance_eth: wallet.balance_eth,
        confirmed_launches: wallet.confirmed_launches,
        pending_launches: wallet.pending_launches,
        launch_limit: wallet.launch_limit,
        status: wallet.status,
      })),
    })),
  });
}

function renderWalletGroups() {
  const runtime = state.status && state.status.runtime ? state.status.runtime : {};
  const lifecycle = runtime.wallet_groups || {};
  const container = el("wallet-groups");

  const refreshedAt = Number(lifecycle.last_balance_refresh_at || 0);
  const balanceStatus = el("wallet-balance-status");
  balanceStatus.textContent = lifecycle.last_balance_error
    ? `当前组余额读取失败：${lifecycle.last_balance_error}`
    : (refreshedAt
      ? `当前组每 ${lifecycle.balance_refresh_seconds || 30} 秒自动刷新 · ${relativeTime(refreshedAt)}前`
      : "等待当前钱包组余额");
  balanceStatus.classList.toggle("error", Boolean(lifecycle.last_balance_error));

  const groups = lifecycle.groups || [];
  const buckets = walletGroupBuckets(groups, lifecycle.active_group_id || "");
  renderWalletSummary(lifecycle, buckets);
  const visibleGroups = buckets[state.walletGroupView] || [];
  const fingerprint = walletGroupsFingerprint(lifecycle, visibleGroups);
  if (fingerprint === state.walletGroupsFingerprint) return;
  state.walletGroupsFingerprint = fingerprint;
  container.replaceChildren();
  if (!groups.length) {
    container.append(node("p", "wallet-empty", "尚未导入钱包组。"));
    return;
  }

  const operation = walletOperation(lifecycle);
  if (operation) container.append(operation);

  if (!visibleGroups.length) {
    const labels = { active: "当前钱包组", standby: "待命钱包组", history: "历史钱包组" };
    container.append(node("p", "wallet-empty", `暂无${labels[state.walletGroupView] || "钱包组"}。`));
    return;
  }

  visibleGroups.forEach((group) => {
    if (state.walletGroupView === "history") {
      const details = node("details", "wallet-group wallet-group-retired wallet-group-history");
      details.open = state.openWalletGroups.has(group.group_id);
      details.addEventListener("toggle", () => {
        if (details.open) {
          state.openWalletGroups.add(group.group_id);
        } else {
          state.openWalletGroups.delete(group.group_id);
        }
      });
      const summary = node("summary", "wallet-history-summary");
      summary.append(walletGroupIdentity(group, true), node("span", "wallet-history-toggle", "查看明细"));
      const actions = node("div", "wallet-group-actions wallet-history-actions");
      if (group.rotation_state) {
        const rotation = node("span", `rotation-state rotation-${group.rotation_state}`, group.rotation_state);
        rotation.title = group.rotation_error || group.rotation_state;
        actions.append(rotation);
      }
      actions.append(createBalanceRefreshButton(group));
      actions.append(createSweepButton(group, lifecycle));
      details.append(summary, actions, walletTable(group));
      container.append(details);
      return;
    }

    const block = node("section", `wallet-group wallet-group-${group.state || "standby"}`);
    const heading = node("div", "wallet-group-summary");
    const actions = node("div", "wallet-group-actions");
    if (group.rotation_state) {
      const rotation = node("span", `rotation-state rotation-${group.rotation_state}`, group.rotation_state);
      rotation.title = group.rotation_error || group.rotation_state;
      actions.append(rotation);
    }
    actions.append(createBalanceRefreshButton(group));
    actions.append(createSweepButton(group, lifecycle));
    heading.append(walletGroupIdentity(group), actions);
    block.append(heading, walletTable(group));
    container.append(block);
  });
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

function showMediaUnavailable(media, candidate, label = "源图暂不可用") {
  media.classList.add("media-preview-unavailable");
  if (candidate.media_error) media.title = candidate.media_error;
  media.replaceChildren(
    node("strong", "media-fallback-symbol", `$${candidate.suggested_symbol || "-"}`),
    node("span", "media-fallback-label", label),
  );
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
  if (candidate.selected_image_url || dynamicMedia || candidate.source_media_url) {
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
      video.addEventListener("error", () => showMediaUnavailable(media, candidate));
      media.append(video);
    } else if (candidate.selected_image_url) {
      const image = node("img");
      image.src = candidate.selected_image_url;
      image.alt = candidate.suggested_name || "帖子素材";
      image.loading = "lazy";
      image.addEventListener("error", () => showMediaUnavailable(media, candidate));
      media.append(image);
    } else {
      showMediaUnavailable(media, candidate);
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
    item.append(
      copy,
      node(
        "code",
        "",
        job
          ? `${launchPlatformLabels[job.launch_platform || "flap"] || job.launch_platform} · ${job.wallet_slot}`
          : "未分配",
      ),
    );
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
  const launchPlatform = publisher.launch_platform || "flap";
  const launchPlatformLabel = launchPlatformLabels[launchPlatform] || launchPlatform;

  el("metric-mode").textContent = master.enabled
    ? `链上运行 · ${launchPlatformLabel}`
    : (publisher.mode === "portal" ? `链上待机 · ${launchPlatformLabel}` : "未就绪");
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
  document.querySelectorAll("[data-launch-platform]").forEach((option) => {
    const active = option.dataset.launchPlatform === launchPlatform;
    option.classList.toggle("active", active);
    option.setAttribute("aria-pressed", active ? "true" : "false");
    option.disabled = state.platformChanging || publisher.enabled !== true;
  });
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

async function setLaunchPlatform(platform) {
  const response = await fetch("/api/launch-platform", {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ platform }),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || payload.ok !== true) {
    throw new Error(payload.error || "发射平台切换失败");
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

document.querySelectorAll("[data-wallet-view]").forEach((tab) => {
  tab.addEventListener("click", () => {
    state.walletGroupView = tab.dataset.walletView || "active";
    renderWalletGroups();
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

document.querySelectorAll("[data-launch-platform]").forEach((option) => {
  option.addEventListener("click", async () => {
    const publisher = state.status?.runtime?.publisher || {};
    const platform = option.dataset.launchPlatform || "";
    if (!platform || platform === publisher.launch_platform) return;
    state.platformChanging = true;
    renderMetrics();
    try {
      const payload = await setLaunchPlatform(platform);
      showToast(`发射台已切换为 ${launchPlatformLabels[payload.launch_platform] || payload.launch_platform}`);
      await load();
    } catch (error) {
      showToast(error instanceof Error ? error.message : "发射平台切换失败");
      await load();
    } finally {
      state.platformChanging = false;
      renderMetrics();
    }
  });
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
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || payload.accepted !== true) {
      throw new Error(payload.error || "当前钱包组余额刷新未接受");
    }
    showToast("当前钱包组余额刷新已提交");
    window.setTimeout(load, 700);
  } catch (error) {
    showToast(error instanceof Error ? error.message : "余额刷新失败");
  } finally {
    button.disabled = false;
  }
});

load();
window.setInterval(load, 2000);
