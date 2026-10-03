"use strict";

const PORTFOLIO_IDS = [
  "funky-mates",
  "robinhood-seals",
  "hood-doods",
  "robinpops",
];

const UI_LIMITS = Object.freeze({
  gasLimitDefault: 400_000,
  gasLimitMin: 200_000,
  gasLimitMax: 1_000_000,
  gasLimitStep: 10_000,
  gasPriceMultiplierDefault: 2,
  gasPriceMultiplierMin: 1,
  gasPriceMultiplierMax: 10,
});

const STATUS_LABELS = {
  queued: "已排队",
  armed: "已 ARM",
  waiting: "等待开售",
  preparing: "预热 / 校验",
  signed: "已预签",
  broadcasting: "广播中",
  broadcast_unknown: "广播待核对",
  pending: "链上确认中",
  confirmed: "已确认",
  reverted: "已回滚",
  failed: "失败",
  cancelled: "已取消",
};

const state = {
  profiles: new Map(),
  projects: new Map(
    PORTFOLIO_IDS.map((profileId) => [
      profileId,
      {
        selected: new Set(),
        quantity: 1,
        expanded: profileId === "hood-doods",
      },
    ]),
  ),
  walletGroups: [],
  walletRows: [],
  gasLimit: UI_LIMITS.gasLimitDefault,
  gasPriceMultiplier: UI_LIMITS.gasPriceMultiplierDefault,
  mint: {},
  serverPlan: null,
  previewPlan: null,
  orders: [],
  planDirty: true,
  defaultsApplied: false,
  action: "",
  pollInFlight: false,
  confirmationPhrase: "ARM NFTS",
  statusError: "",
  toastTimer: 0,
};

const el = (id) => document.getElementById(id);

function node(tagName, className = "", textValue) {
  const value = document.createElement(tagName);
  if (className) value.className = className;
  if (textValue !== undefined) value.textContent = String(textValue);
  return value;
}

function firstDefined(...values) {
  const match = values.find(
    (value) => value !== undefined && value !== null && value !== "",
  );
  return match === undefined && values.length
    ? values[values.length - 1]
    : match;
}

function asInteger(value, fallback = 0) {
  const parsed = Number.parseInt(String(value ?? ""), 10);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function asBigInt(value) {
  if (typeof value === "bigint") return value;
  const normalized = String(value ?? "").trim();
  if (!/^\d+$/.test(normalized)) return null;
  try {
    return BigInt(normalized);
  } catch (_error) {
    return null;
  }
}

function formatWei(value, maxFraction = 6) {
  const raw = asBigInt(value);
  if (raw === null) return "-";
  const base = 10n ** 18n;
  const whole = raw / base;
  const fraction = String(raw % base)
    .padStart(18, "0")
    .slice(0, maxFraction)
    .replace(/0+$/, "");
  return fraction ? `${whole}.${fraction}` : String(whole);
}

function formatBeijing(value, includeSeconds = true) {
  if (!value) return "-";
  const numeric = typeof value === "number"
    ? value
    : (/^\d+(?:\.\d+)?$/.test(String(value).trim())
      ? Number(value)
      : Number.NaN);
  const normalized = Number.isFinite(numeric) && Math.abs(numeric) < 1_000_000_000_000
    ? numeric * 1000
    : value;
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: includeSeconds ? "2-digit" : undefined,
    hour12: false,
  }).format(date).replace(/\//g, "-");
}

function shortAddress(value) {
  const address = String(value || "").trim();
  return address.length > 16
    ? `${address.slice(0, 8)}…${address.slice(-6)}`
    : (address || "无公开地址");
}

function shortDigest(value) {
  const raw = String(value || "");
  return raw.length > 22 ? `${raw.slice(0, 12)}…${raw.slice(-8)}` : raw;
}

function safeHttpUrl(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  try {
    const url = new URL(raw, window.location.origin);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch (_error) {
    return "";
  }
}

function countdownText(targetSeconds) {
  const seconds = Math.max(0, Math.floor(targetSeconds - Date.now() / 1000));
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = seconds % 60;
  return `${days ? `${days}d ` : ""}${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

function projectState(profileId) {
  if (!state.projects.has(profileId)) {
    state.projects.set(profileId, {
      selected: new Set(),
      quantity: 1,
      expanded: false,
    });
  }
  return state.projects.get(profileId);
}

function sortedProfiles() {
  return Array.from(state.profiles.values()).sort(
    (left, right) => (
      asInteger(left.sale_start) - asInteger(right.sale_start)
      || String(left.profile_id).localeCompare(String(right.profile_id))
    ),
  );
}

function walletSelectable(wallet) {
  return Boolean(
    wallet
    && wallet.enabled !== false
    && /^0x[0-9a-fA-F]{40}$/.test(String(wallet.address || "")),
  );
}

function flattenWalletGroups(value) {
  const groups = Array.isArray(value?.groups) ? value.groups : [];
  const rows = [];
  const seen = new Set();
  groups.forEach((group, groupIndex) => {
    const wallets = Array.isArray(group?.wallets) ? group.wallets : [];
    wallets.forEach((wallet, walletIndex) => {
      const slot = String(wallet?.slot || "").trim();
      if (!slot || seen.has(slot)) return;
      seen.add(slot);
      rows.push({
        ...wallet,
        slot,
        group_id: String(group?.group_id || wallet?.group_id || ""),
        group_state: String(group?.state || ""),
        group_index: groupIndex,
        wallet_index: walletIndex,
      });
    });
  });
  return rows.sort(
    (left, right) => (
      left.group_index - right.group_index
      || left.wallet_index - right.wallet_index
      || left.slot.localeCompare(right.slot)
    ),
  );
}

function activePlan() {
  if (state.planDirty) return null;
  return state.previewPlan || state.serverPlan;
}

function currentDigest() {
  return String(activePlan()?.plan_digest || "");
}

function projectPlan(profileId) {
  const projects = Array.isArray(activePlan()?.projects)
    ? activePlan().projects
    : [];
  return projects.find(
    (plan) => String(plan?.profile?.profile_id || "") === profileId,
  ) || null;
}

function projectWalletMap(profileId) {
  const plan = projectPlan(profileId);
  const wallets = Array.isArray(plan?.wallets) ? plan.wallets : [];
  return new Map(wallets.map((wallet) => [String(wallet.slot), wallet]));
}

function isArmed() {
  return Boolean(state.mint?.armed);
}

function configuredProfiles() {
  return sortedProfiles().filter(
    (profile) => projectState(profile.profile_id).selected.size > 0,
  );
}

function selectedWalletTasks() {
  return configuredProfiles().reduce(
    (total, profile) => (
      total + projectState(profile.profile_id).selected.size
    ),
    0,
  );
}

function selectedQuantity() {
  return configuredProfiles().reduce((total, profile) => {
    const project = projectState(profile.profile_id);
    return total + project.selected.size * project.quantity;
  }, 0);
}

function calculatedCostWei() {
  return configuredProfiles().reduce((total, profile) => {
    const price = asBigInt(profile.price_wei) || 0n;
    const project = projectState(profile.profile_id);
    return total + price * BigInt(project.selected.size * project.quantity);
  }, 0n);
}

function setFeedback(id, message, tone = "") {
  const target = el(id);
  target.textContent = message;
  target.className = `action-feedback${tone ? ` ${tone}` : ""}`;
}

function showToast(message, tone = "") {
  const toast = el("mint-toast");
  window.clearTimeout(state.toastTimer);
  toast.textContent = message;
  toast.className = `mint-toast${tone ? ` ${tone}` : ""}`;
  toast.hidden = false;
  state.toastTimer = window.setTimeout(() => {
    toast.hidden = true;
  }, 3200);
}

function invalidatePlan() {
  state.previewPlan = null;
  state.planDirty = true;
  el("confirmation").value = "";
}

function syncSelectionFromPlan(plan) {
  const projectPlans = Array.isArray(plan?.projects) ? plan.projects : [];
  projectPlans.forEach((item) => {
    const profileId = String(item?.profile?.profile_id || "");
    if (!state.projects.has(profileId)) return;
    const project = projectState(profileId);
    const wallets = Array.isArray(item.wallets) ? item.wallets : [];
    project.selected = new Set(
      wallets.map((wallet) => String(wallet.slot || "")).filter(Boolean),
    );
    project.quantity = Math.max(
      1,
      Math.min(
        asInteger(item?.profile?.max_per_wallet, 1),
        asInteger(item.quantity_per_wallet, project.quantity),
      ),
    );
  });
  state.gasLimit = Math.max(
    UI_LIMITS.gasLimitMin,
    Math.min(
      UI_LIMITS.gasLimitMax,
      asInteger(plan?.gas_limit, state.gasLimit),
    ),
  );
  state.gasPriceMultiplier = Math.max(
    UI_LIMITS.gasPriceMultiplierMin,
    Math.min(
      UI_LIMITS.gasPriceMultiplierMax,
      asInteger(
        plan?.gas_price_multiplier,
        state.gasPriceMultiplier,
      ),
    ),
  );
}

function applyPayload(payload, fromPreview = false) {
  const mint = payload?.mint || {};
  state.mint = { ...state.mint, ...mint };
  state.orders = Array.isArray(payload?.orders)
    ? payload.orders
    : (Array.isArray(mint?.orders) ? mint.orders : []);
  state.walletGroups = Array.isArray(payload?.wallet_groups?.groups)
    ? payload.wallet_groups.groups
    : state.walletGroups;
  state.walletRows = flattenWalletGroups(
    payload?.wallet_groups || { groups: state.walletGroups },
  );
  const profiles = Array.isArray(mint?.profiles) ? mint.profiles : [];
  profiles.forEach((profile) => {
    const profileId = String(profile?.profile_id || "");
    if (PORTFOLIO_IDS.includes(profileId)) {
      state.profiles.set(profileId, profile);
      const project = projectState(profileId);
      project.quantity = Math.min(
        Math.max(1, project.quantity),
        asInteger(profile.max_per_wallet, 1),
      );
    }
  });
  state.confirmationPhrase = String(
    firstDefined(mint?.confirmation_phrase, "ARM NFTS"),
  );
  el("confirmation-hint").textContent = state.confirmationPhrase;
  el("confirmation").placeholder = state.confirmationPhrase;

  if (fromPreview) {
    const plan = payload?.plan;
    if (!plan?.plan_digest) {
      throw new Error("预检响应缺少组合 plan digest，无法安全 ARM");
    }
    state.previewPlan = plan;
    state.planDirty = false;
    syncSelectionFromPlan(plan);
  } else {
    state.serverPlan = mint?.plan || null;
    if (isArmed() && state.serverPlan) {
      state.previewPlan = state.serverPlan;
      state.planDirty = false;
      syncSelectionFromPlan(state.serverPlan);
    }
  }

  if (!state.defaultsApplied && state.walletRows.length && !isArmed()) {
    const hood = projectState("hood-doods");
    hood.quantity = 1;
    hood.selected = new Set(
      state.walletRows.filter(walletSelectable).map((wallet) => wallet.slot),
    );
    state.defaultsApplied = true;
    state.planDirty = true;
  }
  state.statusError = "";
}

function renderLaunchRail() {
  const container = el("project-timeline");
  container.replaceChildren();
  const nowSeconds = Date.now() / 1000;
  sortedProfiles().forEach((profile, index) => {
    const start = asInteger(profile.sale_start);
    const end = asInteger(profile.sale_end);
    const engine = state.mint?.projects?.[profile.profile_id] || {};
    const phase = nowSeconds < start
      ? "next"
      : (nowSeconds < end ? "open" : "ended");
    const item = node("li", "launch-stop");
    item.dataset.phase = phase;
    if (profile.featured_free_mint) item.classList.add("featured-launch");

    const sequence = node(
      "span",
      "launch-sequence",
      `${String(index + 1).padStart(2, "0")} / ${phase.toUpperCase()}`,
    );
    const heading = node("div", "launch-stop-head");
    const link = node("a", "", profile.display_name);
    link.href = `#project-${profile.profile_id}`;
    const badge = node(
      "strong",
      profile.featured_free_mint ? "price-badge free" : "price-badge",
      asBigInt(profile.price_wei) === 0n
        ? "FREE"
        : `${formatWei(profile.price_wei, 6)} ETH`,
    );
    heading.append(link, badge);

    const exact = node(
      "time",
      "launch-exact",
      formatBeijing(start),
    );
    exact.dateTime = new Date(start * 1000).toISOString();
    const countdown = node(
      "p",
      "launch-countdown",
      phase === "next"
        ? `T− ${countdownText(start)}`
        : (phase === "open"
          ? `OPEN · 剩 ${countdownText(end)}`
          : "PUBLIC 已结束"),
    );
    const meta = node(
      "small",
      "",
      `每钱包 ${profile.max_per_wallet} · ${engine.armed ? "已 ARM" : "未 ARM"}`,
    );
    item.append(sequence, heading, exact, countdown, meta);
    container.append(item);
  });
  el("beijing-now").textContent = `当前北京时间 · ${formatBeijing(Date.now())}`;
}

function walletStatusText(wallet, detail) {
  const raw = String(detail?.status || "").toLowerCase();
  if (raw === "ready") return "预检通过";
  if (raw === "underfunded") return "余额不足";
  if (raw) return raw;
  const balance = firstDefined(wallet?.balance_eth, wallet?.balance_wei);
  return balance !== undefined ? "待预检" : "余额待同步";
}

function renderProjectPlans() {
  const container = el("project-plans");
  container.replaceChildren();
  const armed = isArmed();
  sortedProfiles().forEach((profile) => {
    const profileId = String(profile.profile_id);
    const project = projectState(profileId);
    const previewWallets = projectWalletMap(profileId);
    const section = node("section", "project-config");
    section.id = `project-${profileId}`;
    section.dataset.projectId = profileId;
    if (profile.featured_free_mint) section.classList.add("featured-project");

    const header = node("header", "project-config-head");
    const identity = node("div", "project-config-identity");
    const sequence = node(
      "span",
      "project-sequence",
      `${formatBeijing(profile.sale_start).slice(-8)} · PUBLIC`,
    );
    const titleLine = node("div", "project-title-line");
    const title = node("h3", "", profile.display_name);
    const price = node(
      "strong",
      profile.featured_free_mint ? "free-label" : "",
      asBigInt(profile.price_wei) === 0n
        ? "FREE MINT"
        : `${formatWei(profile.price_wei, 6)} ETH`,
    );
    titleLine.append(title, price);
    identity.append(
      sequence,
      titleLine,
      node(
        "small",
        "",
        `合约上限 ${profile.max_per_wallet} / 钱包 · 已选 ${project.selected.size}`,
      ),
    );

    const quantity = node("div", "project-quantity");
    quantity.append(node("span", "", "每钱包数量"));
    const stepper = node("div", "stepper compact-stepper");
    const minus = node("button", "", "−");
    minus.type = "button";
    minus.dataset.action = "quantity-down";
    minus.dataset.projectId = profileId;
    minus.disabled = armed || Boolean(state.action);
    const input = node("input");
    input.type = "number";
    input.min = "1";
    input.max = String(profile.max_per_wallet);
    input.step = "1";
    input.value = String(project.quantity);
    input.inputMode = "numeric";
    input.dataset.role = "quantity";
    input.dataset.projectId = profileId;
    input.disabled = armed || Boolean(state.action);
    const plus = node("button", "", "+");
    plus.type = "button";
    plus.dataset.action = "quantity-up";
    plus.dataset.projectId = profileId;
    plus.disabled = armed || Boolean(state.action);
    stepper.append(minus, input, plus);
    quantity.append(stepper);

    const actions = node("div", "project-actions");
    const selectAll = node(
      "button",
      profile.featured_free_mint ? "hood-sweep" : "quiet-button",
      profile.featured_free_mint
        ? `FREE SWEEP · 全 ${state.walletRows.length} 钱包`
        : "全选钱包",
    );
    selectAll.type = "button";
    selectAll.dataset.action = profile.featured_free_mint
      ? "free-all"
      : "select-all";
    selectAll.dataset.projectId = profileId;
    const clear = node("button", "quiet-button", "清空");
    clear.type = "button";
    clear.dataset.action = "clear";
    clear.dataset.projectId = profileId;
    const toggle = node(
      "button",
      "quiet-button project-toggle",
      project.expanded ? "收起钱包" : "展开钱包",
    );
    toggle.type = "button";
    toggle.dataset.action = "toggle";
    toggle.dataset.projectId = profileId;
    [selectAll, clear].forEach((button) => {
      button.disabled = armed || Boolean(state.action);
    });
    actions.append(selectAll, clear, toggle);
    header.append(identity, quantity, actions);
    section.append(header);
    if (!project.expanded) {
      container.append(section);
      return;
    }

    const body = node("div", "project-config-body");
    const rules = node("div", "project-rule-strip");
    const contract = node("code", "", shortAddress(profile.nft_address));
    contract.title = profile.nft_address;
    const official = safeHttpUrl(profile.official_url);
    const opensea = safeHttpUrl(profile.opensea_url);
    rules.append(
      node("span", "", `NFT ${contract.textContent}`),
      node("span", "", `价值 ${formatWei(profile.price_wei, 6)} ETH / 个`),
    );
    if (official) {
      const link = node("a", "", "官网 ↗");
      link.href = official;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      rules.append(link);
    }
    if (opensea) {
      const link = node("a", "", "OpenSea ↗");
      link.href = opensea;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      rules.append(link);
    }
    body.append(rules);

    const grid = node("div", "project-wallet-grid");
    state.walletRows.forEach((wallet) => {
      const slot = String(wallet.slot);
      const detail = previewWallets.get(slot);
      const selected = project.selected.has(slot);
      const option = node("label", "project-wallet-option");
      if (selected) option.classList.add("selected");
      if (detail?.status === "underfunded") option.classList.add("failed");
      option.title = String(wallet.address || "");
      const checkbox = node("input");
      checkbox.type = "checkbox";
      checkbox.checked = selected;
      checkbox.disabled = (
        armed
        || Boolean(state.action)
        || !walletSelectable(wallet)
      );
      checkbox.dataset.role = "wallet";
      checkbox.dataset.projectId = profileId;
      checkbox.dataset.slot = slot;
      const head = node("span", "wallet-option-head");
      head.append(
        node("strong", "", slot),
        node(
          "small",
          "",
          `${wallet.group_id || "-"} · ${wallet.group_state || "managed"}`,
        ),
      );
      const address = node(
        "span",
        "wallet-option-address",
        shortAddress(wallet.address),
      );
      const metrics = node("span", "wallet-option-metrics");
      const balanceWei = firstDefined(
        detail?.balance_wei,
        wallet.balance_wei,
      );
      metrics.append(
        node(
          "small",
          detail?.status === "underfunded" ? "metric-bad" : "",
          walletStatusText(wallet, detail),
        ),
        node(
          "small",
          "",
          balanceWei !== undefined
            ? `${formatWei(balanceWei, 6)} ETH`
            : "-",
        ),
      );
      option.append(checkbox, head, address, metrics);
      grid.append(option);
    });
    if (!state.walletRows.length) {
      grid.append(node("p", "wallet-grid-empty", "正在读取受管钱包清单。"));
    }
    body.append(grid);
    section.append(body);
    container.append(section);
  });
}

function renderBudget() {
  const plan = activePlan();
  const underfunded = Array.isArray(plan?.underfunded_wallets)
    ? plan.underfunded_wallets
    : [];
  el("budget-projects").textContent = String(configuredProfiles().length);
  el("budget-wallets").textContent = String(selectedWalletTasks());
  el("budget-quantity").textContent = String(
    plan?.total_quantity ?? selectedQuantity(),
  );
  el("budget-total").textContent = `${formatWei(
    plan?.total_value_wei ?? calculatedCostWei(),
    7,
  )} ETH`;
  el("budget-coverage").textContent = plan
    ? (underfunded.length
      ? `${underfunded.length} 项余额不足`
      : "全部通过")
    : "等待预检";
  el("budget-coverage").className = underfunded.length
    ? "metric-bad"
    : (plan ? "metric-ok" : "");

  const digest = currentDigest();
  el("plan-digest").textContent = digest || "等待预检生成";
  el("copy-digest").disabled = !digest;
}

function statusTone(value) {
  const normalized = String(value || "").toLowerCase();
  if (["confirmed", "complete", "completed", "success"].includes(normalized)) {
    return "good";
  }
  if (["failed", "error", "reverted", "cancelled"].includes(normalized)) {
    return "bad";
  }
  if ([
    "queued",
    "armed",
    "waiting",
    "preparing",
    "signed",
    "broadcasting",
    "broadcast_unknown",
    "pending",
  ].includes(normalized)) {
    return "running";
  }
  return "";
}

function renderTransactions() {
  const container = el("transaction-list");
  container.replaceChildren();
  const relevant = state.orders.filter((order) => (
    PORTFOLIO_IDS.includes(String(order?.metadata?.profile_id || ""))
  ));
  if (!relevant.length) {
    container.append(
      node(
        "p",
        "empty-transactions",
        "还没有组合 Mint 交易。ARM 后会按各项目原始链上时间分别执行。",
      ),
    );
    return;
  }
  relevant.slice(0, 300).forEach((order) => {
    const profileId = String(order?.metadata?.profile_id || "");
    const profile = state.profiles.get(profileId) || {};
    const status = String(firstDefined(order.status, order.state, "queued"));
    const row = node("article", "transaction-row");
    const wallet = node("div", "transaction-wallet");
    wallet.append(
      node(
        "strong",
        "",
        `${profile.display_name || profileId} · ${order.wallet_slot || "-"}`,
      ),
      node(
        "small",
        "",
        `${order.quantity || 0} 枚 · nonce ${firstDefined(order.nonce, "-")}`,
      ),
    );
    const badge = node(
      "span",
      `transaction-state ${statusTone(status)}`,
      STATUS_LABELS[status.toLowerCase()] || status,
    );
    const hashRegion = node("div", "transaction-hash");
    const txHash = String(order.tx_hash || order.expected_hash || "");
    if (txHash) {
      const link = node("a", "", shortDigest(txHash));
      link.href = `https://robinhoodchain.blockscout.com/tx/${encodeURIComponent(txHash)}`;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      hashRegion.append(link);
    } else {
      hashRegion.textContent = order.error || "等待交易哈希";
    }
    const time = node(
      "time",
      "transaction-time",
      formatBeijing(order.updated_at || order.created_at),
    );
    row.append(wallet, badge, hashRegion, time);
    container.append(row);
  });
}

function renderTriggers() {
  const container = el("trigger-strip");
  container.replaceChildren();
  sortedProfiles().forEach((profile) => {
    const engine = state.mint?.projects?.[profile.profile_id] || {};
    const item = node("div");
    item.append(
      node("span", "", profile.display_name),
      node("strong", "", formatBeijing(profile.sale_start)),
      node(
        "small",
        "",
        `${engine.armed ? "ARMED" : "DISARMED"} · ${engine.rpc?.active || state.mint?.rpc?.active || "RPC 待连接"}`,
      ),
    );
    container.append(item);
  });
}

function renderControls() {
  const armed = isArmed();
  const configured = configuredProfiles().length;
  const plan = activePlan();
  const underfunded = Array.isArray(plan?.underfunded_wallets)
    ? plan.underfunded_wallets.length
    : 0;
  const liveReady = Boolean(state.mint?.live_confirmation_configured);
  const confirmationMatches = (
    el("confirmation").value.trim() === state.confirmationPhrase
  );

  el("gas-limit").value = String(state.gasLimit);
  el("gas-price-multiplier").value = String(state.gasPriceMultiplier);
  [
    "gas-limit",
    "gas-price-multiplier",
    "gas-limit-down",
    "gas-limit-up",
    "gas-price-down",
    "gas-price-up",
  ].forEach((id) => {
    el(id).disabled = armed || Boolean(state.action);
  });
  el("preview").disabled = (
    armed
    || Boolean(state.action)
    || configured < 1
    || state.walletRows.length < 1
  );
  el("confirmation").disabled = (
    armed
    || Boolean(state.action)
    || !plan
    || state.planDirty
    || underfunded > 0
    || !liveReady
  );
  el("arm").disabled = (
    el("confirmation").disabled || !confirmationMatches
  );
  el("disarm").disabled = !armed || state.action === "disarm";
  el("selection-summary").textContent = configured
    ? `${configured} 个项目 · ${selectedWalletTasks()} 个钱包任务 · ${selectedQuantity()} 枚`
    : "尚未选择项目钱包";
  el("plan-dirty-note").textContent = state.planDirty
    ? "配置已变化，需要重新预检"
    : `组合 digest ${shortDigest(currentDigest())}`;
  el("wallet-inventory").textContent = `WALLETS ${state.walletRows.length || "--"}`;
}

function renderStatus() {
  const connection = el("connection");
  if (state.statusError) {
    connection.className = "mint-connection error";
    connection.innerHTML = "<i aria-hidden=\"true\"></i>";
    connection.append(document.createTextNode(state.statusError));
  } else {
    const route = String(state.mint?.rpc?.active || "drpc");
    connection.className = "mint-connection connected";
    connection.innerHTML = "<i aria-hidden=\"true\"></i>";
    connection.append(
      document.createTextNode(
        route === "official_public"
          ? "RPC 公共回退已接管"
          : "dRPC 主路由已连接",
      ),
    );
  }

  const armed = isArmed();
  const armedProjects = Array.isArray(state.mint?.armed_projects)
    ? state.mint.armed_projects
    : [];
  el("arm-state").textContent = armed
    ? `已 ARM · ${armedProjects.length} 项目`
    : "未 ARM";
  el("arm-state").className = `arm-state ${armed ? "state-armed" : "state-idle"}`;
  el("execution-state").textContent = armed
    ? `已 ARM · ${armedProjects.length} 个项目等待各自开售`
    : "DISARMED · 不会自动发送";
  el("execution-note").textContent = state.mint?.error
    ? String(state.mint.error)
    : (armed
      ? "关闭浏览器不会取消；需点击 DISARM 才会撤销未广播计划。"
      : "先完成组合预检，再输入 ARM NFTS。");
  document.body.classList.toggle("armed", armed);
}

function render() {
  renderLaunchRail();
  renderProjectPlans();
  renderBudget();
  renderTriggers();
  renderTransactions();
  renderControls();
  renderStatus();
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    credentials: "same-origin",
    cache: "no-store",
    headers: {
      Accept: "application/json",
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
    ...options,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || payload?.ok === false) {
    throw new Error(
      firstDefined(
        payload?.error,
        payload?.message,
        `请求失败 (${response.status})`,
      ),
    );
  }
  return payload;
}

async function loadStatus({ announce = false } = {}) {
  if (state.pollInFlight || state.action) return;
  state.pollInFlight = true;
  try {
    const payload = await requestJson("/api/mint/status");
    applyPayload(payload);
    render();
    if (announce) showToast("Mint 状态已刷新", "success");
  } catch (error) {
    state.statusError = error instanceof Error
      ? error.message
      : "Mint 服务连接失败";
    renderStatus();
    if (announce) showToast(state.statusError, "error");
  } finally {
    state.pollInFlight = false;
  }
}

async function previewPortfolio() {
  const configured = configuredProfiles();
  if (!configured.length) return;
  state.action = "preview";
  setFeedback(
    "preview-feedback",
    `正在批量核验 ${configured.length} 个项目、${selectedWalletTasks()} 个钱包任务的合约、余额、额度与供应…`,
  );
  render();
  try {
    const payload = await requestJson("/api/mint/preview", {
      method: "POST",
      body: JSON.stringify({
        projects: configured.map((profile) => {
          const project = projectState(profile.profile_id);
          return {
            profile_id: profile.profile_id,
            wallet_slots: Array.from(project.selected),
            quantity_per_wallet: project.quantity,
          };
        }),
        gas_limit: state.gasLimit,
        gas_price_multiplier: state.gasPriceMultiplier,
      }),
    });
    applyPayload(payload, true);
    const failures = state.previewPlan?.underfunded_wallets || [];
    setFeedback(
      "preview-feedback",
      failures.length
        ? `组合预检完成：${failures.length} 个项目/钱包任务余额不足，补入 ETH 后重新预检。`
        : `组合预检通过：${state.previewPlan.project_count} 个项目、${state.previewPlan.wallet_tasks} 个钱包任务，已生成唯一 digest。`,
      failures.length ? "warning" : "success",
    );
    showToast(
      failures.length
        ? `预检完成，${failures.length} 项余额不足`
        : "组合预检通过，digest 已生成",
      failures.length ? "" : "success",
    );
  } catch (error) {
    state.planDirty = true;
    setFeedback(
      "preview-feedback",
      error instanceof Error ? error.message : "组合预检失败",
      "error",
    );
    showToast(
      error instanceof Error ? error.message : "组合预检失败",
      "error",
    );
  } finally {
    state.action = "";
    render();
  }
}

async function armPortfolio(event) {
  event.preventDefault();
  const digest = currentDigest();
  const confirmation = el("confirmation").value.trim();
  if (!digest || confirmation !== state.confirmationPhrase) return;
  state.action = "arm";
  setFeedback(
    "arm-feedback",
    "正在重新核验四个固定合约，并按开售时间分别建立服务端待命任务…",
  );
  render();
  try {
    const payload = await requestJson("/api/mint/arm", {
      method: "POST",
      body: JSON.stringify({
        plan_digest: digest,
        confirmation,
      }),
    });
    applyPayload(payload);
    setFeedback(
      "arm-feedback",
      "组合计划已 ARM。服务端会按每个项目的精确链上秒数独立预热、签名和广播。",
      "success",
    );
    showToast("四项目组合计划已 ARM", "success");
  } catch (error) {
    setFeedback(
      "arm-feedback",
      error instanceof Error ? error.message : "ARM 失败",
      "error",
    );
    showToast(error instanceof Error ? error.message : "ARM 失败", "error");
  } finally {
    state.action = "";
    render();
  }
}

async function disarmPortfolio() {
  state.action = "disarm";
  setFeedback(
    "arm-feedback",
    "正在撤销所有尚未广播的项目计划…",
    "warning",
  );
  render();
  try {
    const payload = await requestJson("/api/mint/disarm", {
      method: "POST",
      body: JSON.stringify({}),
    });
    applyPayload(payload);
    state.previewPlan = null;
    state.serverPlan = null;
    state.planDirty = true;
    el("confirmation").value = "";
    setFeedback(
      "arm-feedback",
      "全部项目已 DISARM；已经广播的交易只继续监控，不会被网页撤回。",
      "success",
    );
    showToast("全部项目已 DISARM", "success");
  } catch (error) {
    setFeedback(
      "arm-feedback",
      error instanceof Error ? error.message : "DISARM 失败",
      "error",
    );
    showToast(
      error instanceof Error ? error.message : "DISARM 失败",
      "error",
    );
  } finally {
    state.action = "";
    render();
  }
}

function setProjectQuantity(profileId, value) {
  const profile = state.profiles.get(profileId);
  if (!profile) return;
  const project = projectState(profileId);
  const next = Math.max(
    1,
    Math.min(
      asInteger(profile.max_per_wallet, 1),
      asInteger(value, project.quantity),
    ),
  );
  if (next !== project.quantity) {
    project.quantity = next;
    invalidatePlan();
  }
  render();
}

function selectProjectWallets(profileId, mode) {
  const project = projectState(profileId);
  if (mode === "clear") {
    project.selected.clear();
  } else {
    project.selected = new Set(
      state.walletRows.filter(walletSelectable).map((wallet) => wallet.slot),
    );
    if (mode === "free-all") project.quantity = 1;
  }
  project.expanded = true;
  invalidatePlan();
  render();
}

async function copyText(value, successMessage) {
  try {
    await navigator.clipboard.writeText(String(value || ""));
    showToast(successMessage, "success");
  } catch (_error) {
    showToast("浏览器未允许复制，请手动选择文本", "error");
  }
}

el("project-plans").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-action][data-project-id]");
  if (!button) return;
  const profileId = button.dataset.projectId;
  const action = button.dataset.action;
  const project = projectState(profileId);
  if (action === "toggle") {
    project.expanded = !project.expanded;
    render();
  } else if (action === "select-all" || action === "free-all") {
    selectProjectWallets(profileId, action);
  } else if (action === "clear") {
    selectProjectWallets(profileId, "clear");
  } else if (action === "quantity-down") {
    setProjectQuantity(profileId, project.quantity - 1);
  } else if (action === "quantity-up") {
    setProjectQuantity(profileId, project.quantity + 1);
  }
});

el("project-plans").addEventListener("change", (event) => {
  const input = event.target;
  const profileId = String(input?.dataset?.projectId || "");
  if (!profileId) return;
  if (input.dataset.role === "wallet") {
    const project = projectState(profileId);
    const slot = String(input.dataset.slot || "");
    if (input.checked) project.selected.add(slot);
    else project.selected.delete(slot);
    invalidatePlan();
    render();
  } else if (input.dataset.role === "quantity") {
    setProjectQuantity(profileId, input.value);
  }
});

function setGasLimit(value) {
  const next = Math.max(
    UI_LIMITS.gasLimitMin,
    Math.min(
      UI_LIMITS.gasLimitMax,
      asInteger(value, state.gasLimit),
    ),
  );
  if (next !== state.gasLimit) {
    state.gasLimit = next;
    invalidatePlan();
  }
  render();
}

function setGasPriceMultiplier(value) {
  const next = Math.max(
    UI_LIMITS.gasPriceMultiplierMin,
    Math.min(
      UI_LIMITS.gasPriceMultiplierMax,
      asInteger(value, state.gasPriceMultiplier),
    ),
  );
  if (next !== state.gasPriceMultiplier) {
    state.gasPriceMultiplier = next;
    invalidatePlan();
  }
  render();
}

el("gas-limit").addEventListener("change", (event) => {
  setGasLimit(event.target.value);
});
el("gas-limit-down").addEventListener("click", () => {
  setGasLimit(state.gasLimit - UI_LIMITS.gasLimitStep);
});
el("gas-limit-up").addEventListener("click", () => {
  setGasLimit(state.gasLimit + UI_LIMITS.gasLimitStep);
});
el("gas-price-multiplier").addEventListener("change", (event) => {
  setGasPriceMultiplier(event.target.value);
});
el("gas-price-down").addEventListener("click", () => {
  setGasPriceMultiplier(state.gasPriceMultiplier - 1);
});
el("gas-price-up").addEventListener("click", () => {
  setGasPriceMultiplier(state.gasPriceMultiplier + 1);
});
el("preview").addEventListener("click", previewPortfolio);
el("arm-form").addEventListener("submit", armPortfolio);
el("disarm").addEventListener("click", disarmPortfolio);
el("confirmation").addEventListener("input", renderControls);
el("copy-digest").addEventListener("click", () => {
  copyText(currentDigest(), "组合 plan digest 已复制");
});
el("refresh").addEventListener("click", async () => {
  const button = el("refresh");
  button.disabled = true;
  await loadStatus({ announce: true });
  button.disabled = false;
});

renderLaunchRail();
render();
loadStatus();
window.setInterval(renderLaunchRail, 1000);
window.setInterval(loadStatus, 2000);
