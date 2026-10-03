const radarState = {
  filter: "review",
  projects: [],
  counts: { review: 0, prepared: 0, all: 0 },
  loading: true,
  requestInFlight: false,
  pollTimer: null,
  pollMs: 15_000,
  failures: 0,
};

const UTC8_TIME_ZONE = "Asia/Shanghai";
const CHAIN_EXPLORERS = new Map([
  ["robinhoodchain", {
    name: "Robinhood Chain Blockscout",
    tokenBase: "https://robinhoodchain.blockscout.com/token/",
  }],
  ["robinhood", {
    name: "Robinhood Chain Blockscout",
    tokenBase: "https://robinhoodchain.blockscout.com/token/",
  }],
  ["robinhoodchainmainnet", {
    name: "Robinhood Chain Blockscout",
    tokenBase: "https://robinhoodchain.blockscout.com/token/",
  }],
  ["base", {
    name: "BaseScan",
    tokenBase: "https://basescan.org/token/",
  }],
  ["basechain", {
    name: "BaseScan",
    tokenBase: "https://basescan.org/token/",
  }],
  ["basemainnet", {
    name: "BaseScan",
    tokenBase: "https://basescan.org/token/",
  }],
  ["ethereum", {
    name: "Etherscan",
    tokenBase: "https://etherscan.io/token/",
  }],
  ["eth", {
    name: "Etherscan",
    tokenBase: "https://etherscan.io/token/",
  }],
  ["ethereummainnet", {
    name: "Etherscan",
    tokenBase: "https://etherscan.io/token/",
  }],
  ["arbitrum", {
    name: "Arbiscan",
    tokenBase: "https://arbiscan.io/token/",
  }],
  ["arbitrumone", {
    name: "Arbiscan",
    tokenBase: "https://arbiscan.io/token/",
  }],
  ["arb", {
    name: "Arbiscan",
    tokenBase: "https://arbiscan.io/token/",
  }],
  ["bnbchain", {
    name: "BscScan",
    tokenBase: "https://bscscan.com/token/",
  }],
  ["bnb", {
    name: "BscScan",
    tokenBase: "https://bscscan.com/token/",
  }],
  ["bnbsmartchain", {
    name: "BscScan",
    tokenBase: "https://bscscan.com/token/",
  }],
  ["bsc", {
    name: "BscScan",
    tokenBase: "https://bscscan.com/token/",
  }],
  ["binancesmartchain", {
    name: "BscScan",
    tokenBase: "https://bscscan.com/token/",
  }],
]);
const KNOWN_PLATFORM_URLS = new Map([
  ["noxa", "https://noxa.fi/"],
  ["noxa launchpad", "https://noxa.fi/"],
  ["flap", "https://flap.sh/"],
  ["flap.sh", "https://flap.sh/"],
  ["bankr", "https://bankr.bot/"],
  ["bankr bot", "https://bankr.bot/"],
  ["pump.fun", "https://pump.fun/"],
  ["pump fun", "https://pump.fun/"],
  ["ape.store", "https://ape.store/"],
  ["ape store", "https://ape.store/"],
  ["uniswap", "https://app.uniswap.org/"],
  ["virtuals", "https://app.virtuals.io/"],
  ["virtuals protocol", "https://app.virtuals.io/"],
]);

const EVIDENCE_LABELS = {
  official_account: "项目方 / 平台官方发布",
  important_account: "行业重点人物发布",
  project_self_announcement: "项目方自述发币安排",
  official_x: "官方 X 信号",
  launch_time: "出现发币时间",
  launch_intent: "明确发币意图",
  launch_keyword: "出现发币关键词",
  website: "发现项目官网",
  website_url: "发现项目官网",
  contract_address: "发现 CA",
  token_address: "发现 CA",
  chain: "提及目标链",
  platform: "提及发射平台",
  symbol: "出现代币符号",
  cashtag: "出现代币符号",
};

const RISK_EVIDENCE_LABELS = {
  account_compromised: "官方账号疑似被盗",
  fake_token_warning: "官方假币 / 诈骗警告",
  official_disavowal: "官方否认与代币有关",
  post_removed: "相关发币帖已删除",
  do_not_interact_warning: "官方警告不要交互",
};

const byId = (id) => document.getElementById(id);

function safeHttpUrl(value) {
  try {
    const url = new URL(String(value || ""));
    if (!["http:", "https:"].includes(url.protocol)) return "";
    return url.href;
  } catch {
    return "";
  }
}

function textNode(tag, className, value) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.textContent = String(value ?? "");
  return element;
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function timestampMs(value) {
  if (value === null || value === undefined || value === "") return 0;
  if (typeof value === "string" && !/^\d+(?:\.\d+)?$/.test(value.trim())) {
    const parsed = Date.parse(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }
  const numeric = Number(value);
  if (!Number.isFinite(numeric) || numeric <= 0) return 0;
  return numeric < 1_000_000_000_000 ? numeric * 1_000 : numeric;
}

function normalizedContractAddresses(project) {
  const values = [
    ...asArray(project.contract_addresses),
    project.token_address,
    project.contract_address,
    project.ca,
  ];
  const addresses = [];
  const seen = new Set();
  values.forEach((value) => {
    const object = asObject(value);
    const raw = String(
      object.address
      || object.contract_address
      || object.token_address
      || object.ca
      || value
      || "",
    ).trim();
    if (!raw || raw === "[object Object]") return;
    const candidates = /^0x[0-9a-fA-F]{40}$/.test(raw)
      ? [raw]
      : raw.split(/[\s,;]+/).map((item) => item.trim()).filter(Boolean);
    candidates.forEach((address) => {
      if (address.length > 256) return;
      const key = /^0x[0-9a-fA-F]{40}$/.test(address)
        ? address.toLowerCase()
        : address;
      if (seen.has(key)) return;
      seen.add(key);
      addresses.push(address);
    });
  });
  return addresses;
}

function normalizedLaunchPrecision(value, launchTimeText, launchAt) {
  const precision = String(value || "unknown").trim().toLowerCase();
  if (!launchAt) return "unknown";
  const raw = String(launchTimeText || "").trim();
  if (!["official_exact", "official_window"].includes(precision)) {
    return precision || "inferred";
  }
  const relativeOrAmbiguous = (
    /\b(?:tomorrow|today|tonight|later)\b|明天|今天|今晚|稍后/i.test(raw)
    || /\b\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)\b/i.test(raw)
    || /\b(?:ET|EST|EDT)\b/i.test(raw)
  );
  const explicitUtcOffset = (
    /\b(?:UTC|GMT)\s*(?:[+-]\s*\d{1,2}(?::?\d{2})?)?\b/i.test(raw)
    || /T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})\b/i.test(raw)
    || /\b\d{2}:\d{2}(?::\d{2})?\s*[+-]\d{2}:?\d{2}\b/i.test(raw)
  );
  return raw && explicitUtcOffset && !relativeOrAmbiguous
    ? precision
    : "inferred";
}

function normalizedStringList(...values) {
  const result = [];
  values.flatMap(asArray).forEach((value) => {
    const label = typeof value === "string"
      ? value.trim()
      : String(asObject(value).label || asObject(value).name || "").trim();
    if (label && !result.includes(label)) result.push(label);
  });
  return result;
}

function evidenceText(value) {
  const raw = String(value || "").trim();
  return EVIDENCE_LABELS[raw.toLowerCase()] || raw.replaceAll("_", " ");
}

function normalizeThirdPartyEvidence(value) {
  const item = asObject(value);
  if (!Object.keys(item).length) return null;
  return {
    handle: String(item.handle || item.author || item.source_account || ""),
    post_url: String(item.post_url || item.url || item.source_url || ""),
    summary: String(item.summary || item.text || item.description || "提及即将发币"),
    posted_at_ms: timestampMs(
      item.source_posted_at
      || item.posted_at_ms
      || item.posted_at
      || item.created_at_ms
      || item.seen_at
      || item.last_seen_at,
    ),
    source_kind: String(item.source_kind || "third_party").toLowerCase(),
    provider: String(item.provider || item.source_provider || ""),
  };
}

function riskLabelsFor(project) {
  const explicit = normalizedStringList(
    project.risk_labels,
    project.risk_tags,
    project.risks,
    project.risk_flags,
  ).map((value) => (
    RISK_EVIDENCE_LABELS[value.toLowerCase()]
    || value.replaceAll("_", " ")
  ));
  const evidenceRisks = asArray(project.evidence)
    .map((value) => String(value || "").trim().toLowerCase())
    .filter((value) => value.startsWith("risk_signal:"))
    .map((value) => (
      RISK_EVIDENCE_LABELS[value.slice("risk_signal:".length)]
      || `风险信号 · ${value.slice("risk_signal:".length).replaceAll("_", " ")}`
    ));
  const corpus = [
    project.name,
    project.title,
    project.summary,
    project.description,
    project.reason,
    project.stage,
    ...asArray(project.evidence),
  ].map((value) => (
    typeof value === "string" ? value : JSON.stringify(value || "")
  )).join(" ");
  const inferred = [];
  const addIf = (pattern, label) => {
    if (pattern.test(corpus) && !inferred.includes(label)) inferred.push(label);
  };
  addIf(
    /\b(fake|counterfeit|impersonat(?:e|ion|or)|scam)\b|假币|冒充|诈骗/i,
    "疑似假币 / 冒充",
  );
  addIf(
    /\b(hack(?:ed|er|ing)?|exploit(?:ed)?)\b|黑客|骇客|攻击事件/i,
    "涉及黑客 / 安全事件",
  );
  addIf(/\brug(?:pull)?\b|跑路|卷款/i, "Rug / 跑路风险");
  addIf(/\b(phish(?:ing)?|drain(?:er)?)\b|钓鱼|盗币/i, "钓鱼 / 盗币风险");
  addIf(/\bhoneypot\b|貔貅/i, "疑似 Honeypot");
  addIf(/\bmalicious\b|恶意合约/i, "恶意合约风险");
  return [...new Set([...explicit, ...evidenceRisks, ...inferred])].slice(0, 6);
}

function showToast(message, tone = "") {
  const toast = byId("radar-toast");
  toast.textContent = message;
  toast.className = `radar-toast${tone ? ` ${tone}` : ""}`;
  toast.hidden = false;
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => {
    toast.hidden = true;
  }, 4_000);
}

async function fetchJson(url, options = {}) {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 12_000);
  try {
    const response = await fetch(url, {
      cache: "no-store",
      credentials: "same-origin",
      ...options,
      headers: {
        Accept: "application/json",
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(options.headers || {}),
      },
      signal: controller.signal,
    });
    let payload = {};
    try {
      payload = await response.json();
    } catch {
      payload = {};
    }
    if (!response.ok) {
      const error = new Error(payload.error || `请求失败（${response.status}）`);
      error.status = response.status;
      throw error;
    }
    return payload;
  } finally {
    window.clearTimeout(timeout);
  }
}

function normalizedStatus(project) {
  if (project.prepared || project.status === "prepared") return "prepared";
  if (project.status === "ignored") return "ignored";
  if (project.status === "expired") return "expired";
  return "review";
}

function normalizeProject(raw) {
  const project = asObject(raw);
  const official = asObject(project.official_x || project.official);
  const expected = asObject(project.expected_launch || project.launch_window);
  const confidence = asObject(project.confidence);
  const sourceKind = String(
    project.source_kind
    || (official.account_mapping_confirmed ? "official" : "")
    || "discovery",
  ).toLowerCase();
  const sourceAccount = String(
    project.source_account
    || project.handle
    || (sourceKind === "official" ? official.handle : "")
    || "",
  );
  const sourceUrl = String(
    project.source_url
    || project.post_url
    || project.x_url
    || (sourceKind === "official" ? official.post_url || official.url : "")
    || "",
  );
  const sourceSummary = String(
    project.summary
    || project.description
    || official.summary
    || official.text
    || "",
  );
  const sourcePostedAt = timestampMs(
    project.source_posted_at
    || official.posted_at_ms
    || official.posted_at
    || official.created_at_ms
    || project.source_created_at
    || project.first_seen_at,
  );
  let thirdPartyEvidence = asArray(
    project.third_party_evidence || project.third_party,
  ).map(normalizeThirdPartyEvidence).filter(Boolean);
  if (!thirdPartyEvidence.length) {
    thirdPartyEvidence = asArray(project.source_posts || project.sources)
      .map(normalizeThirdPartyEvidence)
      .filter((item) => item && item.source_kind === "third_party");
  }
  if (!thirdPartyEvidence.length && sourceKind === "third_party") {
    thirdPartyEvidence = [{
      handle: sourceAccount,
      post_url: sourceUrl,
      summary: sourceSummary || "提及即将发币",
      posted_at_ms: sourcePostedAt,
      source_kind: sourceKind,
      provider: String(project.source_provider || project.source || ""),
    }];
  }
  const launchAt = timestampMs(
    expected.start_at_ms
    || project.expected_start_at_ms
    || project.launch_at
    || project.scheduled_at,
  );
  const launchTimeText = String(
    expected.original_text
    || expected.raw_text
    || project.launch_time_text
    || project.launch_time_source
    || "",
  ).trim();
  const chain = String(project.chain || "链待确认");
  const platform = String(project.platform || project.launchpad || "平台待确认");
  const contractAddresses = normalizedContractAddresses(project);
  const tokenAddress = contractAddresses[0] || "";
  const evidenceKeys = asArray(project.evidence)
    .filter((value) => typeof value === "string")
    .filter((value) => !String(value).toLowerCase().startsWith("risk_signal:"))
    .map(evidenceText)
    .filter(Boolean);
  const signals = normalizedStringList(
    confidence.reasons,
    project.reasons,
    evidenceKeys,
    project.reason ? [project.reason] : [],
  );
  const missing = normalizedStringList(confidence.missing, project.missing);
  if (!missing.length) {
    if (sourceKind !== "official") missing.push("等待第一方账号确认");
    if (!launchAt) missing.push("缺少明确发币时间");
    if (!contractAddresses.length) missing.push("等待 CA");
    if (!project.chain) missing.push("链待确认");
  }
  const officialHandle = String(
    official.handle
    || project.official_handle
    || (sourceKind === "official" ? sourceAccount : ""),
  );
  const officialPostUrl = String(
    official.post_url
    || official.url
    || (sourceKind === "official" ? sourceUrl : ""),
  );
  const officialSummary = String(
    official.summary
    || official.text
    || (sourceKind === "official" ? sourceSummary : ""),
  );
  const normalized = {
    ...project,
    id: String(project.id || project.project_id || ""),
    name: String(project.name || project.project_name || officialHandle || "未命名项目"),
    symbol: String(project.symbol || ""),
    description: sourceSummary,
    stage: String(project.stage || "watching").toLowerCase(),
    source: {
      kind: sourceKind,
      provider: String(project.source_provider || project.source || ""),
      handle: sourceAccount,
      post_url: sourceUrl,
      summary: sourceSummary,
      posted_at_ms: sourcePostedAt,
    },
    official_x: {
      handle: officialHandle,
      account_url: String(official.account_url || official.profile_url || ""),
      post_url: officialPostUrl,
      posted_at_ms: timestampMs(
        project.source_posted_at
        || official.posted_at_ms
        || official.posted_at
        || official.created_at_ms
        || (sourceKind === "official" ? sourcePostedAt : 0),
      ),
      summary: officialSummary,
      account_mapping_confirmed: Boolean(
        official.account_mapping_confirmed
        ?? project.official_confirmed
        ?? (sourceKind === "official"),
      ),
    },
    third_party_evidence: thirdPartyEvidence,
    expected_launch: {
      start_at_ms: launchAt,
      end_at_ms: timestampMs(
        expected.end_at_ms
        || project.expected_end_at_ms
        || project.launch_end_at,
      ),
      precision: normalizedLaunchPrecision(
        expected.precision
        || project.launch_precision
        || (launchAt && sourceKind === "official" ? "official_exact" : launchAt ? "inferred" : "unknown"),
        launchTimeText,
        launchAt,
      ),
      original_text: launchTimeText,
    },
    chain,
    platform,
    platform_url: String(project.platform_url || project.launchpad_url || ""),
    protocol: String(project.protocol || ""),
    quote_symbol: String(project.quote_symbol || project.quote || "Quote 待确认"),
    website_url: String(project.website_url || project.website || project.official_url || ""),
    token_address: tokenAddress,
    contract_addresses: contractAddresses,
    signals,
    missing,
    status: normalizedStatus(project),
    first_seen_at: timestampMs(project.first_seen_at || project.detected_at),
    updated_at: timestampMs(project.updated_at || project.last_seen_at),
  };
  normalized.risk_labels = riskLabelsFor(normalized);
  return normalized;
}

function formatAbsolute(ms) {
  if (!ms) return "时间待确认（UTC+8）";
  const value = timestampMs(ms);
  if (!value) return "时间待确认（UTC+8）";
  const formatted = new Intl.DateTimeFormat("zh-CN", {
    timeZone: UTC8_TIME_ZONE,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(value));
  return `${formatted} UTC+8`;
}

function formatRelative(ms) {
  const value = timestampMs(ms);
  if (!value) return "待确认";
  const delta = value - Date.now();
  const absolute = Math.abs(delta);
  const prefix = delta >= 0 ? "" : "已过 ";
  if (absolute < 60_000) return delta >= 0 ? "不到 1 分钟" : "刚刚";
  if (absolute < 3_600_000) return `${prefix}${Math.round(absolute / 60_000)} 分钟${delta >= 0 ? "后" : ""}`;
  if (absolute < 86_400_000) return `${prefix}${Math.round(absolute / 3_600_000)} 小时${delta >= 0 ? "后" : ""}`;
  return `${prefix}${Math.round(absolute / 86_400_000)} 天${delta >= 0 ? "后" : ""}`;
}

function formatEventTime(ms) {
  const value = timestampMs(ms);
  return value ? `${formatRelative(value)} · ${formatAbsolute(value)}` : "时间待确认";
}

function formatLaunchWindow(expectedLaunch) {
  const value = asObject(expectedLaunch);
  const start = timestampMs(value.start_at_ms);
  const end = timestampMs(value.end_at_ms);
  if (!start) return formatAbsolute(0);
  if (end > start + 60_000) {
    return `${formatAbsolute(start)} → ${formatAbsolute(end)}`;
  }
  return formatAbsolute(start);
}

function precisionLabel(value) {
  return {
    official_exact: "官方明确时间",
    official_window: "官方时间窗口",
    official_date: "官方仅给日期 · 时刻待核对",
    inferred: "系统解析 · 请核对原文",
    unknown: "时间待确认",
  }[String(value || "").toLowerCase()] || "系统解析 · 请核对原文";
}

function sourceStatusLabel(source) {
  const value = asObject(source);
  if (value.connected) return "实时在线";
  if (value.configured && value.last_success_at) return "降级轮询";
  if (value.configured) return "已配置 · 重连中";
  return "未配置";
}

function officialSourceStatusLabel(official, thirdParty) {
  const value = asObject(official);
  const fallback = asObject(thirdParty);
  if (value.connected) return "官方 API 实时在线";
  if (fallback.connected) {
    return /(?:HTTP Error )?402|Payment Required/i.test(
      String(value.last_error || ""),
    )
      ? "官方 API 额度不足 · 第三方代采"
      : "官方 API 重连中 · 第三方代采";
  }
  return sourceStatusLabel(value);
}

function shortAddress(value) {
  const address = String(value || "").trim();
  return /^0x[0-9a-fA-F]{40}$/.test(address)
    ? `${address.slice(0, 6)}…${address.slice(-4)}`
    : address;
}

function xAccountUrl(handle) {
  const normalized = String(handle || "").trim().replace(/^@/, "");
  return /^[A-Za-z0-9_]{1,15}$/.test(normalized)
    ? `https://x.com/${normalized}`
    : "";
}

function contractExplorer(chain, address) {
  const normalizedAddress = String(address || "").trim();
  if (!/^0x[0-9a-fA-F]{40}$/.test(normalizedAddress)) return null;
  const chainKey = String(chain || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "");
  const explorer = CHAIN_EXPLORERS.get(chainKey);
  if (!explorer) return null;
  const url = safeHttpUrl(`${explorer.tokenBase}${normalizedAddress}`);
  return url ? { name: explorer.name, url } : null;
}

function platformUrl(project) {
  const explicit = safeHttpUrl(project.platform_url);
  if (explicit) return explicit;
  const raw = String(project.platform || "").trim();
  const direct = safeHttpUrl(raw);
  if (direct) return direct;
  return KNOWN_PLATFORM_URLS.get(raw.toLowerCase()) || "";
}

function sourceKindLabel(value) {
  return {
    official: "项目方 / 平台官方",
    important: "行业重点人物",
    third_party: "第三方未来发币线索",
    discovery: "公开发现线索",
  }[String(value || "").toLowerCase()] || "来源待核对";
}

function sourceKindTone(value) {
  return {
    official: "verified",
    important: "priority",
    third_party: "caution",
    discovery: "neutral",
  }[String(value || "").toLowerCase()] || "neutral";
}

function stageLabel(value) {
  const normalized = String(value || "").toLowerCase();
  return {
    scheduled: "已公布时间",
    announced: "已官宣",
    prelaunch: "发币前",
    preparing: "准备中",
    launching: "正在发币",
    live: "已上线",
    launched: "已上线",
    contract: "CA 已出现",
    watching: "持续监控",
    discovery: "初始线索",
    unconfirmed: "尚未确认",
  }[normalized] || (normalized ? normalized.replaceAll("_", " ") : "持续监控");
}

function renderStatus(payload) {
  const status = asObject(payload.status || payload.runtime);
  const sources = asObject(status.sources || payload.sources);
  const official = asObject(sources.official_x || sources.x_official || status.x_stream);
  const thirdParty = asObject(sources.third_party || status.twitterapi_io_stream);
  const updated = timestampMs(status.last_success_at || payload.updated_at);
  const stale = Boolean(status.stale || payload.stale);
  const connected = Boolean(
    official.connected || thirdParty.connected || status.running,
  );

  byId("source-official").textContent = officialSourceStatusLabel(
    official,
    thirdParty,
  );
  byId("source-third-party").textContent = sourceStatusLabel(thirdParty);
  byId("source-updated").textContent = updated
    ? formatEventTime(updated)
    : "尚无数据 · UTC+8";

  const connection = byId("radar-connection");
  connection.className = `radar-connection${stale ? " stale" : connected ? " online" : ""}`;
  connection.lastChild.textContent = stale
    ? "数据可能已过期"
    : connected
      ? "监控在线"
      : "正在连接监控";
}

function evidenceStep(label, state, detail) {
  const node = textNode("div", `evidence-step ${state}`, "");
  node.append(
    textNode("span", "", label),
    textNode("strong", "", detail),
  );
  return node;
}

function externalLink(label, url, className = "", ariaLabel = "") {
  const safe = safeHttpUrl(url);
  if (!safe) return null;
  const link = textNode("a", className, label);
  link.href = safe;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  if (ariaLabel) link.setAttribute("aria-label", ariaLabel);
  return link;
}

function evidenceLink(label, url, ariaLabel = "") {
  return externalLink(label, url, "external-evidence-link", ariaLabel);
}

function evidenceRail(project) {
  const officialConfirmed = project.official_x.account_mapping_confirmed;
  const officialHint = Boolean(project.official_x.summary);
  const thirdCount = project.third_party_evidence.length;
  const addressCount = project.contract_addresses.length;
  const onchain = addressCount > 0;
  const rail = textNode("div", "evidence-rail", "");
  rail.append(
    evidenceStep(
      "官方 X",
      officialConfirmed ? "good" : officialHint ? "hint" : "missing",
      officialConfirmed ? "已确认" : officialHint ? "待核对" : "缺失",
    ),
    evidenceStep(
      "第三方",
      thirdCount > 1 ? "good" : thirdCount ? "hint" : "missing",
      thirdCount ? `${thirdCount} 条` : "缺失",
    ),
    evidenceStep(
      "链上",
      onchain ? "good" : "missing",
      addressCount > 1 ? `${addressCount} 个 CA` : onchain ? "CA 已出" : "等待 CA",
    ),
  );
  return rail;
}

function renderThirdParty(project) {
  const evidence = project.third_party_evidence.filter((item) => (
    project.source.kind !== "third_party"
    || !project.source.post_url
    || item.post_url !== project.source.post_url
  ));
  if (!evidence.length) return null;
  const details = document.createElement("details");
  details.className = "third-party-details";
  const summary = document.createElement("summary");
  summary.textContent = `查看 ${evidence.length} 条第三方旁证`;
  const list = document.createElement("ul");
  evidence.forEach((item) => {
    const row = document.createElement("li");
    const handle = String(item.handle || "第三方来源").replace(/^@/, "");
    const heading = textNode("div", "third-party-source", "");
    const account = externalLink(
      `@${handle}`,
      xAccountUrl(handle),
      "source-account-link",
      `在 X 打开第三方账号 @${handle}`,
    );
    heading.append(account || textNode("strong", "", `@${handle}`));
    if (item.posted_at_ms) {
      heading.append(textNode("time", "", formatAbsolute(item.posted_at_ms)));
    }
    const copy = textNode(
      "p",
      "",
      String(item.summary || "提及即将发币"),
    );
    const link = evidenceLink(
      "打开旁证原帖 ↗",
      item.post_url,
      `在新窗口打开 @${handle} 的第三方旁证`,
    );
    row.append(heading, copy);
    if (link) row.append(link);
    list.append(row);
  });
  details.append(summary, list);
  return details;
}

function appendProjectMeta(container, label, url = "", ariaLabel = "") {
  const link = externalLink(label, url, "project-meta-link", ariaLabel);
  container.append(link || textNode("span", "", label));
}

function renderProjectLinks(project) {
  const container = textNode("div", "project-links", "");
  const seen = new Set();
  const append = (label, url, ariaLabel) => {
    const safe = safeHttpUrl(url);
    if (!safe || seen.has(safe)) return;
    seen.add(safe);
    const link = externalLink(label, safe, "project-link", ariaLabel);
    if (link) container.append(link);
  };
  append(
    "项目官网 ↗",
    project.website_url,
    `在新窗口打开 ${project.name} 官网`,
  );
  append(
    `${project.platform} ↗`,
    platformUrl(project),
    `在新窗口打开 ${project.platform}`,
  );
  return container.childElementCount ? container : null;
}

function renderContractAddresses(project) {
  if (!project.contract_addresses.length) return null;
  const panel = textNode(
    "section",
    `contract-addresses${project.contract_addresses.length > 1 ? " is-multiple" : ""}`,
    "",
  );
  const heading = textNode("div", "contract-addresses-heading", "");
  heading.append(
    textNode("strong", "", "合约地址"),
    textNode("span", "", project.chain),
  );
  if (project.contract_addresses.length > 1) {
    heading.append(textNode(
      "b",
      "contract-warning",
      `多个地址，需人工确认（${project.contract_addresses.length} 个）`,
    ));
  }
  panel.append(heading);
  const list = textNode("div", "contract-address-list", "");
  project.contract_addresses.forEach((address) => {
    const row = textNode("div", "contract-address-row", "");
    const explorer = contractExplorer(project.chain, address);
    const link = explorer
      ? externalLink(
          address,
          explorer.url,
          "contract-address-link",
          `在 ${explorer.name} 查看 ${address}`,
        )
      : null;
    const value = link || textNode("code", "contract-address-text", address);
    value.title = address;
    const copy = textNode("button", "copy-contract-address", "复制");
    copy.type = "button";
    copy.dataset.copyAddress = address;
    copy.setAttribute("aria-label", `复制合约地址 ${address}`);
    row.append(value, copy);
    if (!explorer) {
      row.append(textNode(
        "small",
        "contract-link-note",
        "当前链未识别安全浏览器，仅显示地址",
      ));
    }
    list.append(row);
  });
  panel.append(list);
  return panel;
}

function renderSourceEvidence(project) {
  const official = project.official_x;
  const useOfficial = Boolean(official.account_mapping_confirmed);
  const source = useOfficial
    ? {
        kind: "official",
        handle: official.handle,
        post_url: official.post_url,
        summary: official.summary,
        posted_at_ms: official.posted_at_ms,
      }
    : project.source;
  const kind = String(source.kind || "discovery").toLowerCase();
  const handle = String(source.handle || "").replace(/^@/, "");
  const panel = textNode("section", `source-evidence source-${kind}`, "");
  const heading = textNode("div", "source-evidence-heading", "");
  heading.append(textNode("span", `source-kind source-${kind}`, sourceKindLabel(kind)));
  if (handle) {
    const account = externalLink(
      `@${handle}`,
      xAccountUrl(handle),
      "source-account-link",
      `在 X 打开账号 @${handle}`,
    );
    heading.append(account || textNode("strong", "", `@${handle}`));
  }
  panel.append(heading);
  panel.append(textNode(
    "p",
    "",
    source.summary || "尚未取得可展示的原帖摘要。",
  ));
  const footer = textNode("div", "source-evidence-footer", "");
  if (source.posted_at_ms) {
    const timestamp = textNode("time", "", formatAbsolute(source.posted_at_ms));
    timestamp.dateTime = new Date(timestampMs(source.posted_at_ms)).toISOString();
    footer.append(timestamp);
  }
  const postLink = evidenceLink(
    kind === "official" ? "打开官方原帖 ↗" : "打开来源原帖 ↗",
    source.post_url,
    `在新窗口打开 ${project.name} 的${kind === "official" ? "官方" : "来源"}原帖`,
  );
  if (postLink) footer.append(postLink);
  if (footer.childElementCount) panel.append(footer);
  return panel;
}

function signalTag(label, tone) {
  return textNode("span", `signal-tag ${tone}`, label);
}

function renderSignalSummary(project) {
  const summary = textNode("div", "signal-summary", "");
  summary.append(textNode("span", "signal-summary-label", "人工判断标签"));
  const tags = textNode("div", "signal-tags", "");
  project.risk_labels.forEach((label) => tags.append(signalTag(label, "risk")));
  tags.append(signalTag(
    sourceKindLabel(project.source.kind),
    sourceKindTone(project.source.kind),
  ));
  tags.append(signalTag(stageLabel(project.stage), "neutral"));
  if (project.expected_launch.precision === "official_exact"
      || project.expected_launch.precision === "official_window") {
    tags.append(signalTag(precisionLabel(project.expected_launch.precision), "verified"));
  } else if (project.expected_launch.precision === "official_date") {
    tags.append(signalTag(precisionLabel(project.expected_launch.precision), "caution"));
  } else if (project.expected_launch.start_at_ms) {
    tags.append(signalTag(precisionLabel(project.expected_launch.precision), "caution"));
  } else {
    tags.append(signalTag("发币时间待确认", "neutral"));
  }
  if (project.contract_addresses.length > 1) {
    tags.append(signalTag("多个 CA · 需人工确认", "risk"));
  } else if (project.contract_addresses.length === 1) {
    tags.append(signalTag("CA 已出现", "verified"));
  }
  if (project.status === "prepared") {
    tags.append(signalTag("已加入狙击准备", "prepared"));
  }
  summary.append(tags);
  return summary;
}

function renderProject(project) {
  const article = textNode(
    "article",
    `radar-card is-${project.status}${project.risk_labels.length ? " has-risk" : ""}`,
    "",
  );
  article.dataset.projectId = project.id;
  article.append(evidenceRail(project));

  const main = textNode("div", "project-main", "");
  const heading = textNode("div", "project-heading", "");
  const identity = document.createElement("div");
  const title = project.symbol
    ? `${project.name} · ${project.symbol}`
    : project.name;
  identity.append(textNode("h3", "", title));
  const officialHandle = project.official_x.handle.replace(/^@/, "");
  const officialAccount = officialHandle
    ? externalLink(
        project.official_x.account_mapping_confirmed
          ? `@${officialHandle}`
          : `账号待核对 · @${officialHandle}`,
        project.official_x.account_url || xAccountUrl(officialHandle),
        `project-handle${project.official_x.account_mapping_confirmed ? "" : " is-unconfirmed"}`,
        `在 X 打开${project.official_x.account_mapping_confirmed ? "官方" : "待核对"}账号 @${officialHandle}`,
      )
    : null;
  identity.append(
    officialAccount
    || textNode("span", "project-handle is-missing", "官方账号待确认"),
  );

  const launch = textNode("div", "launch-time", "");
  launch.append(
    textNode("strong", "", formatRelative(project.expected_launch.start_at_ms)),
    textNode(
      "small",
      "",
      `${formatLaunchWindow(project.expected_launch)} · ${precisionLabel(project.expected_launch.precision)}`,
    ),
  );
  if (project.expected_launch.original_text) {
    launch.append(textNode(
      "span",
      "launch-time-original",
      `原文时间：${project.expected_launch.original_text}`,
    ));
  }
  heading.append(identity, launch);

  const meta = textNode("div", "project-meta", "");
  appendProjectMeta(meta, project.chain);
  appendProjectMeta(
    meta,
    project.platform,
    platformUrl(project),
    `在新窗口打开 ${project.platform}`,
  );
  if (project.protocol && project.protocol.toLowerCase() !== project.platform.toLowerCase()) {
    appendProjectMeta(meta, project.protocol);
  }
  appendProjectMeta(meta, project.quote_symbol);

  const reasons = textNode("div", "project-reasons", "");
  const reasonCopy = project.signals.length
    ? project.signals.join("；")
    : "只有初始发现，等待更多发币意图证据";
  const missingCopy = project.missing.length
    ? project.missing.join("、")
    : "关键资料已齐";
  const reason = document.createElement("div");
  reason.append(textNode("strong", "", "信号："), document.createTextNode(reasonCopy));
  const missing = document.createElement("div");
  missing.append(textNode("strong", "", "待核对："), document.createTextNode(missingCopy));
  reasons.append(reason, missing);

  main.append(heading, meta);
  const links = renderProjectLinks(project);
  if (links) main.append(links);
  const contracts = renderContractAddresses(project);
  if (contracts) main.append(contracts);
  main.append(renderSourceEvidence(project), reasons);
  const thirdParty = renderThirdParty(project);
  if (thirdParty) main.append(thirdParty);
  article.append(main);

  const command = textNode("aside", "project-command", "");

  const actions = textNode("div", "project-actions", "");
  const prepare = textNode("button", "prepare-project", "加入狙击准备");
  prepare.type = "button";
  prepare.dataset.action = "prepare";
  prepare.dataset.projectId = project.id;

  if (!project.id) {
    prepare.disabled = true;
    prepare.textContent = "项目资料不完整";
  } else if (project.contract_addresses.length > 1 && project.status === "prepared") {
    prepare.classList.add("prepared");
    prepare.disabled = true;
    prepare.textContent = "多个 CA · 先人工确认";
  } else if (project.contract_addresses.length === 1 && project.status === "prepared") {
    prepare.classList.add("prepared");
    prepare.dataset.action = "open-sniper";
    prepare.textContent = "打开极速狙击";
  } else if (project.status === "prepared") {
    prepare.classList.add("prepared");
    prepare.disabled = true;
    prepare.textContent = "已加入准备 · 等待 CA";
  } else if (project.status === "expired") {
    prepare.disabled = true;
    prepare.textContent = "信息已过期";
  }

  const ignore = textNode("button", "ignore-project", "先忽略");
  ignore.type = "button";
  ignore.dataset.action = "ignore";
  ignore.dataset.projectId = project.id;
  if (!project.id || project.status !== "review") ignore.hidden = true;

  const feedback = textNode("p", "project-feedback", "");
  feedback.dataset.feedbackFor = project.id;
  actions.append(prepare, ignore, feedback);
  command.append(renderSignalSummary(project), actions);
  article.append(command);
  return article;
}

function renderProjects() {
  const container = byId("radar-projects");
  const empty = byId("radar-empty");
  const visible = radarState.projects.filter((project) => {
    if (!radarState.filter) return project.status !== "ignored";
    return project.status === radarState.filter;
  });

  container.replaceChildren();
  visible.forEach((project) => container.append(renderProject(project)));
  container.setAttribute("aria-busy", "false");
  empty.hidden = visible.length > 0;
  container.hidden = visible.length === 0;

  byId("count-review").textContent = radarState.counts.review;
  byId("count-prepared").textContent = radarState.counts.prepared;
  byId("count-all").textContent = radarState.counts.all;
}

function countsFromProjects(projects) {
  return {
    review: projects.filter((item) => item.status === "review").length,
    prepared: projects.filter((item) => item.status === "prepared").length,
    all: projects.filter((item) => item.status !== "ignored").length,
  };
}

async function loadRadar({ manual = false } = {}) {
  if (radarState.requestInFlight) return;
  radarState.requestInFlight = true;
  const refresh = byId("radar-refresh");
  refresh.disabled = true;
  try {
    const payload = await fetchJson("/api/launch-radar?state=&limit=100");
    radarState.projects = asArray(payload.projects).map(normalizeProject);
    const suppliedCounts = asObject(payload.counts);
    radarState.counts = {
      ...countsFromProjects(radarState.projects),
      ...suppliedCounts,
    };
    renderStatus(payload);
    renderProjects();
    radarState.failures = 0;
    radarState.pollMs = 15_000;
    if (manual) showToast("发币雷达已刷新");
  } catch (error) {
    radarState.failures += 1;
    radarState.pollMs = Math.min(120_000, 15_000 * (2 ** radarState.failures));
    const connection = byId("radar-connection");
    connection.className = "radar-connection stale";
    connection.lastChild.textContent = "连接失败 · 保留旧结果";
    if (manual || !radarState.projects.length) {
      showToast(error.name === "AbortError" ? "监控请求超时" : error.message, "error");
    }
  } finally {
    radarState.requestInFlight = false;
    refresh.disabled = false;
    schedulePoll();
  }
}

function actionFeedback(projectId, message, error = false) {
  const selector = `[data-feedback-for="${CSS.escape(projectId)}"]`;
  const node = document.querySelector(selector);
  if (!node) return;
  node.textContent = message;
  node.classList.toggle("error", error);
}

async function mutateProject(projectId, action, button) {
  button.disabled = true;
  const previous = button.textContent;
  button.textContent = action === "prepare" ? "正在准备…" : "正在忽略…";
  actionFeedback(projectId, "");
  try {
    await fetchJson(
      `/api/launch-radar/projects/${encodeURIComponent(projectId)}/${action}`,
      { method: "POST", body: "{}" },
    );
    showToast(action === "prepare" ? "已加入狙击准备，等待 CA" : "项目已移出待判断");
    await loadRadar();
  } catch (error) {
    button.disabled = false;
    button.textContent = previous;
    actionFeedback(projectId, error.message, true);
  }
}

async function copyContractAddress(button) {
  const address = String(button.dataset.copyAddress || "");
  if (!address) return;
  const previous = button.textContent;
  button.disabled = true;
  try {
    if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
      throw new Error("clipboard unavailable");
    }
    await navigator.clipboard.writeText(address);
    button.textContent = "已复制";
    showToast(`已复制 ${shortAddress(address)}`);
    window.setTimeout(() => {
      if (button.isConnected) {
        button.textContent = previous;
        button.disabled = false;
      }
    }, 1_600);
  } catch {
    button.disabled = false;
    button.textContent = previous;
    showToast("浏览器未允许自动复制，请长按或选中完整地址复制", "error");
  }
}

function schedulePoll() {
  window.clearTimeout(radarState.pollTimer);
  const hiddenMultiplier = document.hidden ? 4 : 1;
  radarState.pollTimer = window.setTimeout(
    () => loadRadar(),
    radarState.pollMs * hiddenMultiplier,
  );
}

document.addEventListener("click", (event) => {
  const copy = event.target.closest("[data-copy-address]");
  if (copy) {
    copyContractAddress(copy);
    return;
  }

  const tab = event.target.closest(".radar-tab");
  if (tab) {
    radarState.filter = tab.dataset.state || "";
    document.querySelectorAll(".radar-tab").forEach((item) => {
      const selected = item === tab;
      item.classList.toggle("active", selected);
      item.setAttribute("aria-selected", String(selected));
    });
    byId("queue-title").textContent = radarState.filter === "prepared"
      ? "已准备项目"
      : radarState.filter
        ? "待人工判断"
        : "全部项目";
    renderProjects();
    return;
  }

  const action = event.target.closest("[data-action]");
  if (!action) return;
  const projectId = action.dataset.projectId || "";
  if (action.dataset.action === "open-sniper") {
    window.location.href = `/sniper.html?radar_project=${encodeURIComponent(projectId)}`;
    return;
  }
  if (["prepare", "ignore"].includes(action.dataset.action)) {
    mutateProject(projectId, action.dataset.action, action);
  }
});

byId("radar-refresh").addEventListener("click", () => loadRadar({ manual: true }));
document.addEventListener("visibilitychange", schedulePoll);
window.addEventListener("pageshow", () => loadRadar());
