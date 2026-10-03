"use strict";

const DEFAULT_STAGES = [
  { key: "signal_received", label: "接收信号" },
  { key: "queued", label: "进入队列" },
  { key: "pool_found", label: "解析池" },
  { key: "tx_built", label: "构建交易" },
  { key: "tx_signed", label: "完成签名" },
  { key: "rpc_accepted", label: "广播被接收" },
  { key: "confirmed", label: "链上确认" },
];

const STAGE_ALIASES = {
  signal_received: ["signal_received", "signal", "detected", "discovered", "ca_detected"],
  queued: ["queued", "queue", "enqueued"],
  pool_found: ["pool_found", "pool_resolved", "route_found", "resolved"],
  tx_built: ["tx_built", "built", "transaction_built"],
  tx_signed: ["tx_signed", "signed", "transaction_signed"],
  rpc_accepted: ["rpc_accepted", "broadcast", "broadcasted", "sent"],
  confirmed: ["confirmed", "receipt", "mined"],
};

const ATTEMPT_LABELS = {
  queued: "已入队",
  discovering: "解析池中",
  signing: "签名中",
  signed: "已签名",
  broadcast: "广播中",
  broadcasting: "广播中",
  broadcast_unknown: "广播结果待确认",
  pending: "等待确认",
  confirmed: "已确认",
  reverted: "链上回滚",
  failed: "失败",
  cancelled: "已取消",
  skipped: "已跳过",
};

const POOL_LABELS = {
  idle: "等待候选",
  warming: "索引预热中",
  ready: "索引就绪",
  degraded: "索引降级",
  unknown: "等待候选",
  candidate: "待 ARM 自动验证",
  verifying: "自动验链中",
  verified: "已自动锁定",
  confirmed: "已自动锁定",
  auto_verified: "已自动锁定",
  failed: "自动验链失败",
  replaced: "已被替换",
  disabled: "已停用",
};

const PLATFORM_LABELS = {
  live: "已上线",
  coming_soon: "即将上线",
  watching: "监控中",
  ready: "已就绪",
  online: "在线",
  observed: "已观察",
  standby: "待命",
  degraded: "监控降级",
  error: "监控异常",
  unknown: "等待信号",
};

const CLASSIFICATION_LABELS = {
  test: "TEST",
  candidate: "候选",
  confirmed: "已确认",
  rejected: "已拒绝",
  unknown: "待分类",
};

const DISCOVERY_SOURCE_LABELS = {
  official_site: "官方网站",
  website: "官方网站",
  platform_api: "平台 API",
  api: "平台 API",
  factory_log: "Factory Log",
  factory: "Factory Log",
  deployer: "部署者",
  x: "X 账号",
  twitter: "X 账号",
  manual: "手动 CA",
};

const FACTORY_EVIDENCE_LABELS = {
  official_api: "官方 API 收录",
  launch_tx: "链上 Launch 交易",
  official_ui_target: "官方前端调用目标",
  factory_event: "Factory 事件",
  deployer_match: "部署者关联",
  bytecode_match: "字节码匹配",
  runtime_codehash: "Runtime Codehash 匹配",
  creation_tx: "创建交易已验证",
  verified_block: "验证区块已确认",
  auto_verified: "自动验链通过",
  operator_confirmation: "操作者确认",
};

const CLASSIFICATION_REASON_LABELS = {
  launch_metadata_pending: "等待 launchToken 元数据",
  launch_metadata_checked: "启动元数据已核对",
  launch_metadata_unavailable: "启动元数据不可用",
  confirmed_factory_log: "已确认 Factory 链上事件",
  candidate_factory_log: "候选 Factory 链上事件",
  official_api_only: "仅由官方 API 发现",
  api_metadata: "官方 API 元数据",
  explicit_test_marker_in_launch_metadata: "启动元数据含 TEST / DEMO",
  explicit_test_marker_in_official_api: "官方 API 含 TEST / DEMO",
  factory_confirmation: "Factory 已由操作者确认",
};

const state = {
  sniper: {},
  orders: [],
  loaded: false,
  connectionError: "",
  action: "",
  pollInFlight: false,
  pollTimer: 0,
  pollDelayMs: 1_000,
  settingsDirty: false,
  settingsFingerprint: "",
  buyMessage: "",
  buyTone: "",
  settingsMessage: "",
  settingsTone: "",
  accountsRenderFingerprint: "",
  profileSelectionDirty: false,
  profileCatalogFingerprint: "",
  profileMessage: "",
  profileTone: "",
  factoryMessage: "",
  factoryTone: "",
  factoryRenderFingerprint: "",
  launchMessage: "",
  launchTone: "",
  launchRenderFingerprint: "",
  radarProjectId: new URLSearchParams(window.location.search).get("radar_project") || "",
  radarHandoff: null,
  radarHandoffLoaded: false,
  toastTimer: 0,
};

const el = (id) => document.getElementById(id);

function node(tag, className, textValue) {
  const value = document.createElement(tag);
  if (className) value.className = className;
  if (textValue !== undefined) value.textContent = String(textValue);
  return value;
}

function text(id, value) {
  el(id).textContent = value === undefined || value === null || value === "" ? "-" : String(value);
}

function isAddress(value) {
  return /^0x[0-9a-fA-F]{40}$/.test(String(value || "").trim());
}

function normalizedState(value, fallback = "unknown") {
  const normalized = String(value || "").trim().toLowerCase();
  return normalized || fallback;
}

function safeHttpUrl(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  try {
    const parsed = new URL(raw, window.location.origin);
    return ["http:", "https:"].includes(parsed.protocol) ? parsed.href : "";
  } catch (_error) {
    return "";
  }
}

function radarProjectId(value) {
  return String(value && (value.id || value.project_id) || "");
}

function renderRadarHandoff() {
  const panel = el("radar-handoff");
  const project = state.radarHandoff;
  panel.hidden = !state.radarProjectId;
  if (!state.radarProjectId) return;
  if (!project) {
    text("radar-handoff-project", state.radarHandoffLoaded ? "项目记录未找到" : "正在读取项目");
    text("radar-handoff-detail", state.radarHandoffLoaded ? "请返回发币雷达重新选择项目。" : "正在读取官方 X 与链上证据。");
    return;
  }
  const official = project.official_x && typeof project.official_x === "object" ? project.official_x : {};
  const expected = project.expected_launch && typeof project.expected_launch === "object" ? project.expected_launch : {};
  const tokenAddress = String(project.token_address || project.ca || "").trim();
  const launchAt = finiteNumber(expected.start_at_ms || project.expected_start_at_ms);
  const launchCopy = launchAt ? relativeTime(Math.floor(launchAt / 1_000)) : "发币时间待确认";
  const evidenceCopy = official.account_mapping_confirmed ? "官方 X 已确认" : official.summary ? "官方 X 待核对" : "等待官方 X";
  text("radar-handoff-project", String(project.name || project.project_name || official.handle || "未命名项目"));
  text("radar-handoff-detail", `${evidenceCopy} · ${launchCopy} · ${isAddress(tokenAddress) ? "CA 已发现" : "等待 CA"}`);
  if (isAddress(tokenAddress) && !el("token-address").value.trim()) {
    el("token-address").value = tokenAddress;
    renderBuyState();
  }
}

async function loadRadarHandoff() {
  if (!state.radarProjectId) return;
  try {
    const payload = await fetchJson("/api/launch-radar?state=&limit=100");
    const projects = Array.isArray(payload.projects) ? payload.projects : [];
    state.radarHandoff = projects.find((item) => radarProjectId(item) === state.radarProjectId) || null;
  } catch (_error) {
    state.radarHandoff = null;
  } finally {
    state.radarHandoffLoaded = true;
    renderRadarHandoff();
  }
}

function setAddress(id, address, url = "") {
  const target = el(id);
  const value = String(address || "").trim();
  target.replaceChildren();
  target.title = value;
  const href = safeHttpUrl(url);
  if (value && href) {
    const link = node("a", "address-link", shortAddress(value));
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.setAttribute("aria-label", `在区块浏览器查看 ${value}`);
    target.append(link);
    return;
  }
  target.textContent = value ? shortAddress(value) : "-";
}

function finiteNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function integerString(value, fallback = "0") {
  const normalized = String(value === undefined || value === null ? "" : value).trim();
  return /^\d+$/.test(normalized) ? normalized : fallback;
}

function asBigInt(value) {
  const normalized = String(value === undefined || value === null ? "" : value).trim();
  if (!/^\d+$/.test(normalized)) return null;
  try {
    return BigInt(normalized);
  } catch (_error) {
    return null;
  }
}

function formatUnits(value, decimals = 18, maxFraction = 6) {
  const raw = asBigInt(value);
  if (raw === null) return "-";
  const base = 10n ** BigInt(decimals);
  const whole = raw / base;
  if (maxFraction <= 0) return whole.toString();
  const fraction = (raw % base)
    .toString()
    .padStart(decimals, "0")
    .slice(0, Math.min(decimals, maxFraction))
    .replace(/0+$/, "");
  return fraction ? `${whole.toString()}.${fraction}` : whole.toString();
}

function currentQuote() {
  const sniper = state.sniper || {};
  const profile = sniper.profile && typeof sniper.profile === "object" ? sniper.profile : {};
  const asset = profile.quote_asset && typeof profile.quote_asset === "object" ? profile.quote_asset : {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const wallet = sniper.wallet && typeof sniper.wallet === "object" ? sniper.wallet : {};
  const decimals = Number(asset.decimals ?? plan.quote_decimals ?? wallet.quote_decimals ?? 6);
  return {
    symbol: String(asset.symbol || plan.quote_symbol || wallet.quote_symbol || "USDG"),
    address: String(asset.address || plan.quote_token || wallet.quote_token || ""),
    decimals: Number.isInteger(decimals) && decimals >= 0 && decimals <= 30 ? decimals : 6,
  };
}

function executionProfile() {
  const sniper = state.sniper || {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const raw = sniper.profile ?? sniper.execution_profile ?? plan.execution_profile ?? plan.profile ?? plan.profile_id;
  if (raw && typeof raw === "object") {
    const name = String(raw.label || raw.name || raw.id || "默认配置");
    return { name, id: String(raw.id || raw.name || name) };
  }
  const name = String(raw || "默认配置");
  return { name, id: name };
}

function currentChain() {
  const sniper = state.sniper || {};
  const profile = sniper.profile && typeof sniper.profile === "object" ? sniper.profile : {};
  const chain = profile.chain && typeof profile.chain === "object" ? profile.chain : {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const id = chain.id ?? plan.chain_id;
  return {
    id: id === undefined || id === null || id === "" ? "" : String(id),
    name: String(chain.name || "Robinhood Chain"),
    nativeSymbol: String(chain.native_symbol || ""),
    explorerUrl: String(chain.explorer_url || ""),
  };
}

function currentDiscovery() {
  const discovery = (state.sniper || {}).discovery;
  return discovery && typeof discovery === "object" ? discovery : {};
}

function currentFactoryWatch() {
  const factory = (state.sniper || {}).factory_watch;
  return factory && typeof factory === "object" ? factory : {};
}

function factoryAutoVerified(factory = currentFactoryWatch()) {
  const status = normalizedState(factory.status);
  const verification = factory.verification && typeof factory.verification === "object" ? factory.verification : {};
  return factory.auto_verified === true
    || verification.auto_verified === true
    || ["confirmed", "auto_verified", "verified"].includes(status);
}

function currentLaunchWatch() {
  const launch = (state.sniper || {}).launch_watch;
  return launch && typeof launch === "object" ? launch : {};
}

function profileCatalog() {
  const sniper = state.sniper || {};
  const current = executionProfile();
  const profile = sniper.profile && typeof sniper.profile === "object" ? sniper.profile : {};
  const values = Array.isArray(sniper.profile_catalog)
    ? sniper.profile_catalog.filter((item) => item && typeof item === "object")
    : [];
  const seen = new Set();
  const catalog = values
    .map((item) => ({
      id: String(item.id || "").trim(),
      label: String(item.label || item.name || item.id || "").trim(),
      quoteSymbol: String(item.quote_symbol || "").trim(),
      protocol: String(item.protocol || "").trim(),
      platform: String(item.platform || "").trim(),
    }))
    .filter((item) => {
      const key = item.id.toLowerCase();
      if (!key || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  if (current.id && !seen.has(current.id.toLowerCase())) {
    catalog.unshift({
      id: current.id,
      label: current.name,
      quoteSymbol: String((profileValue.quote_asset || {}).symbol || ""),
      protocol: Array.isArray(profile.route_order) ? profile.route_order.join(" → ") : "",
      platform: String(profile.platform || ""),
    });
  }
  return catalog;
}

function platformName() {
  const discovery = currentDiscovery();
  const profile = (state.sniper || {}).profile;
  const profileValue = profile && typeof profile === "object" ? profile : {};
  const catalogItem = profileCatalog().find((item) => item.id === executionProfile().id) || {};
  const raw = discovery.platform_label
    || discovery.platform
    || discovery.platform_id
    || profileValue.platform
    || catalogItem.platform;
  if (!raw) return "通用监听";
  if (String(raw).toLowerCase() === "noxa") return "NOXA";
  if (String(raw).toLowerCase() === "generic") return "通用监听";
  return String(raw);
}

function launchCandidates() {
  const values = currentLaunchWatch().candidates;
  return Array.isArray(values) ? values.filter((item) => item && typeof item === "object") : [];
}

function firstLaunchTarget() {
  const launch = currentLaunchWatch();
  const locked = String(launch.locked_token || "").trim();
  const candidates = launchCandidates();
  if (locked) {
    const matched = candidates.find((item) => String(item.token_address || "").toLowerCase() === locked.toLowerCase());
    return { ...(matched || {}), token_address: locked, locked: true };
  }
  return null;
}

function hasExplicitOfficialXEvidence(record) {
  if (!record || typeof record !== "object") return false;
  const reasons = Array.isArray(record.classification_reasons)
    ? record.classification_reasons.map((item) => normalizedState(item, ""))
    : [];
  return normalizedState(record.confirmation_source, "") === "official_x"
    || normalizedState(record.source, "") === "official_x"
    || Boolean(record.x_confirmation && typeof record.x_confirmation === "object")
    || reasons.includes("official_x");
}

function candidateMatchedOfficialX(candidate) {
  if (!candidate || typeof candidate !== "object") return false;
  if (hasExplicitOfficialXEvidence(candidate)) return true;
  const address = String(candidate.token_address || "").trim().toLowerCase();
  if (!address) return false;
  return state.orders.some((order) => {
    if (!order || typeof order !== "object") return false;
    const orderAddress = String(order.token_address || "").trim().toLowerCase();
    const metadata = order.metadata && typeof order.metadata === "object" ? order.metadata : {};
    return orderAddress === address && (hasExplicitOfficialXEvidence(order) || hasExplicitOfficialXEvidence(metadata));
  });
}

function targetAttemptState(tokenAddress) {
  const attempt = (state.sniper || {}).last_attempt;
  const address = String(tokenAddress || "").trim().toLowerCase();
  if (!address) return "";
  if (attempt && typeof attempt === "object") {
    const attemptAddress = String(attempt.token_address || "").trim().toLowerCase();
    const currentState = normalizedState(attemptStatus(attempt, ""), "");
    if (address === attemptAddress && currentState) return currentState;
  }
  const latestOrder = state.orders.find((order) => (
    order
    && typeof order === "object"
    && String(order.token_address || "").trim().toLowerCase() === address
  ));
  return latestOrder ? normalizedState(attemptStatus(latestOrder, ""), "") : "";
}

function configuredSignalSources() {
  const sniper = state.sniper || {};
  const profile = sniper.profile && typeof sniper.profile === "object" ? sniper.profile : {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const raw = Array.isArray(profile.signal_sources)
    ? profile.signal_sources
    : (Array.isArray(plan.signal_sources) ? plan.signal_sources : null);
  const aliases = { manual_ca: "manual", x_accounts: "x", twitter: "x", twitterapi_io: "x" };
  if (raw) {
    return [...new Set(raw
      .map((item) => String(item || "").trim().toLowerCase())
      .map((item) => aliases[item] || item)
      .filter(Boolean))];
  }

  const accounts = Array.isArray(sniper.accounts) ? sniper.accounts : [];
  return accounts.length ? ["manual", "x"] : ["manual"];
}

function profileCapabilities() {
  const profile = (state.sniper || {}).profile;
  return profile && typeof profile.capabilities === "object" && profile.capabilities
    ? profile.capabilities
    : {};
}

function sourceEnabled(source) {
  const normalized = String(source || "").trim().toLowerCase();
  return configuredSignalSources().includes(normalized);
}

function formatQuote(value, context = {}, maxFraction = 6) {
  const metadata = context.metadata && typeof context.metadata === "object" ? context.metadata : {};
  const fallback = currentQuote();
  const decimals = Number(context.quote_decimals ?? metadata.quote_decimals ?? fallback.decimals);
  const safeDecimals = Number.isInteger(decimals) && decimals >= 0 && decimals <= 30 ? decimals : fallback.decimals;
  const symbol = String(context.quote_symbol || metadata.quote_symbol || fallback.symbol);
  const amount = formatUnits(value, safeDecimals, maxFraction);
  return amount === "-" ? "-" : `${amount} ${symbol}`;
}

function parseUnits(value, decimals = 18) {
  const normalized = String(value || "").trim();
  const match = normalized.match(/^(\d+)(?:\.(\d+))?$/);
  if (!match) throw new Error("请输入有效的小数金额");
  const fraction = match[2] || "";
  if (fraction.length > decimals) throw new Error(`最多支持 ${decimals} 位小数`);
  const whole = BigInt(match[1]);
  const fractionValue = BigInt((fraction + "0".repeat(decimals)).slice(0, decimals));
  return whole * (10n ** BigInt(decimals)) + fractionValue;
}

function parseRawAmount(value) {
  const normalized = String(value || "").trim();
  if (!/^\d+$/.test(normalized)) throw new Error("最小获得必须是非负整数");
  return BigInt(normalized);
}

function shortAddress(value) {
  const normalized = String(value || "");
  if (normalized.length < 15) return normalized || "-";
  return `${normalized.slice(0, 8)}…${normalized.slice(-6)}`;
}

function normalizedEpochMs(value) {
  const parsed = finiteNumber(value);
  if (parsed === null || parsed <= 0) return 0;
  return parsed < 1_000_000_000_000 ? parsed * 1_000 : parsed;
}

function relativeTime(value) {
  const timestamp = normalizedEpochMs(value);
  if (!timestamp) return "尚无信号";
  const seconds = Math.max(0, Math.floor((Date.now() - timestamp) / 1_000));
  if (seconds < 5) return "刚刚";
  if (seconds < 60) return `${seconds} 秒前`;
  if (seconds < 3_600) return `${Math.floor(seconds / 60)} 分前`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3_600)} 时前`;
  return new Date(timestamp).toLocaleString("zh-CN", { hour12: false });
}

function preciseTime(value) {
  const timestamp = normalizedEpochMs(value);
  if (!timestamp) return "-";
  return new Date(timestamp).toLocaleString("zh-CN", { hour12: false });
}

function normalizeHandle(value) {
  return String(value || "").trim().replace(/^@/, "").toLowerCase();
}

function sourceLabel(attempt) {
  const source = String((attempt && attempt.source) || "").toLowerCase();
  const handle = String((attempt && (attempt.source_author || attempt.source_handle || attempt.handle)) || "").replace(/^@/, "");
  if (handle) return `@${handle}`;
  if (source === "manual") return "手动 CA";
  if (source === "x" || source === "twitterapi_io") return "X 帖子";
  if (source === "noxa" || source === "factory" || source === "factory_event") return "平台 Factory";
  if (source === "webhook") return "Webhook";
  if (source === "api") return "API";
  if (source === "clipboard") return "剪贴板";
  return source || "-";
}

function attemptStatus(attempt, fallback = "queued") {
  return String((attempt && (attempt.state || attempt.status)) || fallback);
}

function recordTime(record) {
  if (!record || typeof record !== "object") return 0;
  return record.updated_at_ms || record.updated_at || record.created_at_ms || record.created_at || 0;
}

function recordLatencyStages(record) {
  if (!record || typeof record !== "object") return {};
  const metadata = record.metadata && typeof record.metadata === "object" ? record.metadata : {};
  return record.latency_stages || metadata.latency_stages || metadata.latencies || {};
}

function setMetric(id, value, tone = "") {
  const metric = el(id);
  metric.textContent = value;
  metric.className = tone ? `metric-${tone}` : "";
}

function normalizedAccounts(rawAccounts) {
  let values = [];
  if (Array.isArray(rawAccounts)) {
    values = rawAccounts.filter((item) => item && typeof item === "object");
  } else if (rawAccounts && typeof rawAccounts === "object") {
    values = Object.entries(rawAccounts).map(([handle, item]) => {
      if (item && typeof item === "object") return { handle, ...item };
      return { handle, configured: Boolean(item), connected: Boolean(item) };
    });
  }

  const seen = new Set();
  return values
    .map((item) => ({
      configured: false,
      connected: false,
      enabled: true,
      source: "x_stream",
      ...item,
      handle: String(item.handle || item.name || "").replace(/^@/, ""),
    }))
    .filter((item) => {
      const key = normalizeHandle(item.handle);
      if (!key || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

function canonicalStage(value) {
  const normalized = String(value || "").trim().toLowerCase();
  for (const [key, aliases] of Object.entries(STAGE_ALIASES)) {
    if (aliases.includes(normalized)) return key;
  }
  return normalized;
}

function stageRecord(value, fallbackKey = "") {
  if (value && typeof value === "object") {
    return {
      key: canonicalStage(value.stage || value.name || value.key || fallbackKey),
      atMs: normalizedEpochMs(value.at_ms || value.timestamp_ms || value.at),
      elapsedMs: finiteNumber(value.elapsed_ms ?? value.elapsed ?? value.ms),
    };
  }
  return {
    key: canonicalStage(fallbackKey),
    atMs: 0,
    elapsedMs: finiteNumber(value),
  };
}

function normalizeLatencyStages(rawStages) {
  const result = DEFAULT_STAGES.map((stage) => ({ ...stage, atMs: 0, elapsedMs: null }));
  const byKey = new Map(result.map((stage) => [stage.key, stage]));
  const records = [];

  if (Array.isArray(rawStages)) {
    rawStages.forEach((item) => records.push(stageRecord(item)));
  } else if (rawStages && typeof rawStages === "object") {
    DEFAULT_STAGES.forEach((stage) => {
      const aliases = STAGE_ALIASES[stage.key] || [stage.key];
      const key = aliases.find((candidate) => Object.prototype.hasOwnProperty.call(rawStages, candidate));
      if (key) records.push(stageRecord(rawStages[key], stage.key));
    });
  }

  const validRecords = records.filter((record) => byKey.has(record.key));
  const firstAt = validRecords.reduce((earliest, record) => {
    if (!record.atMs) return earliest;
    return earliest ? Math.min(earliest, record.atMs) : record.atMs;
  }, 0);

  validRecords.forEach((record) => {
    const stage = byKey.get(record.key);
    stage.atMs = record.atMs;
    stage.elapsedMs = record.elapsedMs;
    if (stage.elapsedMs === null && firstAt && stage.atMs) {
      stage.elapsedMs = Math.max(0, Math.round(stage.atMs - firstAt));
    }
  });

  if (rawStages && !Array.isArray(rawStages) && typeof rawStages === "object") {
    let cumulative = 0;
    let sawSegment = false;

    const addSegment = (field, target) => {
      const duration = finiteNumber(rawStages[field]);
      if (duration === null) return false;
      if (!sawSegment) byKey.get("signal_received").elapsedMs = 0;
      sawSegment = true;
      cumulative += Math.max(0, duration);
      const stage = byKey.get(target);
      if (stage.elapsedMs === null || cumulative > stage.elapsedMs) stage.elapsedMs = cumulative;
      return true;
    };

    addSegment("signal_to_queue_ms", "queued");
    addSegment("queue_to_pool_ms", "pool_found");
    const builtAdded = addSegment("pool_to_built_ms", "tx_built");
    if (builtAdded) {
      addSegment("built_to_signed_ms", "tx_signed");
    } else {
      addSegment("pool_to_signed_ms", "tx_signed");
    }
    addSegment("signed_to_broadcast_ms", "rpc_accepted");
    addSegment("broadcast_to_rpc_ms", "rpc_accepted");
    addSegment("rpc_to_confirmed_ms", "confirmed");
    const total = finiteNumber(rawStages.total_ms);
    if (total !== null) byKey.get("confirmed").elapsedMs = Math.max(0, total);
  }

  return result;
}

function lastCompletedLatency(stages, preferredKey = "") {
  if (preferredKey) {
    const preferred = stages.find((stage) => stage.key === preferredKey);
    if (preferred && preferred.elapsedMs !== null) return Math.round(preferred.elapsedMs);
  }
  const completed = stages.filter((stage) => stage.elapsedMs !== null);
  return completed.length ? Math.round(completed[completed.length - 1].elapsedMs) : null;
}

function renderControlsAndMetrics() {
  const sniper = state.sniper || {};
  const wallet = sniper.wallet && typeof sniper.wallet === "object" ? sniper.wallet : {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const quote = currentQuote();
  const profile = executionProfile();
  const chain = currentChain();
  const discovery = currentDiscovery();
  const factory = currentFactoryWatch();
  const target = firstLaunchTarget();
  const capabilities = profileCapabilities();
  const loadedLive = state.loaded && sniper.live_mode === true;
  const armed = Boolean(sniper.armed);
  const ready = Boolean(sniper.ready);
  const preheated = Boolean(sniper.preheated);
  const preheating = Boolean(sniper.preheating);
  const preheatSupported = capabilities.preheat !== false;
  const serviceError = String(sniper.error || "");

  const connection = el("connection");
  const connectionFailed = Boolean(state.connectionError || serviceError || (state.loaded && !loadedLive));
  connection.className = connectionFailed ? "connection error" : "connection";
  if (state.connectionError) {
    connection.textContent = state.connectionError;
  } else if (serviceError) {
    connection.textContent = serviceError;
  } else if (!state.loaded) {
    connection.textContent = "正在读取状态";
  } else if (!loadedLive) {
    connection.textContent = "真实交易服务未就绪";
  } else if (armed && ready) {
    connection.textContent = "发现与执行链路已就绪";
  } else if (armed) {
    connection.textContent = "已武装，等待执行链路就绪";
  } else {
    connection.textContent = "执行终端已停止";
  }

  const liveBadge = el("live-badge");
  liveBadge.textContent = loadedLive || !state.loaded ? "LIVE" : "LIVE 未就绪";
  liveBadge.classList.toggle("not-ready", state.loaded && !loadedLive);

  const arm = el("arm");
  arm.className = `mission-start${ready ? " is-ready" : ""}`;
  arm.textContent = state.action === "launch" || state.action === "preheat"
    ? (armed ? "正在预热…" : "正在启动…")
    : (ready ? "已就绪" : (armed ? "重试预热" : "启动并预热"));
  arm.disabled = !state.loaded
    || !loadedLive
    || !preheatSupported
    || ready
    || (!armed && state.settingsDirty)
    || Boolean(state.action);

  const stop = el("stop");
  stop.hidden = !armed;
  stop.textContent = state.action === "stop" ? "停止中…" : "停止";
  stop.disabled = !armed || Boolean(state.action);

  const controlNote = el("mission-control-note");
  if (state.settingsDirty && !armed) {
    controlNote.textContent = "金额已修改：先保存参数，再启动。";
    controlNote.className = "control-note warn";
  } else if (ready) {
    controlNote.textContent = "服务端正在自动监听；命中官方 X 目标后直接入队。";
    controlNote.className = "control-note ready";
  } else if (armed) {
    controlNote.textContent = "执行链路尚未就绪，可重试预热或停止。";
    controlNote.className = "control-note warn";
  } else {
    controlNote.textContent = "一次点击完成启动与预热；开盘无需点击。";
    controlNote.className = "control-note";
  }

  const preheat = el("preheat");
  preheat.textContent = !preheatSupported
    ? "Profile 未启用预热"
    : (state.action === "preheat" || preheating
    ? "预热中..."
    : (preheated ? "重新预热" : "预热链路"));
  preheat.disabled = !preheatSupported || !state.loaded || !loadedLive || !armed || preheating || Boolean(state.action);

  setMetric("metric-state", !state.loaded ? "读取中" : (armed ? (ready ? "LIVE · 已武装" : "LIVE · 等待就绪") : "LIVE · 已停止"), armed ? (ready ? "good" : "warn") : "");
  const platformState = normalizedState(discovery.state);
  const platformTone = ["live", "ready"].includes(platformState)
    ? "good"
    : (["degraded", "error"].includes(platformState) ? "bad" : "warn");
  setMetric("metric-network", `${platformName()} · ${PLATFORM_LABELS[platformState] || platformState}`, state.loaded ? platformTone : "");

  const factoryStatus = normalizedState(factory.status);
  const factoryAddress = String(factory.address || "");
  const autoVerifiedFactory = factoryAutoVerified(factory);
  const factoryTone = autoVerifiedFactory
    ? "good"
    : (["disabled", "replaced", "failed"].includes(factoryStatus) ? "bad" : (["candidate", "verifying"].includes(factoryStatus) ? "warn" : ""));
  setMetric(
    "metric-profile",
    factoryAddress
      ? `${autoVerifiedFactory ? "已自动锁定" : "ARM 自动验链"} · ${shortAddress(factoryAddress)}`
      : "等待候选",
    factoryTone,
  );
  el("metric-profile").title = factoryAddress;

  const targetClass = normalizedState(target && target.classification);
  const targetAddress = String((target && target.token_address) || "");
  const targetTone = targetClass === "confirmed"
    ? "good"
    : (targetClass === "candidate" ? "warn" : (targetClass === "test" ? "test" : (targetClass === "rejected" ? "bad" : "")));
  setMetric(
    "metric-quote",
    targetAddress ? `${CLASSIFICATION_LABELS[targetClass] || targetClass} · ${shortAddress(targetAddress)}` : "等待发现",
    targetTone,
  );
  el("metric-quote").title = targetAddress;
  setMetric("metric-sources", formatQuote(wallet.quote_balance_raw, wallet), wallet.error ? "bad" : "");

  const rawStages = sniper.latency_stages || recordLatencyStages(sniper.last_attempt);
  const stages = normalizeLatencyStages(rawStages);
  const broadcastLatency = lastCompletedLatency(stages, "rpc_accepted");
  setMetric("metric-latency", broadcastLatency === null ? "-" : `${broadcastLatency} ms`, broadcastLatency === null ? "" : "good");

  text("command-profile", `Profile · ${profile.name}`);
  text("command-quote", `Quote · ${quote.symbol}`);
  text("command-chain", `Chain · ${chain.name}${chain.id ? ` ${chain.id}` : ""}`);
  text("footer-profile-copy", `当前部署：${platformName()} / ${profile.name} / ${quote.symbol} / ${chain.name}${chain.id ? ` ${chain.id}` : ""}。Factory 与发现状态以后端为准。`);

  el("sniper-runtime-strip").classList.toggle("armed", armed);
  renderBuyState();

  const save = el("save-settings");
  save.textContent = state.action === "settings" ? "保存中..." : "保存执行参数";
  save.disabled = !state.loaded || preheated || preheating || !state.settingsDirty || Boolean(state.action);

  const settingsFeedback = el("settings-feedback");
  settingsFeedback.className = state.settingsTone ? `form-feedback ${state.settingsTone}` : "form-feedback";
  settingsFeedback.textContent = state.settingsMessage || `${quote.symbol} 按 ${quote.decimals} 位精度保存；最小获得填写目标币原始单位；从 STOP 后重新 ARM 时支出从 0 计。`;

  const broadcast = String(plan.broadcast || "官方 Sequencer 优先，失败时回退 dRPC");
  el("metric-state").title = `预热：${preheated ? "已完成" : "未完成"}；交易广播：${broadcast}`;
}

function renderBuyState() {
  const sniper = state.sniper || {};
  const input = el("token-address");
  const value = input.value.trim();
  const valid = /^0x[0-9a-fA-F]{40}$/.test(value);
  const armed = Boolean(sniper.armed);
  const ready = Boolean(sniper.ready);
  const live = state.loaded && sniper.live_mode === true;
  const manualEnabled = sourceEnabled("manual");
  const button = el("buy-button");

  input.classList.toggle("invalid", Boolean(value) && !valid);
  input.disabled = state.loaded && !manualEnabled;
  button.textContent = state.action === "buy" ? "提交中..." : "立即买入";
  button.disabled = !manualEnabled || !live || !armed || !ready || !valid || Boolean(state.action);

  const feedback = el("buy-feedback");
  feedback.className = state.buyTone ? `form-feedback ${state.buyTone}` : "form-feedback";
  if (state.buyMessage) {
    feedback.textContent = state.buyMessage;
  } else if (state.loaded && !manualEnabled) {
    feedback.textContent = "当前 Profile 未启用手动 CA 来源；请通过已配置的发现入口触发。";
    feedback.className = "form-feedback error";
  } else if (value && !valid) {
    feedback.textContent = "CA 必须是 0x 开头的 40 字节十六进制地址。";
    feedback.className = "form-feedback error";
  } else if (!state.loaded) {
    feedback.textContent = "正在读取真实交易状态。";
  } else if (!live) {
    feedback.textContent = "真实交易服务未就绪，当前不能提交买入。";
  } else if (!armed) {
    feedback.textContent = "启动终端后，输入 CA 并按 Enter 提交。";
  } else if (!ready) {
    feedback.textContent = "执行链路尚未就绪，可先预热。";
  } else {
    feedback.textContent = "已武装：按 Enter 会把该 CA 提交到真实执行队列。";
  }
}

function setInterceptGate(id, tone, label, detail) {
  const gate = el(id);
  gate.className = `mission-gate gate-${tone}`;
  text(`${id}-label`, label);
  text(`${id}-detail`, detail);
}

function renderInterceptGates() {
  const discovery = currentDiscovery();
  const factory = currentFactoryWatch();
  const target = firstLaunchTarget();
  const locked = String(currentLaunchWatch().locked_token || "").trim();
  const platformState = normalizedState(discovery.state);
  const factoryState = normalizedState(factory.status);
  const autoVerified = factoryAutoVerified(factory);
  const targetState = normalizedState(target && target.classification);
  const lockedAttemptState = targetAttemptState(locked);

  const platformTone = ["live", "ready"].includes(platformState)
    ? "confirmed"
    : (["coming_soon", "watching"].includes(platformState)
      ? "candidate"
      : (["degraded", "error"].includes(platformState) ? "blocked" : "waiting"));
  const platformDetail = discovery.last_checked_at_ms
    ? `${PLATFORM_LABELS[platformState] || platformState} · ${relativeTime(discovery.last_checked_at_ms)}`
    : (PLATFORM_LABELS[platformState] || "等待官网或 API 信号");
  setInterceptGate("gate-platform", platformTone, `${platformName()} 平台`, platformDetail);

  const factoryTone = autoVerified
    ? "confirmed"
    : (["candidate", "verifying"].includes(factoryState)
      ? "candidate"
      : (["disabled", "replaced", "failed"].includes(factoryState) ? "blocked" : "waiting"));
  const factoryAddress = String(factory.address || "");
  const launchState = factory.launch_enabled === true
    ? "Launch 已启用"
    : (factory.launch_enabled === false ? "Launch 已停用" : "启用状态未知");
  setInterceptGate(
    "gate-factory",
    factoryTone,
    factoryAddress
      ? `${autoVerified ? "Factory 已自动锁定" : "Factory 自动验链"} · ${shortAddress(factoryAddress)}`
      : "Factory 自动验链",
    factoryAddress
      ? (autoVerified
        ? `${launchState} · 验证区块 ${factory.verified_block || "-"}`
        : "ARM 时自动验链并锁定；开盘无需点击")
      : "等待合约候选；ARM 时自动验证",
  );

  let targetTone = "waiting";
  if (locked || targetState === "confirmed") targetTone = "confirmed";
  if (targetState === "candidate") targetTone = "candidate";
  if (targetState === "test") targetTone = "test";
  if (targetState === "rejected") targetTone = "blocked";
  if (["reverted", "failed"].includes(lockedAttemptState)) targetTone = "blocked";
  const targetAddress = String((target && target.token_address) || "");
  const tokenName = String((target && (target.symbol || target.name)) || "");
  setInterceptGate(
    "gate-token",
    targetTone,
    targetAddress ? `${tokenName || "首币"} · ${shortAddress(targetAddress)}` : "首币确认",
    targetAddress
      ? (lockedAttemptState === "reverted"
        ? "上一笔已回滚 · 首币锁保留"
        : (lockedAttemptState === "failed"
          ? "上一笔执行失败 · 首币锁保留"
          : (targetState === "candidate"
        ? (target.execution_eligible === true ? "AUTO WAIT · 等待官方 X CA" : "等待非 TEST 元数据与自动门禁")
        : `${locked ? "目标已锁定" : (CLASSIFICATION_LABELS[targetState] || targetState)}${targetState === "test" ? " · 不会自动买入" : ""}`)))
      : "非 TEST + 官方 X 匹配后自动入队",
  );
}

function walletSlotLabel(value) {
  const raw = String(value || "").trim();
  const match = raw.match(/(\d+)/);
  return match ? `钱包 ${match[1]}` : (raw || "钱包 1");
}

function renderMission() {
  const sniper = state.sniper || {};
  const wallet = sniper.wallet && typeof sniper.wallet === "object" ? sniper.wallet : {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const profile = sniper.profile && typeof sniper.profile === "object" ? sniper.profile : {};
  const quote = currentQuote();
  const chain = currentChain();
  const launch = currentLaunchWatch();
  const target = firstLaunchTarget();
  const locked = String(launch.locked_token || "").trim();
  const targetAddress = String((target && target.token_address) || locked || "").trim();
  const targetState = normalizedState(target && target.classification);
  const officialX = candidateMatchedOfficialX(target);
  const lockedAttemptState = targetAttemptState(targetAddress);

  const lockMark = el("mission-lock-mark");
  const missionState = el("mission-state");
  if (locked && lockedAttemptState === "reverted") {
    lockMark.className = "mission-lock-mark lock-reverted";
    missionState.className = "mission-state mission-reverted";
    missionState.textContent = "上一笔已回滚 · 目标保留";
  } else if (locked && lockedAttemptState === "failed") {
    lockMark.className = "mission-lock-mark lock-reverted";
    missionState.className = "mission-state mission-reverted";
    missionState.textContent = "上一笔执行失败 · 目标保留";
  } else if (locked || targetState === "confirmed") {
    lockMark.className = "mission-lock-mark lock-confirmed";
    missionState.className = "mission-state mission-confirmed";
    missionState.textContent = officialX ? "官方 X 已命中 · 目标已锁定" : "目标已锁定";
  } else if (sniper.armed && sniper.ready) {
    lockMark.className = "mission-lock-mark lock-armed";
    missionState.className = "mission-state mission-armed";
    missionState.textContent = "已就绪 · 等待官方 X";
  } else if (sniper.armed) {
    lockMark.className = "mission-lock-mark lock-warming";
    missionState.className = "mission-state mission-warming";
    missionState.textContent = "正在启动执行链路";
  } else {
    lockMark.className = "mission-lock-mark lock-waiting";
    missionState.className = "mission-state";
    missionState.textContent = state.loaded ? "待启动" : "正在连接";
  }

  const tokenName = String((target && (target.symbol || target.name)) || "").trim();
  text("mission-target", targetAddress ? `${tokenName ? `${tokenName} · ` : ""}${shortAddress(targetAddress)}` : "尚未锁定");
  el("mission-target").title = targetAddress;
  text(
    "mission-target-detail",
    targetAddress
      ? (lockedAttemptState === "reverted"
        ? "上一笔真实交易已链上回滚；首币锁仍保留，后续候选不会替换。"
        : (lockedAttemptState === "failed"
          ? "上一笔执行失败；首币锁仍保留，原因请在高级详情中查看。"
          : (officialX
            ? "官方 X CA 与已验证 Factory 事件明确匹配；目标锁已保留。"
            : `该 CA 已占用本次 ARM 的首币锁 · ${targetAddress}`)))
      : (sniper.armed && sniper.ready
        ? "Factory 已自动验链；非 TEST 元数据与官方 X CA 匹配后自动入队。"
        : "点击“启动并预热”完成一次准备，之后开盘无需点击。"),
  );

  text("mission-wallet", walletSlotLabel(plan.wallet_slot || wallet.slot));
  text("mission-balance", sniper.preheated ? `余额 ${formatQuote(wallet.quote_balance_raw, wallet)}` : "启动后读取余额");
  text("mission-amount", formatQuote(plan.amount_in_raw, plan));
  text("mission-chain", chain.name || "Robinhood Chain");
  text("mission-profile", `${platformName()} · ${executionProfile().name}`);
  const protocols = Array.isArray(profile.route_order)
    ? profile.route_order
    : (Array.isArray(plan.route_order) ? plan.route_order : []);
  text("mission-pair", `${quote.symbol} / 首币`);
  el("mission-pair").nextElementSibling.textContent = protocols.length ? protocols.map((item) => String(item).toUpperCase()).join(" → ") : "服务端路由";
}

function renderAccounts() {
  const accounts = normalizedAccounts((state.sniper || {}).accounts);
  const sources = configuredSignalSources();
  const container = el("account-list");
  const discoverySources = Array.isArray(currentDiscovery().sources)
    ? currentDiscovery().sources.filter((item) => item && typeof item === "object")
    : [];
  const renderFingerprint = JSON.stringify([
    accounts,
    sources,
    discoverySources,
    Math.floor(Date.now() / 30_000),
  ]);
  if (renderFingerprint === state.accountsRenderFingerprint) return;
  state.accountsRenderFingerprint = renderFingerprint;
  container.replaceChildren();

  if (discoverySources.length) {
    let online = 0;
    let degraded = 0;
    let includesManual = false;
    let sourceTotal = discoverySources.length;
    discoverySources.forEach((source) => {
      const sourceId = normalizedState(source.id || source.source, "source");
      if (sourceId === "manual") includesManual = true;
      const sourceState = normalizedState(source.state || source.status, "waiting");
      const isOnline = ["online", "live", "ready", "changed", "connected", "confirmed", "observed"].includes(sourceState);
      const hasError = ["error", "degraded", "stale", "offline"].includes(sourceState);
      if (isOnline) online += 1;
      if (hasError) degraded += 1;

      const rowState = isOnline ? "online" : (hasError ? "degraded" : "waiting");
      const row = node("article", `account-row discovery-source ${rowState}`);
      const statusDot = node("span", "account-status-dot");
      statusDot.setAttribute("aria-hidden", "true");
      row.append(statusDot);

      const identity = node("div");
      const handle = String(source.handle || "").replace(/^@/, "");
      const label = String(source.label || (handle ? `@${handle}` : "") || DISCOVERY_SOURCE_LABELS[sourceId] || sourceId.toUpperCase());
      const href = safeHttpUrl(source.url);
      if (href) {
        const link = node("a", "source-link", label);
        link.href = href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        identity.append(link);
      } else {
        identity.append(node("strong", "", label));
      }
      const detail = source.error
        ? String(source.error)
        : String(source.detail || source.message || PLATFORM_LABELS[sourceState] || sourceState);
      identity.append(node("small", "", detail));

      const latency = finiteNumber(source.latency_ms);
      const lastSeen = source.last_seen_at_ms || source.last_checked_at_ms || source.updated_at_ms;
      const activity = node("time", "", latency !== null ? `${Math.round(latency)} ms` : relativeTime(lastSeen));
      if (lastSeen) activity.title = preciseTime(lastSeen);
      row.append(identity, activity);
      container.append(row);
    });

    const discoveryHandles = new Set(discoverySources.map((source) => normalizeHandle(source.handle)));
    const xAccounts = sourceEnabled("x")
      ? accounts.filter((account) => account.enabled !== false && !discoveryHandles.has(normalizeHandle(account.handle)))
      : [];
    xAccounts.forEach((account) => {
      sourceTotal += 1;
      const configured = Boolean(account.configured);
      const connected = Boolean(account.connected);
      const error = String(account.last_error || "");
      if (configured && connected) online += 1;
      if (error) degraded += 1;
      const rowState = configured && connected ? "online" : (error ? "degraded" : "waiting");
      const row = node("article", `account-row discovery-source ${rowState}`);
      const statusDot = node("span", "account-status-dot");
      statusDot.setAttribute("aria-hidden", "true");
      const identity = node("div");
      identity.append(node("strong", "", `@${String(account.handle || "").replace(/^@/, "")}`));
      const sourceName = account.source === "twitterapi_io" ? "TwitterAPI.io" : String(account.source_label || "X Stream");
      const detail = error
        ? error
        : (!configured ? `${sourceName} 未配置` : (connected ? `${sourceName} 已连接` : `${sourceName} 重连中`));
      identity.append(node("small", "", detail));
      const activity = node("time", "", relativeTime(account.last_signal_at_ms || account.last_post_at_ms));
      if (account.last_post_id) activity.title = `帖子 ${account.last_post_id}`;
      row.append(statusDot, identity, activity);
      container.append(row);
    });

    if (sourceEnabled("manual") && !includesManual) {
      const manual = node("article", "account-row online manual-source");
      const manualDot = node("span", "account-status-dot");
      manualDot.setAttribute("aria-hidden", "true");
      const identity = node("div");
      identity.append(node("strong", "", "手动 CA"));
      identity.append(node("small", "", "浏览器输入 · 始终保留极速入口"));
      manual.append(manualDot, identity, node("time", "", "待输入"));
      container.append(manual);
    }
    text("accounts-summary", `${online}/${sourceTotal} 在线${degraded ? ` · ${degraded} 异常` : ""}`);
    return;
  }

  if (sourceEnabled("manual")) {
    const manual = node("article", "account-row online manual-source");
    const manualDot = node("span", "account-status-dot");
    manualDot.setAttribute("aria-hidden", "true");
    manual.append(manualDot);
    const manualIdentity = node("div");
    manualIdentity.append(node("strong", "", "手动 CA"));
    manualIdentity.append(node("small", "", "浏览器输入 · Profile 已启用"));
    manual.append(manualIdentity, node("time", "", "待输入"));
    container.append(manual);
  }

  let online = 0;
  const enabledAccounts = sourceEnabled("x")
    ? accounts.filter((account) => account.enabled !== false)
    : [];
  enabledAccounts.forEach((account) => {
    const configured = Boolean(account.configured);
    const connected = Boolean(account.connected);
    const error = String(account.last_error || "");
    if (configured && connected) online += 1;

    const rowState = configured && connected ? "online" : (error ? "degraded" : "waiting");
    const row = node("article", `account-row ${rowState}`);
    const statusDot = node("span", "account-status-dot");
    statusDot.setAttribute("aria-hidden", "true");
    row.append(statusDot);

    const identity = node("div");
    identity.append(node("strong", "", `@${String(account.handle || "").replace(/^@/, "")}`));
    const source = account.source === "twitterapi_io" ? "TwitterAPI.io" : String(account.source_label || "X Stream");
    const detail = error
      ? error
      : (!configured ? `${source} 未配置` : (connected ? `${source} 已连接` : `${source} 重连中`));
    identity.append(node("small", "", detail));

    const activity = node("time", "", relativeTime(account.last_signal_at_ms || account.last_post_at_ms));
    if (account.last_post_id) activity.title = `帖子 ${account.last_post_id}`;
    row.append(identity, activity);
    container.append(row);
  });

  const genericLabels = { api: "API", webhook: "Webhook", telegram: "Telegram", clipboard: "剪贴板" };
  sources.filter((source) => !["manual", "x"].includes(source)).forEach((source) => {
    const row = node("article", "account-row waiting");
    const statusDot = node("span", "account-status-dot");
    statusDot.setAttribute("aria-hidden", "true");
    const identity = node("div");
    identity.append(node("strong", "", genericLabels[source] || source.toUpperCase()));
    identity.append(node("small", "", "Profile 已启用 · 等待服务端状态"));
    row.append(statusDot, identity, node("time", "", "已配置"));
    container.append(row);
  });

  if (!container.childElementCount) {
    container.append(node("p", "panel-empty", "当前 Profile 没有启用发现来源。"));
  }
  const summary = [];
  if (sourceEnabled("manual")) summary.push("手动");
  if (sourceEnabled("x")) summary.push(`X ${online}/${enabledAccounts.length}`);
  sources.filter((source) => !["manual", "x"].includes(source)).forEach((source) => summary.push(genericLabels[source] || source.toUpperCase()));
  text("accounts-summary", summary.length ? summary.join(" + ") : "无入口");
}

function renderLatency() {
  const sniper = state.sniper || {};
  const attempt = sniper.last_attempt && typeof sniper.last_attempt === "object" ? sniper.last_attempt : {};
  const rawStages = sniper.latency_stages || recordLatencyStages(attempt);
  const stages = normalizeLatencyStages(rawStages);
  const list = el("latency-stages");
  list.replaceChildren();
  list.style.setProperty("--stage-count", String(stages.length));

  const completedCount = stages.filter((stage) => stage.elapsedMs !== null).length;
  const currentIndex = Math.min(completedCount, stages.length - 1);
  const failed = attemptStatus(attempt, "") === "failed";

  stages.forEach((stage, index) => {
    const classes = ["latency-stage"];
    if (stage.elapsedMs !== null) classes.push("completed");
    if (stage.elapsedMs === null && index === currentIndex && Boolean(sniper.armed)) classes.push(failed ? "failed" : "current");
    const item = node("li", classes.join(" "));
    item.append(node("span", "stage-index", String(index + 1).padStart(2, "0")));
    const track = node("span", "stage-track");
    track.append(node("span", "stage-dot"));
    item.append(track, node("strong", "", stage.label));
    const timing = stage.elapsedMs === null ? "等待" : `+${Math.round(stage.elapsedMs)} ms`;
    const timingNode = node("small", "", timing);
    if (stage.atMs) timingNode.title = preciseTime(stage.atMs);
    item.append(timingNode);
    list.append(item);
  });

  const total = lastCompletedLatency(stages, "confirmed") ?? lastCompletedLatency(stages);
  text("latency-total", total === null ? "等待第一条 CA" : `总计 ${total} ms`);
  el("latency-rail").classList.toggle("armed", Boolean(sniper.armed));
}

function appendFact(container, label, value, title = "") {
  const block = node("div");
  block.append(node("dt", "", label));
  const detail = node("dd", "", value || "-");
  if (title) detail.title = title;
  block.append(detail);
  container.append(block);
}

function renderAttempt() {
  const attempt = (state.sniper || {}).last_attempt;
  const stateNode = el("attempt-state");
  const container = el("attempt-detail");
  container.replaceChildren();

  if (!attempt || typeof attempt !== "object") {
    stateNode.className = "attempt-state state-idle";
    stateNode.textContent = "等待信号";
    container.append(node("p", "panel-empty", "还没有执行记录。输入 CA，或等待已配置的发现来源送达地址。"));
    return;
  }

  const attemptState = attemptStatus(attempt);
  stateNode.className = `attempt-state state-${attemptState}`;
  stateNode.textContent = ATTEMPT_LABELS[attemptState] || attemptState;

  const facts = node("dl", "attempt-facts");
  appendFact(facts, "来源", sourceLabel(attempt));
  appendFact(facts, "CA", shortAddress(attempt.token_address), attempt.token_address || "");
  appendFact(facts, "买入", formatQuote(attempt.amount_in_raw, attempt));
  appendFact(facts, "池", attempt.pool_kind ? `${attempt.pool_kind} · ${shortAddress(attempt.pool_address)}` : shortAddress(attempt.pool_address), attempt.pool_address || "");
  appendFact(facts, "路由", shortAddress(attempt.router_address), attempt.router_address || "");
  appendFact(facts, "Nonce", attempt.nonce === undefined || attempt.nonce === null ? "-" : String(attempt.nonce));
  appendFact(facts, "交易哈希", shortAddress(attempt.tx_hash), attempt.tx_hash || "");
  appendFact(facts, "更新时间", preciseTime(recordTime(attempt)));
  container.append(facts);

  if (attempt.error) container.append(node("p", "attempt-error", String(attempt.error)));
}

function renderPlan() {
  const sniper = state.sniper || {};
  const wallet = sniper.wallet && typeof sniper.wallet === "object" ? sniper.wallet : {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const quote = currentQuote();
  const profile = executionProfile();
  const chain = currentChain();
  const slot = String(plan.wallet_slot || wallet.slot || "");

  text("plan-profile", profile.name);
  text("plan-profile-badge", String(profile.id || "DEFAULT").toUpperCase());
  text("plan-chain", chain.id ? `${chain.name} · ${chain.id}` : chain.name);
  text("plan-quote-symbol", quote.symbol);
  text("plan-quote-token", shortAddress(quote.address));
  el("plan-quote-token").title = quote.address;
  text("plan-quote-decimals", String(quote.decimals));
  text("amount-unit", quote.symbol);
  text("limit-unit", quote.symbol);
  text("plan-wallet", slot || "未配置");
  text("plan-address", shortAddress(wallet.address));
  el("plan-address").title = wallet.address || "";
  text("plan-balance", formatQuote(wallet.quote_balance_raw, wallet));
  const nonce = wallet.reserved_nonce ?? wallet.pending_nonce;
  text("plan-nonce", nonce === undefined || nonce === null ? "-" : String(nonce));

  const settingsFingerprint = JSON.stringify([
    quote.symbol,
    quote.decimals,
    integerString(plan.amount_in_raw),
    integerString(plan.min_amount_out_raw),
    integerString(plan.session_spend_limit_raw),
  ]);
  if (!state.settingsDirty && settingsFingerprint !== state.settingsFingerprint) {
    const decimals = currentQuote().decimals;
    el("amount-in").value = formatUnits(plan.amount_in_raw, decimals, decimals) === "-" ? "" : formatUnits(plan.amount_in_raw, decimals, decimals);
    el("min-amount-out").value = plan.min_amount_out_raw === undefined || plan.min_amount_out_raw === null ? "" : integerString(plan.min_amount_out_raw);
    el("session-spend-limit").value = formatUnits(plan.session_spend_limit_raw, decimals, decimals) === "-" ? "" : formatUnits(plan.session_spend_limit_raw, decimals, decimals);
    state.settingsFingerprint = settingsFingerprint;
  }
}

function renderProfiles() {
  const sniper = state.sniper || {};
  const current = executionProfile();
  const catalog = profileCatalog();
  const select = el("profile-select");
  const previous = select.value;
  const catalogFingerprint = JSON.stringify([current.id, catalog]);
  if (catalogFingerprint !== state.profileCatalogFingerprint) {
    select.replaceChildren();
    if (!catalog.length) {
      const option = node("option", "", current.name || "默认配置");
      option.value = current.id || "";
      select.append(option);
    } else {
      catalog.forEach((item) => {
        const details = [item.platform, item.protocol, item.quoteSymbol].filter(Boolean);
        const option = node("option", "", `${item.label || item.id}${details.length ? ` · ${details.join(" / ")}` : ""}`);
        option.value = item.id;
        select.append(option);
      });
    }
    state.profileCatalogFingerprint = catalogFingerprint;
    const availableAfterBuild = [...select.options].map((item) => item.value);
    const desired = state.profileSelectionDirty && availableAfterBuild.includes(previous) ? previous : current.id;
    if (availableAfterBuild.includes(desired)) select.value = desired;
  }

  const available = [...select.options].map((item) => item.value);

  const armed = Boolean(sniper.armed);
  const actionBusy = Boolean(state.action);
  select.disabled = !state.loaded || armed || actionBusy || !available.some(Boolean);
  const changed = Boolean(select.value) && select.value !== current.id;
  const button = el("switch-profile");
  button.textContent = state.action === "profile" ? "切换中..." : "切换";
  button.disabled = select.disabled || !changed;

  const feedback = el("profile-feedback");
  feedback.className = state.profileTone ? `form-feedback ${state.profileTone}` : "form-feedback";
  if (state.profileMessage) {
    feedback.textContent = state.profileMessage;
  } else if (armed) {
    feedback.textContent = "终端已启动。先 STOP，才能切换平台 Profile。";
  } else if (catalog.length <= 1) {
    feedback.textContent = "服务端暂未提供其他 Profile。";
  } else if (changed) {
    feedback.textContent = "将切换 Quote、协议、Factory 监听与发现来源。";
  } else {
    feedback.textContent = "只有终端停止时才能切换 Profile。";
  }
}

function renderPool() {
  const sniper = state.sniper || {};
  const factory = currentFactoryWatch();
  const hasFactoryState = Object.keys(factory).length > 0;
  const pool = sniper.pool_index && typeof sniper.pool_index === "object" ? sniper.pool_index : {};
  const profile = sniper.profile && typeof sniper.profile === "object" ? sniper.profile : {};
  const adapters = Array.isArray(profile.route_adapters) ? profile.route_adapters : [];
  const routeOrder = Array.isArray(profile.route_order)
    ? profile.route_order.map(String)
    : (Array.isArray((sniper.plan || {}).route_order) ? sniper.plan.route_order.map(String) : []);
  const quote = currentQuote();
  const renderFingerprint = JSON.stringify([
    factory,
    pool,
    adapters,
    routeOrder,
    quote,
    state.loaded,
    sniper.armed,
    sniper.preheated,
    sniper.preheating,
    state.action,
    state.factoryMessage,
    state.factoryTone,
    Math.floor(Date.now() / 30_000),
  ]);
  if (renderFingerprint === state.factoryRenderFingerprint) return;
  state.factoryRenderFingerprint = renderFingerprint;
  const status = normalizedState(factory.status);
  const statusNode = el("pool-status");
  const candidateList = el("pool-candidates");
  candidateList.replaceChildren();

  if (!hasFactoryState) {
    statusNode.className = "pool-status pool-idle";
    statusNode.textContent = "等待平台数据";
    text("pool-count", "0 / ?");
    text("pool-liquid-count", "未知");
    text("router-count", `${routeOrder.map((item) => item.toUpperCase()).join(" → ") || "服务端默认"} / ${quote.symbol}`);
    text("pool-block", pool.last_block === undefined || pool.last_block === null ? "-" : String(pool.last_block));
    text("pool-updated", relativeTime(pool.last_updated_at_ms));
    const legacyFactory = Array.isArray(pool.factories) ? pool.factories[0] : "";
    const legacyRouter = Array.isArray(pool.routers) ? pool.routers[0] : "";
    setAddress("factory-address", "");
    setAddress("factory-deployer", "");
    setAddress("factory-router", legacyRouter);
    setAddress("factory-pool-factory", legacyFactory);
    setAddress("factory-position-manager", "");
    setAddress("factory-locker", "");
    text("factory-auto-verified", "等待 ARM");
    text("factory-codehash", "-");
    text("factory-deployed-block", "-");
    text("factory-verified-block", "-");
    text("factory-creation-tx", "-");
    text("factory-fingerprint", "-");

    adapters.forEach((adapter) => {
      const item = adapter && typeof adapter === "object" ? adapter : {};
      const enabled = item.enabled === true;
      const ready = item.live_ready === true;
      const protocol = String(item.protocol || "route").toUpperCase();
      const row = node("article", `pool-candidate route-adapter${enabled ? "" : " disabled"}`);
      const identity = node("div");
      identity.append(node("strong", "", `${protocol} · ${enabled ? "已启用" : "未启用"}`));
      identity.append(node("small", "", String(item.note || item.discovery || "等待服务端能力说明")));
      row.append(identity, node("span", `candidate-liquidity${ready ? " ready" : ""}`, ready ? "LIVE READY" : "DISABLED"));
      candidateList.append(row);
    });
    if (!candidateList.childElementCount) {
      candidateList.append(node("p", "panel-empty", "服务端尚未提供 Factory Watch；手动 CA 与现有路由能力仍可使用。"));
    }
    const action = el("factory-action");
    action.hidden = true;
    action.disabled = true;
    el("factory-advanced-actions").hidden = true;
    const actionFeedback = el("factory-action-feedback");
    actionFeedback.className = "form-feedback";
    actionFeedback.textContent = "服务端返回 Factory 后，将在 ARM 时自动验链并锁定；开盘无需点击。";
    const message = el("pool-error");
    message.className = pool.last_error ? "pool-message error" : "pool-message";
    message.textContent = pool.last_error
      ? String(pool.last_error)
      : `等待平台发现数据；当前 Profile 路由为 ${routeOrder.join(" → ") || "服务端默认"} / ${quote.symbol}。`;
    return;
  }

  const autoVerified = factoryAutoVerified(factory);
  statusNode.className = `pool-status factory-${autoVerified ? "confirmed" : status}`;
  statusNode.textContent = autoVerified ? "AUTO VERIFIED" : (POOL_LABELS[status] || status);
  const verification = factory.verification && typeof factory.verification === "object" ? factory.verification : {};
  const evidence = [...new Set((Array.isArray(verification.evidence) ? verification.evidence : []).map(String).filter(Boolean))];
  const required = [...new Set((Array.isArray(verification.required) ? verification.required : []).map(String).filter(Boolean))];
  text("pool-count", `${evidence.length} / ${required.length || "?"}`);
  text("pool-liquid-count", factory.launch_enabled === true ? "YES" : (factory.launch_enabled === false ? "NO" : "未知"));
  const protocol = String(factory.protocol || routeOrder[0] || "").toUpperCase();
  const factoryQuote = String(factory.quote_symbol || quote.symbol || "");
  const fee = finiteNumber(factory.fee_bps);
  text("router-count", `${protocol || "-"} / ${factoryQuote || "-"}${fee === null ? "" : ` · ${fee} bps`}`);
  text("pool-block", factory.last_event_block === undefined || factory.last_event_block === null ? "-" : String(factory.last_event_block));
  text("pool-updated", relativeTime(factory.last_event_at_ms));

  const explorer = safeHttpUrl(factory.explorer_url);
  setAddress("factory-address", factory.address, explorer);
  setAddress("factory-deployer", factory.deployer);
  setAddress("factory-router", factory.router);
  setAddress("factory-pool-factory", factory.pool_factory);
  setAddress("factory-position-manager", factory.position_manager);
  setAddress("factory-locker", factory.locker);
  const codehash = String(factory.codehash || factory.code_hash || factory.runtime_codehash || verification.codehash || verification.code_hash || "").trim();
  const verifiedBlock = factory.verified_block ?? factory.verification_block ?? factory.verified_at_block ?? verification.verified_block;
  const creationTx = String(factory.creation_tx || factory.creation_tx_hash || factory.creation_transaction || verification.creation_tx || verification.creation_tx_hash || "").trim();
  const fingerprint = String(factory.fingerprint || factory.factory_fingerprint || verification.fingerprint || "").trim();
  text("factory-auto-verified", autoVerified ? "YES · 已自动锁定" : "等待 ARM 自动验链");
  text("factory-codehash", codehash ? shortAddress(codehash) : "-");
  el("factory-codehash").title = codehash;
  text("factory-deployed-block", factory.deployed_block === undefined || factory.deployed_block === null || factory.deployed_block === "" ? "-" : String(factory.deployed_block));
  text("factory-verified-block", verifiedBlock === undefined || verifiedBlock === null || verifiedBlock === "" ? "-" : String(verifiedBlock));
  text("factory-creation-tx", creationTx ? shortAddress(creationTx) : "-");
  el("factory-creation-tx").title = creationTx;
  text("factory-fingerprint", fingerprint ? shortAddress(fingerprint) : "-");
  el("factory-fingerprint").title = fingerprint;

  const evidenceOrder = [...new Set([...required, ...evidence])];
  evidenceOrder.forEach((key) => {
    const present = evidence.includes(key);
    const requiredItem = required.includes(key);
    const row = node("article", `pool-candidate factory-evidence${present ? "" : " missing"}`);
    const identity = node("div");
    identity.append(node("strong", "", FACTORY_EVIDENCE_LABELS[key] || key));
    identity.append(node("small", "", requiredItem ? "自动验链门禁" : "辅助佐证"));
    row.append(identity, node("span", `candidate-liquidity${present ? " ready" : ""}`, present ? "VERIFIED" : "MISSING"));
    candidateList.append(row);
  });
  if (!candidateList.childElementCount) {
    candidateList.append(node("p", "panel-empty", "服务端尚未返回 Factory 佐证；ARM 会 fail-closed，不会锁定未知合约。"));
  }

  const address = String(factory.address || "").trim();
  const action = el("factory-action");
  const advanced = el("factory-advanced-actions");
  const canRevoke = isAddress(address) && autoVerified;
  const running = Boolean(sniper.armed || sniper.preheated || sniper.preheating);
  advanced.hidden = !canRevoke;
  action.hidden = !canRevoke;
  action.disabled = !canRevoke || !state.loaded || running || Boolean(state.action);
  action.dataset.address = address;
  action.dataset.confirmed = "false";
  action.title = address;
  action.textContent = state.action === "factory"
    ? "提交中..."
    : (running ? "STOP 后可撤销" : "撤销自动锁定");

  const actionFeedback = el("factory-action-feedback");
  actionFeedback.className = state.factoryTone ? `form-feedback ${state.factoryTone}` : "form-feedback";
  actionFeedback.textContent = state.factoryMessage || (
    autoVerified
      ? "Factory 已由 ARM 自动验链并锁定；开盘无需点击。撤销仅用于 STOP 状态下的应急处置。"
      : (status === "candidate"
        ? "无需人工确认：ARM 时服务端会校验创建交易、Runtime Codehash 与链上状态，通过后自动锁定。"
        : "等待 Factory 候选；ARM 会执行自动验链。")
  );

  const message = el("pool-error");
  message.className = factory.error ? "pool-message error" : "pool-message";
  message.textContent = factory.error
    ? String(factory.error)
    : `${autoVerified ? "已自动锁定" : "等待 ARM 自动验链"} · ${protocol || "协议未知"} / ${factoryQuote || "Quote 未知"}。开盘无需点击；执行仍受 Profile、minOut 与会话预算约束。`;
}

function renderLaunchWatch() {
  const sniper = state.sniper || {};
  const launch = currentLaunchWatch();
  const candidates = launchCandidates();
  const locked = String(launch.locked_token || "").trim();
  const container = el("launch-candidates");
  const current = firstLaunchTarget();
  const currentState = normalizedState(current && current.classification);
  const officialXLocked = candidateMatchedOfficialX(current);
  const lockedAttemptState = targetAttemptState(locked);
  text("launch-candidate-count", String(candidates.length));
  text(
    "launch-stream-summary",
    locked
      ? (lockedAttemptState === "reverted"
        ? `目标保留 · 上一笔已回滚 · ${shortAddress(locked)}`
        : `${officialXLocked ? "官方 X 目标" : "目标"}已锁定 · ${shortAddress(locked)}`)
      : (candidates.length ? `${candidates.length} 条发现记录 · 等待自动门禁` : "默认收起，只记录平台发现"),
  );
  const renderFingerprint = JSON.stringify([
    launch,
    state.loaded,
    sniper.live_mode,
    sniper.armed,
    sniper.ready,
    state.action,
    state.launchMessage,
    state.launchTone,
    state.orders,
    Math.floor(Date.now() / 30_000),
  ]);
  if (renderFingerprint === state.launchRenderFingerprint) return;
  state.launchRenderFingerprint = renderFingerprint;
  container.replaceChildren();

  const policyLabels = {
    first_confirmed_non_test: "首个已确认的非测试币",
    first_operator_confirmed_non_test: "首个经人工确认的非测试币",
    first_factory_event_plus_operator_or_official_x: "Factory 自动锁定 + 非 TEST + 官方 X CA",
    first_auto_verified_factory_non_test_official_x: "Factory 自动锁定 + 非 TEST + 官方 X CA",
    first_eligible: "首个可执行候选币",
    manual_only: "仅手动确认",
  };
  const policy = normalizedState(launch.policy, "first_confirmed_non_test");
  text("launch-watch-policy", policyLabels[policy] || String(launch.policy || "Factory 自动锁定 + 非 TEST + 官方 X CA"));
  text("launch-watch-lock", locked ? `已锁定 ${shortAddress(locked)}` : "尚未锁定目标");
  el("launch-watch-lock").title = locked;

  const statusNode = el("launch-watch-state");
  const statusClass = lockedAttemptState === "reverted"
    ? "reverted"
    : (lockedAttemptState === "failed"
      ? "failed"
      : (locked || currentState === "confirmed"
        ? "confirmed"
        : (["candidate", "test", "rejected"].includes(currentState) ? currentState : "idle")));
  statusNode.className = `attempt-state state-${statusClass}`;
  statusNode.textContent = lockedAttemptState === "reverted"
    ? "已回滚 · 锁保留"
    : (lockedAttemptState === "failed"
      ? "执行失败 · 锁保留"
      : (locked ? "目标已锁定" : "等待发现"));

  if (!candidates.length) {
    container.append(node("p", "panel-empty", "等待 Factory 发出第一个代币事件。TEST 只记录，不会自动买入。"));
  } else {
    candidates.slice(0, 10).forEach((candidate) => {
      const classification = normalizedState(candidate.classification);
      const address = String(candidate.token_address || "").trim();
      const name = String(candidate.name || "未命名代币");
      const symbol = String(candidate.symbol || "").trim();
      const eligible = candidate.execution_eligible === true;
      const lockedTarget = Boolean(locked && address && locked.toLowerCase() === address.toLowerCase());
      const officialX = candidateMatchedOfficialX(candidate);
      const candidateAttemptState = targetAttemptState(address);
      const rowClasses = ["launch-candidate", `classification-${classification}`];
      if (officialX) rowClasses.push("official-x-hit");
      if (lockedTarget) rowClasses.push("locked-target");
      if (lockedTarget && ["reverted", "failed"].includes(candidateAttemptState)) rowClasses.push("attempt-failed");
      const row = node("article", rowClasses.join(" "));

      const heading = node("div", "launch-candidate-heading");
      const identity = node("div", "launch-token-identity");
      identity.append(node("strong", "", symbol ? `${name} · ${symbol}` : name));
      const addressNode = node("small", "", shortAddress(address));
      addressNode.title = address;
      identity.append(addressNode);
      const badgeLabel = lockedTarget && candidateAttemptState === "reverted"
        ? "已回滚 · 锁保留"
        : (lockedTarget && candidateAttemptState === "failed"
          ? "执行失败 · 锁保留"
          : (officialX && (classification === "confirmed" || lockedTarget)
            ? "X 命中 · 已入队"
            : (lockedTarget ? "目标已锁定" : (CLASSIFICATION_LABELS[classification] || classification))));
      heading.append(identity, node("span", `classification-badge classification-${classification}`, badgeLabel));
      row.append(heading);

      const facts = node("dl", "launch-candidate-facts");
      const protocol = String(candidate.protocol || "-").toUpperCase();
      const candidateQuote = String(candidate.quote_symbol || "-");
      const fee = finiteNumber(candidate.fee_bps);
      appendFact(facts, "协议 / Quote", `${protocol} / ${candidateQuote}${fee === null ? "" : ` · ${fee} bps`}`);
      appendFact(facts, "区块", candidate.block_number === undefined || candidate.block_number === null ? "-" : String(candidate.block_number));
      appendFact(facts, "Factory", shortAddress(candidate.factory_address), candidate.factory_address || "");
      appendFact(facts, "Pool", shortAddress(candidate.pool_address), candidate.pool_address || "");
      appendFact(facts, "发现", relativeTime(candidate.detected_at_ms), preciseTime(candidate.detected_at_ms));
      appendFact(facts, "交易", shortAddress(candidate.tx_hash), candidate.tx_hash || "");
      row.append(facts);

      const reasons = Array.isArray(candidate.classification_reasons)
        ? candidate.classification_reasons.map(String).filter(Boolean)
        : [];
      const footer = node("div", "launch-candidate-footer");
      const reasonList = node("div", "classification-reasons");
      if (classification === "test") {
        reasonList.append(node("span", "reason-chip test", "TEST · 已拦截，不会自动买入"));
      }
      if (classification === "candidate" && eligible) {
        reasonList.append(node("span", "reason-chip auto-wait", "AUTO WAIT · 等待官方 X CA"));
      }
      if (officialX && (classification === "confirmed" || lockedTarget)) {
        const officialXMessage = candidateAttemptState === "reverted"
          ? "官方 X 已匹配 · 上一笔已回滚"
          : (candidateAttemptState === "failed" ? "官方 X 已匹配 · 上一笔执行失败" : "官方 X 已匹配 · 服务端自动入队");
        reasonList.append(node("span", "reason-chip official-x", officialXMessage));
      }
      if (lockedTarget && candidateAttemptState === "reverted") {
        reasonList.append(node("span", "reason-chip blocked", "上一笔已链上回滚 · 首币锁保留"));
      } else if (lockedTarget && candidateAttemptState === "failed") {
        reasonList.append(node("span", "reason-chip blocked", "上一笔执行失败 · 首币锁保留"));
      }
      reasons.slice(0, 5).forEach((reason) => reasonList.append(node("span", "reason-chip", CLASSIFICATION_REASON_LABELS[reason] || reason)));
      if (candidate.blocked_reason) reasonList.append(node("span", "reason-chip blocked", String(candidate.blocked_reason)));
      if (!reasonList.childElementCount) {
        reasonList.append(node("span", "reason-chip", "等待更多自动门禁"));
      }
      footer.append(reasonList);
      row.append(footer);
      container.append(row);
    });
  }

  const feedback = el("launch-feedback");
  feedback.className = state.launchTone ? `panel-message ${state.launchTone}` : "panel-message";
  feedback.textContent = state.launchMessage || (
    locked
      ? (lockedAttemptState === "reverted"
        ? `上一笔真实交易已回滚；首币目标 ${shortAddress(locked)} 仍保留，后续候选不会替换它。`
        : `首币目标已锁定为 ${shortAddress(locked)}，重复候选不会替换它。`)
      : "Factory 自动锁定、非 TEST 元数据与官方 X CA 匹配后，服务端自动入队；开盘无需点击。唯一的应急入口是页面顶部手工 CA。"
  );
}

function renderPreview() {
  const sniper = state.sniper || {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const quote = currentQuote();
  const capabilities = profileCapabilities();
  const quoteEnabled = plan.quote === true || capabilities.quote === true;
  const gasEnabled = plan.estimate_gas === true || capabilities.estimate_gas === true || capabilities.simulation === true;
  const preview = sniper.preview && typeof sniper.preview === "object" ? sniper.preview : {};
  const hasPreview = Object.keys(preview).length > 0;

  text("preview-quote-token", `${quote.symbol} · ${quote.decimals} decimals`);
  text("preview-quote-state", quoteEnabled ? "服务端已启用" : "未接入 · 直发");
  text("preview-gas-state", gasEnabled ? "服务端已启用" : "未接入 · 固定上限");
  text("preview-min-out", integerString(plan.min_amount_out_raw, "-"));

  const status = el("preview-status");
  status.className = quoteEnabled || gasEnabled || hasPreview
    ? "capability-mark capability-partial"
    : "capability-mark capability-direct";
  status.textContent = quoteEnabled || gasEnabled || hasPreview ? "PARTIAL" : "DIRECT";

  const message = el("preview-message");
  if (hasPreview) {
    const output = preview.amount_out_raw ?? preview.expected_amount_out_raw;
    message.textContent = output === undefined
      ? "服务端返回了预览状态，但没有提供可展示的输出数量。"
      : `服务端预期输出：${integerString(output, "-")} 个目标币原始单位。`;
  } else if (!quoteEnabled && !gasEnabled) {
    message.textContent = "当前 Profile 不调用 quote 或 estimateGas；这里不会伪造价格、滑点或模拟结果。提交时仍以 minOut 作为输出硬下限。";
  } else {
    message.textContent = "能力已由服务端声明；实际结果会在状态接口返回后显示。";
  }
}

function renderGuards() {
  const sniper = state.sniper || {};
  const plan = sniper.plan && typeof sniper.plan === "object" ? sniper.plan : {};
  const profile = sniper.profile && typeof sniper.profile === "object" ? sniper.profile : {};
  const capabilities = profileCapabilities();
  const live = sniper.live_mode === true;
  const quote = currentQuote();
  const limit = asBigInt(plan.session_spend_limit_raw);
  const spent = asBigInt(plan.session_spent_raw) || 0n;
  const minimum = asBigInt(plan.min_amount_out_raw);
  const routes = Array.isArray(profile.route_order)
    ? profile.route_order.map(String)
    : (Array.isArray(plan.route_order) ? plan.route_order.map(String) : []);
  const adapters = Array.isArray(profile.route_adapters) ? profile.route_adapters : [];
  const routeReady = !adapters.length || routes.every((route) => adapters.some((adapter) => (
    String(adapter.protocol || "").toLowerCase() === route.toLowerCase()
    && adapter.enabled === true
    && adapter.live_ready === true
  )));
  const remaining = limit === null ? null : (limit > spent ? limit - spent : 0n);
  const usage = limit && limit > 0n
    ? Math.min(100, Number((spent * 10_000n) / limit) / 100)
    : 0;

  const dryRun = capabilities.dry_run === true || sniper.dry_run_available === true;
  text("risk-mode", live ? (dryRun ? "LIVE · 可用模拟" : "LIVE · 无 dry-run") : "LIVE 未确认");
  text("risk-route", routes.length ? `${routes.join(" → ")}${routeReady ? " · READY" : " · CHECK"}` : "服务端默认");
  text("risk-min-out", minimum === null ? "未设置" : `${minimum.toString()} raw`);
  text("risk-session", remaining === null
    ? "未返回"
    : `${formatQuote(spent.toString(), plan)} / ${formatQuote(limit.toString(), plan)}`);
  text("risk-broadcast", String(plan.broadcast || "官方 Sequencer 优先，失败时回退 dRPC"));

  const budget = el("risk-session-bar");
  budget.setAttribute("aria-valuenow", String(Math.round(usage)));
  budget.querySelector("span").style.width = `${usage}%`;
  budget.title = remaining === null ? "服务端未返回会话预算" : `剩余 ${formatQuote(remaining.toString(), plan)}`;

  const guarded = live && minimum !== null && minimum >= 1n && limit !== null && limit > 0n && routes.length > 0 && routeReady;
  const status = el("guard-status");
  status.className = guarded ? "guard-mark guard-ready" : "guard-mark guard-check";
  status.textContent = guarded ? "GUARDED" : "CHECK";
  el("guard-title").title = `当前 Quote：${quote.symbol}`;

  const capabilityLabels = [];
  if (capabilities.rpc_pacing === true) capabilityLabels.push("RPC 限速");
  if (capabilities.receipt_reconciliation === true) capabilityLabels.push("回执对账");
  if (capabilities.preheat === true) capabilityLabels.push("链路预热");
  text("guard-note", `${dryRun ? "当前 Profile 声明模拟能力" : "只有 LIVE，没有 dry-run"}。${capabilityLabels.length ? `已启用：${capabilityLabels.join("、")}。` : ""}会话上限、minOut 与路由白名单由服务端执行；界面不会请求私钥。`);
}

function orderLatency(order) {
  const metadata = order.metadata && typeof order.metadata === "object" ? order.metadata : {};
  const direct = finiteNumber(
    order.broadcast_latency_ms
      ?? order.total_latency_ms
      ?? order.elapsed_ms
      ?? metadata.broadcast_latency_ms
      ?? metadata.total_latency_ms
      ?? metadata.elapsed_ms,
  );
  if (direct !== null) return Math.round(direct);
  const rawStages = recordLatencyStages(order);
  if (rawStages && Object.keys(rawStages).length) {
    const stages = normalizeLatencyStages(rawStages);
    return lastCompletedLatency(stages, "rpc_accepted") ?? lastCompletedLatency(stages);
  }
  return null;
}

function orderCell(className, label, value, title = "") {
  const cell = node("div", `order-cell ${className}`);
  cell.append(node("small", "order-label", label));
  const display = node("span", "order-value", value || "-");
  if (title) display.title = title;
  cell.append(display);
  return cell;
}

function renderOrders() {
  const container = el("order-rows");
  container.replaceChildren();
  const orders = Array.isArray(state.orders) ? state.orders.filter((order) => order && typeof order === "object") : [];
  text("orders-count", `${orders.length} 条`);

  if (!orders.length) {
    container.append(node("p", "panel-empty", "暂无执行记录。"));
    return;
  }

  orders.forEach((order) => {
    const row = node("article", "order-row");
    const orderState = attemptStatus(order);
    const statusCell = node("div", "order-cell order-status-cell");
    statusCell.append(node("small", "order-label", "状态"));
    statusCell.append(node("span", `order-status state-${orderState}`, ATTEMPT_LABELS[orderState] || orderState));
    row.append(statusCell);

    row.append(orderCell("order-source", "来源", sourceLabel(order)));
    row.append(orderCell("order-address", "CA", shortAddress(order.token_address), order.token_address || ""));
    row.append(orderCell("order-amount", "买入", formatQuote(order.amount_in_raw, order)));
    const poolText = order.pool_kind
      ? `${order.pool_kind} · ${shortAddress(order.pool_address)}`
      : (order.pool_address ? shortAddress(order.pool_address) : "等待解析");
    row.append(orderCell("order-pool", "池 / 路由", poolText, order.pool_address || ""));
    const latency = orderLatency(order);
    row.append(orderCell("order-latency", "耗时", latency === null ? "-" : `${latency} ms`));

    const timeCell = orderCell("order-time", "时间 / TX", relativeTime(recordTime(order)));
    if (order.tx_hash) {
      const tx = node("span", "order-value", shortAddress(order.tx_hash));
      tx.title = order.tx_hash;
      timeCell.append(tx);
    }
    row.append(timeCell);
    if (order.error) row.append(node("p", "order-error", String(order.error)));
    container.append(row);
  });
}

function renderPage() {
  renderControlsAndMetrics();
  renderMission();
  renderRadarHandoff();
  renderInterceptGates();
  renderAccounts();
  renderLatency();
  renderAttempt();
  renderPlan();
  renderProfiles();
  renderPool();
  renderLaunchWatch();
  renderPreview();
  renderGuards();
  renderOrders();
}

function retryDelay(response) {
  const retryAfter = response.headers.get("Retry-After");
  const seconds = finiteNumber(retryAfter);
  return seconds === null ? 0 : Math.max(0, seconds * 1_000);
}

async function fetchJson(path, options = {}) {
  const headers = { Accept: "application/json", ...(options.headers || {}) };
  const response = await fetch(path, {
    ...options,
    headers,
    credentials: "same-origin",
    cache: "no-store",
  });
  const payload = await response.json().catch(() => ({}));
  if (response.status === 429) {
    const error = new Error(payload.error || "请求过快，正在降低刷新频率");
    error.rateLimited = true;
    error.retryAfterMs = retryDelay(response);
    throw error;
  }
  if (!response.ok) throw new Error(payload.error || `请求失败（HTTP ${response.status}）`);
  return payload;
}

async function loadStatus({ userInitiated = false } = {}) {
  if (state.pollInFlight) return false;
  state.pollInFlight = true;
  try {
    const payload = await fetchJson("/api/sniper/status");
    state.sniper = payload.sniper && typeof payload.sniper === "object" ? payload.sniper : {};
    state.orders = Array.isArray(payload.orders) ? payload.orders : [];
    state.loaded = true;
    state.connectionError = "";
    state.pollDelayMs = 1_000;
    renderPage();
    return true;
  } catch (error) {
    const message = error instanceof Error ? error.message : "状态读取失败";
    state.connectionError = message;
    if (error && error.rateLimited) {
      state.pollDelayMs = Math.min(16_000, Math.max(error.retryAfterMs || 0, state.pollDelayMs * 2));
    } else {
      state.pollDelayMs = Math.min(8_000, Math.max(2_000, state.pollDelayMs * 2));
    }
    renderControlsAndMetrics();
    if (userInitiated) showToast(message, "error");
    return false;
  } finally {
    state.pollInFlight = false;
  }
}

function schedulePoll(delay = state.pollDelayMs) {
  if (state.pollTimer) window.clearTimeout(state.pollTimer);
  const nextDelay = document.hidden ? Math.max(5_000, delay) : delay;
  state.pollTimer = window.setTimeout(pollOnce, nextDelay);
}

async function pollOnce() {
  await loadStatus();
  schedulePoll();
}

function showToast(message, tone = "") {
  const toast = el("toast");
  toast.textContent = message;
  toast.className = tone ? `toast ${tone}` : "toast";
  toast.hidden = false;
  if (state.toastTimer) window.clearTimeout(state.toastTimer);
  state.toastTimer = window.setTimeout(() => { toast.hidden = true; }, 3_200);
}

async function runAction(name, request, successMessage, onSuccess) {
  if (state.action) return false;
  state.action = name;
  renderPage();
  try {
    const payload = await request();
    if (payload && payload.sniper && typeof payload.sniper === "object") state.sniper = payload.sniper;
    if (payload && Array.isArray(payload.orders)) state.orders = payload.orders;
    if (onSuccess) onSuccess(payload);
    showToast(successMessage, "success");
    await loadStatus();
    return true;
  } catch (error) {
    const message = error instanceof Error ? error.message : "操作失败";
    if (error && error.rateLimited) {
      state.pollDelayMs = Math.min(16_000, Math.max(error.retryAfterMs || 0, state.pollDelayMs * 2));
      schedulePoll(state.pollDelayMs);
    }
    showToast(message, "error");
    if (name === "buy") {
      state.buyMessage = message;
      state.buyTone = "error";
    }
    if (name === "settings") {
      state.settingsMessage = message;
      state.settingsTone = "error";
    }
    if (name === "profile") {
      state.profileMessage = message;
      state.profileTone = "error";
    }
    if (name === "factory") {
      state.factoryMessage = message;
      state.factoryTone = "error";
    }
    if (name === "noxa-execute") {
      state.launchMessage = message;
      state.launchTone = "error";
    }
    return false;
  } finally {
    state.action = "";
    renderPage();
  }
}

async function executeLaunchCandidate(tokenAddress) {
  const address = String(tokenAddress || "").trim();
  const candidate = launchCandidates().find((item) => String(item.token_address || "").toLowerCase() === address.toLowerCase());
  const classification = normalizedState(candidate && candidate.classification);
  if (!isAddress(address) || !candidate || classification !== "candidate" || candidate.execution_eligible !== true) {
    state.launchMessage = "该目标不是服务端标记的可执行候选币。";
    state.launchTone = "error";
    renderLaunchWatch();
    return;
  }
  const sniper = state.sniper || {};
  if (!state.loaded || sniper.live_mode !== true || !sniper.armed || !sniper.ready) {
    state.launchMessage = "先启动并预热终端，再使用应急手动执行。正常自动流程无需点击。";
    state.launchTone = "error";
    renderLaunchWatch();
    return;
  }

  state.launchMessage = `正在应急提交 ${shortAddress(address)}；本次会跳过官方 X 交叉确认...`;
  state.launchTone = "";
  await runAction(
    "noxa-execute",
    () => fetchJson("/api/sniper/noxa/execute", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token_address: address }),
    }),
    "应急手动执行已提交",
    () => {
      state.launchMessage = `应急任务 ${shortAddress(address)} 已进入真实买入队列。`;
      state.launchTone = "success";
    },
  );
}

el("profile-select").addEventListener("change", () => {
  state.profileSelectionDirty = true;
  state.profileMessage = "";
  state.profileTone = "";
  renderProfiles();
});

el("profile-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const sniper = state.sniper || {};
  const profileId = el("profile-select").value;
  if (sniper.armed) {
    state.profileMessage = "先停止终端，再切换 Profile。";
    state.profileTone = "error";
    renderProfiles();
    return;
  }
  if (!profileId || profileId === executionProfile().id) {
    state.profileMessage = "请选择另一个 Profile。";
    state.profileTone = "error";
    renderProfiles();
    return;
  }

  state.profileMessage = "正在切换平台 Profile...";
  state.profileTone = "";
  await runAction(
    "profile",
    () => fetchJson("/api/sniper/profile", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile_id: profileId }),
    }),
    "Profile 已切换",
    () => {
      state.profileSelectionDirty = false;
      state.profileMessage = "Profile 已切换；启动前请核对 Quote、金额与 Factory。";
      state.profileTone = "success";
      state.settingsDirty = false;
      state.settingsFingerprint = "";
    },
  );
});

el("factory-action").addEventListener("click", async () => {
  const sniper = state.sniper || {};
  const factory = currentFactoryWatch();
  const address = String(factory.address || "").trim();
  if (!isAddress(address) || !factoryAutoVerified(factory)) {
    state.factoryMessage = "当前没有可撤销的自动锁定 Factory。";
    state.factoryTone = "error";
    renderPool();
    return;
  }
  if (sniper.armed || sniper.preheated || sniper.preheating) {
    state.factoryMessage = "先 STOP，再执行应急撤销。正常开盘流程无需操作 Factory。";
    state.factoryTone = "error";
    renderPool();
    return;
  }
  const confirmed = false;
  state.factoryMessage = "正在应急撤销 Factory 自动锁定...";
  state.factoryTone = "";
  await runAction(
    "factory",
    () => fetchJson("/api/sniper/noxa/factory", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ address, confirmed }),
    }),
    "Factory 自动锁定已撤销",
    () => {
      state.factoryMessage = "Factory 已降为候选；下次 ARM 会重新自动验链并锁定。";
      state.factoryTone = "success";
    },
  );
});

el("arm").addEventListener("click", async () => {
  const sniper = state.sniper || {};
  if (sniper.ready || state.action) return;
  if (!sniper.armed && state.settingsDirty) {
    state.settingsMessage = "先保存金额，再启动并预热。";
    state.settingsTone = "error";
    renderPage();
    el("amount-in").focus();
    return;
  }
  await runAction(
    "launch",
    async () => {
      if (!sniper.armed) {
        const started = await fetchJson("/api/sniper/start", { method: "POST" });
        if (started.sniper && typeof started.sniper === "object") state.sniper = started.sniper;
        if (Array.isArray(started.orders)) state.orders = started.orders;
        renderPage();
      }
      return fetchJson("/api/sniper/preheat", { method: "POST" });
    },
    sniper.armed ? "执行链路已重新预热" : "终端已启动并预热",
  );
});

el("stop").addEventListener("click", async () => {
  if (!(state.sniper || {}).armed || state.action) return;
  await runAction(
    "stop",
    () => fetchJson("/api/sniper/stop", { method: "POST" }),
    "执行终端已停止",
  );
});

el("preheat").addEventListener("click", async () => {
  await runAction(
    "preheat",
    () => fetchJson("/api/sniper/preheat", { method: "POST" }),
    "执行链路已提交预热",
  );
});

el("refresh").addEventListener("click", async () => {
  if (state.pollTimer) window.clearTimeout(state.pollTimer);
  await loadStatus({ userInitiated: true });
  schedulePoll();
});

el("token-address").addEventListener("input", () => {
  state.buyMessage = "";
  state.buyTone = "";
  renderBuyState();
});

el("buy-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = el("token-address");
  const tokenAddress = input.value.trim();
  const sniper = state.sniper || {};
  if (!sourceEnabled("manual")) {
    state.buyMessage = "当前 Profile 未启用手动 CA 来源。";
    state.buyTone = "error";
    renderBuyState();
    return;
  }
  if (!state.loaded || sniper.live_mode !== true || !sniper.armed || !sniper.ready || state.action) {
    state.buyMessage = !sniper.armed ? "先启动终端，再提交真实买入。" : "执行链路尚未就绪。";
    state.buyTone = "error";
    renderBuyState();
    return;
  }
  if (!/^0x[0-9a-fA-F]{40}$/.test(tokenAddress)) {
    state.buyMessage = "CA 必须是 0x 开头的 40 字节十六进制地址。";
    state.buyTone = "error";
    renderBuyState();
    input.focus();
    return;
  }

  state.buyMessage = "正在提交真实买入...";
  state.buyTone = "";
  const accepted = await runAction(
    "buy",
    () => fetchJson("/api/sniper/buy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token_address: tokenAddress }),
    }),
    "真实买入任务已提交",
    () => {
      state.buyMessage = "真实买入任务已提交。";
      state.buyTone = "success";
    },
  );
  if (accepted) input.value = "";
  renderBuyState();
});

["amount-in", "min-amount-out", "session-spend-limit"].forEach((id) => {
  el(id).addEventListener("input", () => {
    state.settingsDirty = true;
    state.settingsMessage = "参数已修改，保存后用于下一笔真实交易。";
    state.settingsTone = "";
    renderControlsAndMetrics();
  });
});

el("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.loaded || state.action) {
    state.settingsMessage = "读取服务状态后才能保存参数。";
    state.settingsTone = "error";
    renderControlsAndMetrics();
    return;
  }
  try {
    const quote = currentQuote();
    const decimals = quote.decimals;
    const amount = parseUnits(el("amount-in").value, decimals);
    const minimum = parseRawAmount(el("min-amount-out").value);
    const sessionLimit = parseUnits(el("session-spend-limit").value, decimals);
    if (amount <= 0n) throw new Error(`每次买入必须大于 0 ${quote.symbol}`);
    if (minimum < 1n) throw new Error("最小获得至少为 1 个代币原始单位");
    if (sessionLimit < amount) throw new Error("会话支出上限不能小于每次买入金额");

    state.settingsMessage = "正在保存真实交易参数...";
    state.settingsTone = "";
    await runAction(
      "settings",
      () => fetchJson("/api/sniper/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          amount_in_raw: amount.toString(),
          min_amount_out_raw: minimum.toString(),
          session_spend_limit_raw: sessionLimit.toString(),
        }),
      }),
      "真实交易参数已保存",
      () => {
        state.settingsDirty = false;
        state.settingsFingerprint = "";
        state.settingsMessage = "真实交易参数已保存。";
        state.settingsTone = "success";
      },
    );
  } catch (error) {
    state.settingsMessage = error instanceof Error ? error.message : "交易参数无效";
    state.settingsTone = "error";
    renderControlsAndMetrics();
  }
});

document.addEventListener("visibilitychange", () => {
  if (state.pollTimer) window.clearTimeout(state.pollTimer);
  if (document.hidden) {
    schedulePoll(5_000);
  } else {
    pollOnce();
  }
});

window.addEventListener("beforeunload", () => {
  if (state.pollTimer) window.clearTimeout(state.pollTimer);
});

renderLatency();
loadRadarHandoff();
pollOnce();
