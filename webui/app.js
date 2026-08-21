"use strict";

const state = {
  bootstrap: null,
  sessionToken: "",
  assets: [],
  counters: { image: 0, video: 0, audio: 0 },
  activeJob: null,
  pollTimer: null,
  pollFailures: 0,
  preflightTimer: null,
  preflightController: null,
  preflightVersion: 0,
  pendingRequest: null,
  jobs: [],
  selectedJobId: null,
  historyTimer: null,
  modelValues: {},
  renderedModelId: null,
  probeTimer: null,
  probePollFailures: 0,
  probeState: null,
  lastProbeResults: {},
  probeStagesById: {},
};

const els = {};
const labels = { image: "图片", video: "视频", audio: "音频" };
const icons = { image: "图", video: "▶", audio: "♫" };
const jobLabels = {
  queued: "排队中", submitting: "正在提交", running: "生成中",
  downloading: "下载中", succeeded: "已完成", failed: "失败",
  download_failed: "下载失败", interrupted: "已中断", poll_error: "查询中断",
};
const probeStages = [
  { id: "connection", label: "连接" },
  { id: "authentication", label: "认证" },
  { id: "group", label: "创建临时素材组" },
  { id: "sizes", label: "尺寸测试" },
  { id: "cleanup", label: "清理临时素材组" },
  { id: "saved", label: "保存结果" },
];

function byId(id) { return document.getElementById(id); }

function showError(message) {
  els.errorBanner.textContent = message;
  els.errorBanner.hidden = !message;
}

function apiError(payload, fallback) {
  return payload && payload.error && payload.error.message ? payload.error.message : fallback;
}

async function readJSON(response) {
  let payload = null;
  try { payload = await response.json(); } catch (_error) { /* handled below */ }
  if (!response.ok) throw new Error(apiError(payload, `请求失败（${response.status}）`));
  return payload;
}

function safeHTTPURL(value) {
  try {
    const raw = String(value || "");
    if (!raw || raw !== raw.trim() || /[\s\\]/u.test(raw)) return null;
    const authority = /^https?:\/\/([^/?#]*)/iu.exec(raw);
    if (!authority || authority[1].includes("%")) return null;
    const url = new URL(raw);
    if (!["http:", "https:"].includes(url.protocol)) return null;
    if (url.username || url.password) return null;
    url.search = "";
    url.hash = "";
    return url.href;
  } catch (_error) {
    return null;
  }
}

function safeLocalMediaURL(value, jobId) {
  const expectedPath = `/media/${encodeURIComponent(String(jobId || ""))}`;
  try {
    const url = new URL(String(value || expectedPath), window.location.origin);
    if (url.origin !== window.location.origin || url.pathname !== expectedPath ||
        url.username || url.password) return expectedPath;
    return expectedPath;
  } catch (_error) {
    return expectedPath;
  }
}

function modelLabelFor(modelId) {
  const models = state.bootstrap && Array.isArray(state.bootstrap.models)
    ? state.bootstrap.models : [];
  const model = models.find((item) => item.id === modelId);
  return model ? model.label : String(modelId || "未知模型");
}

function kindForModel(file, model) {
  const name = String(file && file.name || "");
  const dot = name.lastIndexOf(".");
  const extension = dot >= 0 ? name.slice(dot).toLowerCase() : "";
  const assets = model && model.assets && typeof model.assets === "object"
    ? model.assets : {};
  if (extension) {
    for (const [kind, rule] of Object.entries(assets)) {
      const extensions = Array.isArray(rule.extensions)
        ? rule.extensions.map((item) => String(item).toLowerCase()) : [];
      if (extensions.includes(extension)) return kind;
    }
    return null;
  }
  const type = String(file.type || "").toLowerCase();
  for (const kind of Object.keys(assets)) {
    if (type.startsWith(`${kind}/`)) return kind;
  }
  return null;
}

function formatBytes(value) {
  const bytes = Number(value || 0);
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatBinaryLimit(value) {
  const bytes = Number(value || 0);
  const mib = 1024 * 1024;
  if (Number.isFinite(bytes) && bytes > 0 && bytes % mib === 0) {
    return `${bytes / mib}MiB`;
  }
  return formatBytes(bytes);
}

function formatJobTime(value) {
  const date = new Date(Number(value || 0) * 1000);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }).format(date);
}

function isActiveJob(job) {
  return ["queued", "submitting", "running", "downloading"].includes(job.status);
}

function setSidebar(open) {
  document.body.classList.toggle("sidebar-open", open);
  els.taskToggle.setAttribute("aria-expanded", String(open));
  els.sidebarBackdrop.hidden = !open;
}

function taskItem(job) {
  const item = document.createElement("article");
  item.className = "task-item";
  if (job.id === state.selectedJobId) item.classList.add("selected");

  const dot = document.createElement("span");
  dot.className = `task-status-dot ${job.status || ""}`;
  dot.setAttribute("aria-hidden", "true");
  const select = document.createElement("button");
  select.type = "button";
  select.className = "task-select";
  select.setAttribute("aria-current", job.id === state.selectedJobId ? "true" : "false");
  select.title = job.prompt || "查看任务";
  const copy = document.createElement("span");
  copy.className = "task-copy";
  const title = document.createElement("strong");
  title.textContent = job.prompt || "未命名任务";
  const meta = document.createElement("span");
  meta.className = "task-meta";
  const model = modelLabelFor(job.model);
  meta.textContent = `${jobLabels[job.status] || job.status || "未知"} · ${model} · ${formatJobTime(job.created_at)}`;
  copy.append(title, meta);
  select.append(copy);
  select.addEventListener("click", () => openHistoryJob(job.id));

  const actions = document.createElement("span");
  actions.className = "task-actions";
  if ((job.task_id || job.source_url) && job.status !== "succeeded" && !isActiveJob(job)) {
    const refresh = document.createElement("button");
    refresh.type = "button";
    refresh.className = "task-action";
    refresh.textContent = "↻";
    refresh.title = "重新查询平台状态";
    refresh.setAttribute("aria-label", `刷新任务：${job.prompt || job.id}`);
    refresh.addEventListener("click", () => refreshHistoryJob(job.id));
    actions.append(refresh);
  }
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "task-action";
  remove.textContent = "×";
  remove.title = "删除本地记录（保留视频文件）";
  remove.setAttribute("aria-label", `删除任务记录：${job.prompt || job.id}`);
  remove.addEventListener("click", () => deleteHistoryJob(job.id));
  actions.append(remove);
  item.append(dot, select, actions);
  return item;
}

function renderTaskList() {
  if (!state.jobs.length) {
    const empty = document.createElement("p");
    empty.className = "task-empty";
    empty.textContent = "提交任务后，可在这里查看进度和已完成的视频。";
    els.taskList.replaceChildren(empty);
    return;
  }
  els.taskList.replaceChildren(...state.jobs.map(taskItem));
}

function scheduleHistoryRefresh() {
  window.clearTimeout(state.historyTimer);
  const delay = state.jobs.some(isActiveJob) ? 2500 : 15000;
  state.historyTimer = window.setTimeout(loadJobs, delay);
}

async function loadJobs() {
  try {
    const payload = await readJSON(await fetch("/api/jobs"));
    state.jobs = Array.isArray(payload.jobs) ? payload.jobs : [];
    const activeJob = state.jobs.find((job) => job.id === state.activeJob);
    if (state.activeJob && activeJob && !isActiveJob(activeJob)) {
      state.activeJob = null;
      setBusy(false);
    }
    els.historyWarning.textContent = payload.warning || "";
    els.historyWarning.hidden = !payload.warning;
    renderTaskList();
  } catch (error) {
    els.historyWarning.textContent = `任务记录暂时无法读取：${error.message}`;
    els.historyWarning.hidden = false;
  } finally {
    scheduleHistoryRefresh();
  }
}

async function openHistoryJob(jobId) {
  try {
    const job = await readJSON(await fetch(`/api/jobs/${jobId}`));
    state.selectedJobId = jobId;
    job.local_job_id = jobId;
    renderTaskList();
    renderJob(job);
    if (job.status === "succeeded") {
      els.resultVideo.src = safeLocalMediaURL(job.media_url, jobId);
      els.resultVideo.hidden = false;
      els.statusPanel.classList.add("compact");
    } else {
      els.resultVideo.hidden = true;
      els.resultVideo.removeAttribute("src");
    }
    if (isActiveJob(job)) schedulePoll(jobId, 500);
    if (window.matchMedia("(max-width: 760px)").matches) setSidebar(false);
  } catch (error) {
    showError(error.message);
  }
}

async function refreshHistoryJob(jobId) {
  try {
    const job = await readJSON(await fetch(`/api/jobs/${jobId}/refresh`, {
      method: "POST",
      headers: { "X-VidFast-Session": state.sessionToken },
    }));
    state.selectedJobId = jobId;
    job.local_job_id = jobId;
    renderJob(job);
    await loadJobs();
    pollJob(jobId);
  } catch (error) {
    showError(error.message);
  }
}

async function deleteHistoryJob(jobId) {
  if (!window.confirm("删除这条任务记录？已保存的视频文件会保留。")) return;
  try {
    const response = await fetch(`/api/jobs/${jobId}`, {
      method: "DELETE",
      headers: { "X-VidFast-Session": state.sessionToken },
    });
    if (!response.ok) await readJSON(response);
    if (state.selectedJobId === jobId) state.selectedJobId = null;
    await loadJobs();
  } catch (error) {
    showError(error.message);
  }
}

function nextNumber(kind) {
  state.counters[kind] += 1;
  return state.counters[kind];
}

function makeFieldId() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return `asset-${window.crypto.randomUUID()}`;
  }
  return `asset-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function kindLimit(kind) {
  const model = selectedModel();
  if (!model || !model.assets || !model.assets[kind]) return 0;
  return Number(model.assets[kind].max_count || 0);
}

function imageRoleOptions(model = selectedModel()) {
  const modes = model && model.modes ? model.modes : {};
  const options = [{ value: "reference", label: "参考图" }];
  if (Number(modes.first_frame_max || 0) > 0) {
    options.push({ value: "first_frame", label: "首帧" });
  }
  if (Number(modes.last_frame_max || 0) > 0) {
    options.push({ value: "last_frame", label: "尾帧" });
  }
  return options;
}

function updateAssetRole(assetId, nextRole) {
  const asset = state.assets.find((item) => item.id === assetId);
  const allowed = new Set(imageRoleOptions().map((option) => option.value));
  if (!asset || asset.kind !== "image" || !allowed.has(nextRole)) return;
  if (nextRole !== "reference") {
    for (const other of state.assets) {
      if (other.id !== asset.id && other.kind === "image" && other.role === nextRole) {
        other.role = "reference";
      }
    }
  }
  asset.role = nextRole;
  renderAssets();
  scheduleMediaPreflight();
  showError(nextRole === "reference" ? "" :
    `${asset.label} 已设为${nextRole === "first_frame" ? "首帧" : "尾帧"}；首尾帧模式与 Reference 模式互斥。`);
}

function addFiles(fileList) {
  showError("");
  const model = selectedModel();
  for (const file of Array.from(fileList || [])) {
    const kind = kindForModel(file, model);
    if (!kind) {
      showError(`不支持的文件类型：${file.name}`);
      continue;
    }
    const current = state.assets.filter((asset) => asset.kind === kind).length;
    if (current >= kindLimit(kind)) {
      showError(`${labels[kind]}最多 ${kindLimit(kind)} 个，已忽略 ${file.name}`);
      continue;
    }
    const number = nextNumber(kind);
    state.assets.push({
      id: makeFieldId(), kind, label: `${labels[kind]} ${number}`,
      role: "reference", name: file.name, file,
      previewURL: URL.createObjectURL(file),
    });
  }
  renderAssets();
  scheduleMediaPreflight();
}

function insertMention(asset) {
  const mention = `@${asset.label}`;
  const input = els.prompt;
  const start = input.selectionStart == null ? input.value.length : input.selectionStart;
  const end = input.selectionEnd == null ? start : input.selectionEnd;
  const before = input.value.slice(0, start);
  const after = input.value.slice(end);
  const prefix = before && !/\s$/.test(before) ? " " : "";
  const suffix = after && !/^\s/.test(after) ? " " : "";
  input.value = `${before}${prefix}${mention}${suffix}${after}`;
  const cursor = before.length + prefix.length + mention.length + suffix.length;
  input.focus();
  input.setSelectionRange(cursor, cursor);
}

function removeAsset(id) {
  const removed = state.assets.find((asset) => asset.id === id);
  if (removed) URL.revokeObjectURL(removed.previewURL);
  state.assets = state.assets.filter((asset) => asset.id !== id);
  renderAssets();
  scheduleMediaPreflight();
}

function assetCard(asset) {
  const card = document.createElement("article");
  card.className = "asset-card";
  const preview = document.createElement("div");
  preview.className = "asset-preview";
  if (asset.kind === "image") {
    const image = document.createElement("img");
    image.src = asset.previewURL;
    image.alt = "";
    preview.append(image);
  } else {
    preview.textContent = icons[asset.kind];
  }
  const details = document.createElement("div");
  details.className = "asset-details";
  const mention = document.createElement("button");
  mention.type = "button";
  mention.className = "mention-button";
  mention.textContent = `@${asset.label}`;
  mention.title = `插入 @${asset.label}`;
  mention.addEventListener("click", () => insertMention(asset));
  const name = document.createElement("p");
  name.className = "asset-name";
  name.textContent = `${asset.name} · ${formatBytes(asset.file.size)}`;
  name.title = asset.name;
  let roleControl;
  if (asset.kind === "image") {
    const roleSelect = document.createElement("select");
    roleSelect.className = "asset-role";
    roleSelect.setAttribute("aria-label", `${asset.label} 用途`);
    const options = imageRoleOptions();
    roleSelect.replaceChildren(...options.map((definition) => {
      const option = document.createElement("option");
      option.value = definition.value;
      option.textContent = definition.label;
      return option;
    }));
    roleSelect.value = options.some((option) => option.value === asset.role)
      ? asset.role : "reference";
    roleSelect.addEventListener("change", () => updateAssetRole(asset.id, roleSelect.value));
    roleControl = roleSelect;
  } else {
    const role = document.createElement("span");
    role.className = "asset-role asset-role-fixed";
    role.textContent = "多模态参考";
    roleControl = role;
  }
  details.append(mention, name, roleControl);
  if (asset.mediaReport) {
    const report = asset.mediaReport;
    const before = report.before || {};
    const after = report.after || before;
    const preflight = document.createElement("p");
    preflight.className = "asset-preflight";
    if (report.changed) {
      const quality = Number.isInteger(report.quality) ? ` q${report.quality}` : "";
      const resized = before.width !== after.width || before.height !== after.height;
      preflight.textContent = `${formatBytes(before.bytes)} → ${formatBytes(after.bytes)} · ${String(after.format || "").toUpperCase()}${quality} · ${resized ? "尺寸已调整" : "尺寸未调整"}`;
    } else {
      preflight.textContent = "预检查通过 · 使用原文件";
    }
    details.append(preflight);
  }
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "remove-asset";
  remove.textContent = "×";
  remove.title = `删除 ${asset.label}`;
  remove.setAttribute("aria-label", `删除 ${asset.label}`);
  remove.addEventListener("click", () => removeAsset(asset.id));
  card.append(preview, details, remove);
  return card;
}

function renderAssets() {
  els.assetStrip.replaceChildren(...state.assets.map(assetCard));
  els.assetCount.textContent = `${state.assets.length} 个素材`;
}

function selectedModel() {
  const models = state.bootstrap && Array.isArray(state.bootstrap.models)
    ? state.bootstrap.models : [];
  return models.find((item) => item.id === els.modelSelect.value);
}

function buildParameterInput(parameter) {
  let input;
  switch (parameter.type) {
    case "integer":
      input = document.createElement("input");
      input.type = "number";
      input.min = String(parameter.min);
      input.max = String(parameter.max);
      input.step = "1";
      break;
    case "select":
      input = document.createElement("select");
      for (const value of parameter.options || []) {
        const option = document.createElement("option");
        option.value = String(value);
        option.textContent = String(value);
        input.append(option);
      }
      break;
    case "boolean":
      input = document.createElement("input");
      input.type = "checkbox";
      break;
    case "text":
      input = document.createElement("input");
      input.type = "text";
      break;
    case "textarea":
      input = document.createElement("textarea");
      input.rows = 2;
      break;
    default:
      throw new Error(`不支持的参数控件类型：${String(parameter.type)}`);
  }
  input.dataset.parameterName = parameter.name;
  input.dataset.parameterType = parameter.type;
  input.setAttribute("aria-label", parameter.label);
  return input;
}

function parameterInputValue(input) {
  if (input.dataset.parameterType === "boolean") return input.checked;
  if (input.dataset.parameterType === "integer") return Number(input.value);
  return input.value;
}

function persistModelParameters(modelId = state.renderedModelId) {
  if (!modelId || !els.modelParameters) return;
  const values = state.modelValues[modelId] || {};
  for (const input of els.modelParameters.querySelectorAll("[data-parameter-name]")) {
    values[input.dataset.parameterName] = parameterInputValue(input);
  }
  state.modelValues[modelId] = values;
}

function renderModelParameters(model) {
  els.modelParameters.replaceChildren();
  state.renderedModelId = model ? model.id : null;
  if (!model || !Array.isArray(model.parameters)) {
    showError("模型配置错误：缺少参数定义");
    return;
  }
  const values = state.modelValues[model.id] || {};
  try {
    for (const parameter of model.parameters) {
      const field = document.createElement("label");
      field.className = `parameter-field parameter-${parameter.type}`;
      const caption = document.createElement("span");
      caption.textContent = parameter.label;
      const input = buildParameterInput(parameter);
      const value = Object.prototype.hasOwnProperty.call(values, parameter.name)
        ? values[parameter.name] : parameter.default;
      if (parameter.type === "boolean") input.checked = Boolean(value);
      else input.value = value == null ? "" : String(value);
      input.addEventListener("input", () => {
        state.modelValues[model.id][parameter.name] = parameterInputValue(input);
        scheduleMediaPreflight();
      });
      if (parameter.type === "boolean") field.append(input, caption);
      else field.append(caption, input);
      els.modelParameters.append(field);
    }
  } catch (error) {
    els.modelParameters.replaceChildren();
    const message = document.createElement("p");
    message.className = "parameter-error";
    message.setAttribute("role", "alert");
    message.textContent = `模型配置错误：${error.message}`;
    els.modelParameters.append(message);
    showError(message.textContent);
  }
}

function updateModelSettings() {
  persistModelParameters();
  showError("");
  const model = selectedModel();
  const allowedRoles = new Set(imageRoleOptions(model).map((option) => option.value));
  for (const asset of state.assets) {
    if (asset.kind === "image" && !allowedRoles.has(asset.role)) asset.role = "reference";
  }
  renderAssets();
  renderModelParameters(model);
  scheduleMediaPreflight();
}

function requestMetadata() {
  const model = selectedModel();
  persistModelParameters(model && model.id);
  const request = {
    model: model ? model.id : els.modelSelect.value,
    prompt: els.prompt.value.trim(),
    save_name: els.saveName.value.trim() || "video.mp4",
    assets: state.assets.map((asset) => ({
      field_id: asset.id, label: asset.label, kind: asset.kind,
      role: asset.role, name: asset.name,
    })),
  };
  if (model && Array.isArray(model.parameters)) {
    const values = state.modelValues[model.id] || {};
    for (const parameter of model.parameters) {
      request[parameter.name] = values[parameter.name];
    }
  }
  return request;
}

function requestAssetGroups(request) {
  const groups = {
    first_frame: [], last_frame: [], reference_images: [],
    reference_videos: [], reference_audios: [],
  };
  for (const asset of request.assets || []) {
    if (asset.kind === "image" && asset.role === "first_frame") groups.first_frame.push(asset);
    else if (asset.kind === "image" && asset.role === "last_frame") groups.last_frame.push(asset);
    else if (asset.role === "reference" && asset.kind === "image") groups.reference_images.push(asset);
    else if (asset.role === "reference" && asset.kind === "video") groups.reference_videos.push(asset);
    else if (asset.role === "reference" && asset.kind === "audio") groups.reference_audios.push(asset);
  }
  return groups;
}

function modeIsActive(name, groups) {
  if (name === "frames") return Boolean(groups.first_frame.length || groups.last_frame.length);
  if (name === "reference") {
    return Boolean(groups.reference_images.length || groups.reference_videos.length ||
      groups.reference_audios.length);
  }
  return Boolean(groups[name] && groups[name].length);
}

function validateRequest(request) {
  if (!request.prompt) throw new Error("请先输入视频提示词");
  const model = selectedModel();
  for (const parameter of model && Array.isArray(model.parameters) ? model.parameters : []) {
    const value = request[parameter.name];
    if (parameter.type === "integer" && (
      !Number.isInteger(value) || value < parameter.min || value > parameter.max
    )) {
      throw new Error(`${parameter.label}必须是 ${parameter.min}–${parameter.max} 之间的整数`);
    }
    if (parameter.type === "select" && !(parameter.options || []).includes(value)) {
      throw new Error(`${parameter.label}设置无效`);
    }
    if (parameter.type === "boolean" && typeof value !== "boolean") {
      throw new Error(`${parameter.label}设置无效`);
    }
    if (["text", "textarea"].includes(parameter.type) && typeof value !== "string") {
      throw new Error(`${parameter.label}必须是字符串`);
    }
  }
  const available = new Set(request.assets.map((asset) => asset.label));
  for (const match of request.prompt.matchAll(/@(图片|视频|音频)\s+(\d+)/g)) {
    const label = `${match[1]} ${match[2]}`;
    if (!available.has(label)) throw new Error(`提示词引用了不存在的素材：${label}`);
  }
  const counts = { image: 0, video: 0, audio: 0 };
  request.assets.forEach((asset) => { counts[asset.kind] += 1; });
  for (const kind of Object.keys(counts)) {
    if (counts[kind] > kindLimit(kind)) throw new Error(`${labels[kind]}数量超过上限`);
  }
  const modes = model && model.modes ? model.modes : {};
  const groups = requestAssetGroups(request);
  for (const exclusive of Array.isArray(modes.exclusive) ? modes.exclusive : []) {
    if (exclusive.filter((name) => modeIsActive(name, groups)).length > 1) {
      throw new Error(`${model.label} 的素材模式互斥，请只保留一种参考模式`);
    }
  }
  const referenceVisuals = groups.reference_images.length + groups.reference_videos.length;
  if (modes.audio_requires_visual && groups.reference_audios.length && !referenceVisuals) {
    throw new Error(`${model.label} 的音频必须搭配参考图片或参考视频`);
  }
  const mixedReferenceMax = Number(modes.mixed_reference_max || 0);
  const referenceTotal = groups.reference_images.length + groups.reference_videos.length +
    groups.reference_audios.length;
  if (mixedReferenceMax > 0 && referenceTotal > mixedReferenceMax) {
    throw new Error(`${model.label} 的混合参考素材最多 ${mixedReferenceMax} 个`);
  }
}

function summaryRow(name, value) {
  const row = document.createElement("div");
  row.className = "confirm-row";
  const label = document.createElement("span");
  const content = document.createElement("span");
  label.textContent = name;
  content.textContent = value;
  row.append(label, content);
  return row;
}

function formatParameterValue(parameter, value) {
  if (parameter.type === "boolean") return value ? "启用" : "关闭";
  return String(value == null ? "" : value);
}

function billingSummary(model, request) {
  const warnings = model && model.warnings ? model.warnings : {};
  const rates = warnings.per_second_rates;
  const rateParameter = warnings.rate_parameter;
  const rate = rates && rateParameter ? Number(rates[request[rateParameter]]) : NaN;
  const duration = Number(request.duration);
  const note = String(warnings.billing_note || "请在提交前确认平台计费规则。");
  if (Number.isFinite(rate) && Number.isFinite(duration)) {
    return `预计输出费用 ¥${(duration * rate).toFixed(2)}（${duration} 秒 × ¥${rate.toFixed(2)}/秒）；${note}`;
  }
  return note;
}

async function openConfirmation() {
  showError("");
  try {
    const request = requestMetadata();
    validateRequest(request);
    await runMediaPreflight(request, true);
    state.pendingRequest = request;
    const model = selectedModel();
    const groups = ["image", "video", "audio"].map((kind) =>
      `${labels[kind]} ${request.assets.filter((asset) => asset.kind === kind).length}`).join(" · ");
    const primaryNames = new Set(["duration", "resolution", "aspect_ratio", "generate_audio"]);
    const extraParameters = (model && Array.isArray(model.parameters) ? model.parameters : [])
      .filter((parameter) => !primaryNames.has(parameter.name))
      .map((parameter) => summaryRow(
        parameter.label, formatParameterValue(parameter, request[parameter.name])));
    els.confirmSummary.replaceChildren(
      summaryRow("模型", model ? model.label : request.model),
      summaryRow("提示词", request.prompt),
      summaryRow("输出", `${request.duration} 秒 · ${request.resolution} · ${request.aspect_ratio}`),
      summaryRow("素材数量", groups),
      summaryRow("素材编号", request.assets.map((asset) => asset.label).join("、") || "无"),
      summaryRow("声音", request.generate_audio ? "生成" : "不生成"),
      ...extraParameters,
      summaryRow("保存文件", request.save_name),
    );
    els.costNote.textContent = billingSummary(model, request);
    els.confirmDialog.showModal();
  } catch (error) {
    showError(error.message);
  }
}

function mediaReportCard(report) {
  const card = document.createElement("article");
  card.className = "media-report media-report-card";
  const title = document.createElement("strong");
  title.textContent = report.label || "素材";
  card.append(title);

  const before = report.before || {};
  const after = report.after || before;
  const summary = document.createElement("p");
  if (report.changed) {
    summary.textContent = `优化前 ${formatBytes(before.bytes)} → 优化后 ${formatBytes(after.bytes)}`;
    const output = document.createElement("p");
    const quality = Number.isInteger(report.quality) ? ` · 质量 q${report.quality}` : "";
    output.textContent = `输出格式 ${String(after.format || "未知").toUpperCase()}${quality}`;
    const dimensions = document.createElement("p");
    const dimensionsChanged = before.width !== after.width || before.height !== after.height;
    dimensions.textContent = dimensionsChanged
      ? `尺寸 ${before.width}×${before.height} → ${after.width}×${after.height}`
      : `尺寸保持 ${after.width}×${after.height}`;
    card.append(summary, output, dimensions);
  } else {
    summary.textContent = after.bytes == null
      ? "已完成上传前检查"
      : `符合上传要求，使用原文件 ${formatBytes(after.bytes)}`;
    card.append(summary);
  }

  for (const notice of Array.isArray(report.notices) ? report.notices : []) {
    const message = document.createElement("p");
    const level = notice.level || "info";
    message.className = `media-notice media-notice-${level} ${level}`;
    message.textContent = notice.message || "";
    card.append(message);
  }
  return card;
}

function renderMediaReports(reports) {
  const safeReports = Array.isArray(reports) ? reports : [];
  els.mediaReports.replaceChildren(...safeReports.map(mediaReportCard));
  els.mediaReports.hidden = safeReports.length === 0;
}

function applyPreflightReports(reports) {
  const safeReports = Array.isArray(reports) ? reports : [];
  for (const asset of state.assets) {
    asset.mediaReport = safeReports.find((report) => report.label === asset.label) || null;
  }
  renderAssets();
  renderMediaReports(safeReports);
}

function multipartForm(request) {
  const form = new FormData();
  form.append("request", JSON.stringify(request));
  state.assets.forEach((asset) => form.append(asset.id, asset.file, asset.name));
  return form;
}

async function runMediaPreflight(request = null, required = false) {
  if (!state.assets.length) {
    applyPreflightReports([]);
    return { media_reports: [] };
  }
  const metadata = { ...(request || requestMetadata()) };
  if (!metadata.prompt) metadata.prompt = "素材预检查";
  metadata.confirm_extra_image_cost = true;
  if (state.preflightController) state.preflightController.abort();
  const controller = new AbortController();
  state.preflightController = controller;
  const version = ++state.preflightVersion;
  try {
    const payload = await readJSON(await fetch("/api/preflight", {
      method: "POST",
      headers: { "X-VidFast-Session": state.sessionToken },
      body: multipartForm(metadata),
      signal: controller.signal,
    }));
    if (version !== state.preflightVersion) return payload;
    applyPreflightReports(payload.media_reports);
    if (payload.cleanup_warning) showError(payload.cleanup_warning);
    return payload;
  } catch (error) {
    if (error && error.name === "AbortError") return null;
    if (required) throw error;
    showError(`素材预检查失败：${error.message}`);
    return null;
  } finally {
    if (state.preflightController === controller) state.preflightController = null;
  }
}

function scheduleMediaPreflight(delay = 500) {
  window.clearTimeout(state.preflightTimer);
  if (!state.assets.length) {
    if (state.preflightController) state.preflightController.abort();
    applyPreflightReports([]);
    return;
  }
  state.preflightTimer = window.setTimeout(() => runMediaPreflight(), delay);
}

function applyMediaReportsToAssets(job) {
  const reports = Array.isArray(job.media_reports) ? job.media_reports : [];
  const jobAssets = Array.isArray(job.assets) ? job.assets : [];
  for (const asset of state.assets) {
    const jobAsset = jobAssets.find((item) =>
      (item.field_id && item.field_id === asset.id) ||
      (item.label === asset.label && item.kind === asset.kind && item.name === asset.name));
    asset.mediaReport = jobAsset
      ? reports.find((report) => report.label === jobAsset.label) || null
      : null;
  }
  renderAssets();
}

function renderJob(job) {
  els.statusPanel.className = "job-status";
  els.statusPanel.replaceChildren();
  const title = document.createElement("h2");
  const detail = document.createElement("p");
  if (job.status === "queued") {
    title.textContent = "任务已进入队列";
    detail.textContent = "正在等待平台开始处理…";
  } else if (job.status === "submitting") {
    title.textContent = "正在提交素材";
    detail.textContent = "正在建立平台任务，请勿关闭本地服务。";
  } else if (job.status === "running") {
    title.textContent = "正在生成视频";
    detail.textContent = job.provider_status ? `平台状态：${job.provider_status}` : "素材已上传，可从左侧任务栏继续查看。";
  } else if (job.status === "downloading") {
    title.textContent = "视频已生成，正在保存";
    detail.textContent = "正在将成片下载到本地输出目录。";
  } else if (job.status === "succeeded") {
    title.textContent = "生成完成";
    detail.textContent = job.saved_path ? `已保存：${job.saved_path}` : "视频已保存到本地。";
  } else if (job.status === "download_failed") {
    title.textContent = "视频已生成，本地下载失败";
    detail.textContent = job.error || "可通过下方平台地址尝试恢复视频。";
  } else if (job.status === "poll_error") {
    title.textContent = "暂时无法查询任务";
    detail.textContent = job.error || "任务可能仍在平台运行，请稍后重新查询。";
  } else if (job.status === "interrupted") {
    title.textContent = "任务在提交时中断";
    detail.textContent = job.error || "该任务没有取得平台任务 ID，无法自动恢复。";
  } else {
    title.textContent = "生成失败";
    detail.textContent = job.error || "平台没有返回可用结果。";
  }
  els.statusPanel.append(title, detail);
  renderMediaReports(job.media_reports);
  applyMediaReportsToAssets(job);
  const taskLabel = job.task_id || job.local_job_id;
  if (taskLabel) {
    const task = document.createElement("p");
    task.className = "task-id";
    task.textContent = `${job.task_id ? "平台任务 ID" : "本地任务 ID"}：${taskLabel}`;
    els.statusPanel.append(task);
  }
  const recoveryURL = safeHTTPURL(job.source_url);
  if (recoveryURL) {
    const recovery = document.createElement("a");
    recovery.className = "recovery-link";
    recovery.href = recoveryURL;
    recovery.target = "_blank";
    recovery.rel = "noopener noreferrer";
    recovery.textContent = "打开平台视频地址";
    els.statusPanel.append(recovery);
  }
  if (job.can_retry && job.local_job_id) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "secondary-button retry-button";
    retry.textContent = "重新查询";
    retry.addEventListener("click", () => {
      state.pollFailures = 0;
      setBusy(true);
      pollJob(job.local_job_id);
    });
    els.statusPanel.append(retry);
  }
}

function schedulePoll(jobId, delay = 1800) {
  window.clearTimeout(state.pollTimer);
  state.pollTimer = window.setTimeout(() => pollJob(jobId), delay);
}

async function pollJob(jobId) {
  try {
    const response = await fetch(`/api/jobs/${jobId}`);
    const job = await readJSON(response);
    job.local_job_id = jobId;
    state.pollFailures = 0;
    const selected = state.selectedJobId === jobId;
    if (selected) renderJob(job);
    loadJobs();
    if (job.status === "succeeded") {
      if (selected) {
        els.resultVideo.src = safeLocalMediaURL(job.media_url, jobId);
        els.resultVideo.hidden = false;
        els.statusPanel.classList.add("compact");
      }
      if (state.activeJob === jobId) setBusy(false);
    } else if (["failed", "download_failed", "interrupted"].includes(job.status)) {
      if (state.activeJob === jobId) setBusy(false);
    } else {
      schedulePoll(jobId);
    }
  } catch (error) {
    state.pollFailures += 1;
    const selected = state.selectedJobId === jobId;
    if (state.pollFailures <= 5) {
      if (selected) {
        showError(`任务查询暂时失败，正在重试（${state.pollFailures}/5）：${error.message}`);
        renderJob({
          status: "running", local_job_id: jobId,
          provider_status: "本地连接中断，任务可能仍在平台运行",
        });
      }
      schedulePoll(jobId, Math.min(1800 * (2 ** state.pollFailures), 10000));
    } else {
      if (selected) {
        showError("");
        renderJob({
          status: "poll_error", local_job_id: jobId,
          error: `连续查询失败：${error.message}`, can_retry: true,
        });
      }
      if (state.activeJob === jobId) setBusy(false);
    }
  }
}

function setBusy(value) {
  els.sendButton.disabled = value;
  els.confirmSubmit.disabled = value;
  els.sendButton.setAttribute("aria-busy", String(value));
}

async function submitJob() {
  if (!state.pendingRequest) return;
  const request = state.pendingRequest;
  const selected = selectedModel();
  const warnings = selected && selected.warnings ? selected.warnings : {};
  const imageCostAfter = Number(warnings.image_cost_after);
  const imageCostEach = Number(warnings.image_cost_each);
  const hasExtraImageCost = warnings.image_cost_after != null &&
    Number.isFinite(imageCostAfter) && Number.isFinite(imageCostEach) && imageCostEach > 0;
  const extraImages = hasExtraImageCost
    ? Math.max(0, state.assets.filter((asset) => asset.kind === "image").length - imageCostAfter)
    : 0;
  if (extraImages > 0 && !request.confirm_extra_image_cost) {
    const accepted = window.confirm(
      `第 ${imageCostAfter + 1} 张起每张图片约 ${imageCostEach} 元。本次有 ${extraImages} 张额外图片，是否继续？`
    );
    if (!accepted) return;
    request.confirm_extra_image_cost = true;
  }
  els.confirmDialog.close();
  setBusy(true);
  showError("");
  els.resultVideo.hidden = true;
  els.resultVideo.removeAttribute("src");
  renderJob({ status: "queued" });
  const form = multipartForm(request);
  try {
    const response = await fetch("/api/jobs", {
      method: "POST",
      headers: { "X-VidFast-Session": state.sessionToken },
      body: form,
    });
    const payload = await readJSON(response);
    state.activeJob = payload.job_id;
    state.selectedJobId = payload.job_id;
    state.pollFailures = 0;
    loadJobs();
    schedulePoll(payload.job_id);
  } catch (error) {
    showError(error.message);
    renderJob({ status: "failed", error: error.message });
    setBusy(false);
  }
}

function updateKeyState(configured, baseURL = "") {
  els.keyStatus.classList.toggle("configured", configured);
  els.keyStatusText.textContent = configured ? "连接已配置" : "需要配置连接";
  els.keyStatus.title = baseURL || "配置 API 连接";
}

function selectedProbeModel() {
  const models = state.bootstrap && Array.isArray(state.bootstrap.models)
    ? state.bootstrap.models : [];
  return models.find((model) => model.id === els.probeModel.value);
}

function multipartImageRule(model) {
  return model && model.assets && model.assets.image &&
    model.assets.image.transports && model.assets.image.transports.multipart
    ? model.assets.image.transports.multipart : {};
}

function imageCapability(model) {
  const capabilities = state.bootstrap && state.bootstrap.image_capabilities
    ? state.bootstrap.image_capabilities : {};
  const existing = model ? capabilities[model.id] : null;
  if (existing) return existing;
  return {
    registry_default: multipartImageRule(model),
    last_valid: null,
  };
}

function formatCapabilityTime(value) {
  const date = new Date(Number(value || 0) * 1000);
  if (Number.isNaN(date.getTime())) return "未知时间";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).format(date);
}

function probeResultKey(modelId, baseURL) {
  return `${String(baseURL || "")}\n${String(modelId || "")}`;
}

function probeIsActive(probe) {
  return Boolean(probe && ["starting", "running", "cancelling"].includes(probe.status));
}

function probeStageStates(probe, relevant) {
  const states = probeStages.map(() => "pending");
  if (!relevant) return states;
  if (probe.status === "succeeded") return probeStages.map(() => "done");
  if (probe.status === "cancelled") {
    const reachedSizes = ["group_created", "uploading", "measured"].includes(probe.stage);
    const measured = probe.stage === "measured";
    states[0] = reachedSizes ? "done" : "cancelled";
    states[1] = reachedSizes ? "done" : "pending";
    states[2] = reachedSizes ? "done" : "pending";
    states[3] = measured ? "done" : (reachedSizes ? "cancelled" : "pending");
    states[4] = "done";
    states[5] = "skipped";
    return states;
  }
  if (probe.status === "failed") {
    if (["group_created", "uploading"].includes(probe.stage)) {
      states[0] = "done";
      states[1] = "done";
      states[2] = "done";
      states[3] = "failed";
    } else if (probe.stage === "measured") {
      states[0] = "done";
      states[1] = "done";
      states[2] = "done";
      states[3] = "done";
      states[4] = "failed";
    } else {
      states[0] = "failed";
    }
    return states;
  }
  if (probe.stage === "starting") {
    states[0] = "active";
  } else if (probe.stage === "group_created") {
    states[0] = "done";
    states[1] = "done";
    states[2] = "done";
    states[3] = "active";
  } else if (probe.stage === "uploading") {
    states[0] = "done";
    states[1] = "done";
    states[2] = "done";
    states[3] = "active";
  } else if (probe.stage === "measured") {
    states[0] = "done";
    states[1] = "done";
    states[2] = "done";
    states[3] = "done";
    states[4] = "active";
  } else if (probe.stage === "cancelling") {
    states[0] = "done";
    states[1] = "done";
    states[2] = "done";
    states[3] = "cancelled";
    states[4] = "active";
  }
  return states;
}

function probeStatusText(probe, relevant, lastResult) {
  if (!relevant) {
    return lastResult
      ? `上次有效结果：已观测 ${formatBytes(lastResult.observed_bytes)}，安全目标 ${formatBytes(lastResult.safe_bytes)}`
      : "尚无当前会话的有效检测结果";
  }
  if (probe.status === "succeeded") {
    return `检测完成：已观测 ${formatBytes(probe.observed_bytes)}，安全目标 ${formatBytes(probe.safe_bytes)}`;
  }
  if (probe.status === "failed") {
    const preserved = lastResult
      ? `；保留上次有效结果：已观测 ${formatBytes(lastResult.observed_bytes)}，安全目标 ${formatBytes(lastResult.safe_bytes)}`
      : "";
    return `检测无结论：${probe.error || "未能确认上传上限"}${preserved}`;
  }
  if (probe.status === "cancelled") return "检测已取消；未保存新的上传上限";
  if (probe.status === "cancelling") return "正在取消并清理临时素材组…";
  if (probe.stage === "uploading") {
    const requested = probe.requested_bytes ? `，本次 ${formatBytes(probe.requested_bytes)}` : "";
    return `正在进行尺寸测试（第 ${Number(probe.attempts || 0)} 次${requested}）`;
  }
  if (probe.stage === "group_created") return "连接与认证成功，临时素材组已创建";
  if (probe.stage === "measured") return "尺寸测试完成，正在清理临时素材组并保存结果";
  return "正在连接并验证认证信息…";
}

function renderProbePanel() {
  const model = selectedProbeModel();
  const baseURL = state.bootstrap ? state.bootstrap.base_url : "";
  const configuration = model && model.probe ? model.probe : {};
  const capability = imageCapability(model);
  const rule = capability.registry_default || multipartImageRule(model);
  const supported = Boolean(configuration.supported);
  const probe = state.probeState;
  const relevant = Boolean(probe && probe.model === (model && model.id) &&
    probe.base_url === baseURL && probe.status !== "idle");
  const active = probeIsActive(probe);
  const key = probeResultKey(model && model.id, baseURL);
  if (relevant && probe.probe_id &&
      ["starting", "group_created", "uploading", "measured"].includes(probe.stage)) {
    state.probeStagesById[probe.probe_id] = probe.stage;
  }
  const displayProbe = relevant && probe.probe_id && probe.stage === "complete"
    ? { ...probe, stage: state.probeStagesById[probe.probe_id] || probe.stage }
    : probe;
  if (relevant && probe.status === "succeeded") state.lastProbeResults[key] = probe;
  const lastResult = capability.last_valid || state.lastProbeResults[key];

  const defaults = [];
  if (rule.safe_bytes) defaults.push(`安全目标 ${formatBytes(rule.safe_bytes)}`);
  if (rule.hard_bytes) defaults.push(`硬上限 ${formatBytes(rule.hard_bytes)}`);
  els.probeContext.textContent = `${model ? model.label : "未选择模型"} · ${baseURL || "尚未保存 Base URL"} · 注册表默认：${defaults.join("，") || "未声明"}`;
  els.probeSupport.textContent = supported
    ? "预计 6–8 次素材上传，不创建视频任务；检测只使用自动生成的空白 BMP。"
    : `使用注册表实测上限 ${formatBinaryLimit(rule.hard_bytes)}；任务接口不用于探测`;
  els.probeLastResult.textContent = lastResult
    ? `上次有效检测：${formatCapabilityTime(lastResult.checked_at)} · observed ${formatBytes(lastResult.observed_bytes)} · safe ${formatBytes(lastResult.safe_bytes)} · source ${lastResult.source || "manual_probe"}`
    : `上次有效检测：无 · 当前使用注册表默认：observed ${formatBytes(rule.hard_bytes)} · safe ${formatBytes(rule.safe_bytes)} · source ${rule.source || "registry"}`;
  els.probeStatus.textContent = probeStatusText(displayProbe, relevant, lastResult);

  const stageStates = probeStageStates(displayProbe || {}, relevant);
  els.probeProgress.replaceChildren(...probeStages.map((stage, index) => {
    const item = document.createElement("li");
    item.dataset.state = stageStates[index];
    const label = document.createElement("span");
    label.textContent = stage.label;
    const status = document.createElement("span");
    const statusLabels = {
      pending: "等待", active: "进行中", done: "完成", failed: "失败",
      cancelled: "已取消", skipped: "未保存",
    };
    status.textContent = statusLabels[stageStates[index]];
    item.append(label, status);
    return item;
  }));
  els.probeCleanupWarning.textContent = relevant && probe.cleanup_warning
    ? `清理提醒：${probe.cleanup_warning}` : "";
  els.probeCleanupWarning.hidden = !els.probeCleanupWarning.textContent;
  els.probeStart.disabled = !supported || active;
  els.probeCancel.disabled = !active;
  els.probeReset.disabled = !supported || active;
  els.probeModel.disabled = active;
}

function scheduleProbePoll(delay = 2000) {
  window.clearTimeout(state.probeTimer);
  state.probeTimer = window.setTimeout(pollProbe, delay);
}

async function refreshProbeState() {
  try {
    state.probeState = await readJSON(await fetch("/api/probe", {
      headers: { "X-VidFast-Session": state.sessionToken },
    }));
    state.probePollFailures = 0;
    if (state.probeState.status === "succeeded") {
      await refreshConnectionCapabilities(false);
    }
    renderProbePanel();
    if (probeIsActive(state.probeState)) scheduleProbePoll();
  } catch (error) {
    state.probePollFailures += 1;
    els.probeStatus.textContent = `无法读取检测状态：${error.message}`;
    if (probeIsActive(state.probeState) && state.probePollFailures <= 5) {
      scheduleProbePoll(Math.min(2000 * (2 ** (state.probePollFailures - 1)), 10000));
    }
  }
}

async function refreshConnectionCapabilities(render = true) {
  const bootstrap = await readJSON(await fetch("/api/bootstrap"));
  state.bootstrap.configured = bootstrap.configured;
  state.bootstrap.base_url = bootstrap.base_url;
  state.bootstrap.image_capabilities = bootstrap.image_capabilities || {};
  state.sessionToken = bootstrap.session_token;
  updateKeyState(bootstrap.configured, bootstrap.base_url);
  if (render) renderProbePanel();
  scheduleMediaPreflight();
  return bootstrap;
}

async function pollProbe() {
  await refreshProbeState();
}

async function startProbe() {
  const model = selectedProbeModel();
  if (!model || !model.probe || !model.probe.supported) return;
  const capturedBaseURL = state.bootstrap.base_url || "";
  const accepted = window.confirm(
    `模型：${model.label}\nBase URL：${capturedBaseURL}\n\n预计 6–8 次素材上传，不创建视频任务。\n将创建并清理临时素材组，确认继续？`
  );
  if (!accepted) return;
  window.clearTimeout(state.probeTimer);
  state.probePollFailures = 0;
  els.probeStart.disabled = true;
  try {
    state.probeState = await readJSON(await fetch("/api/probe", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-VidFast-Session": state.sessionToken,
      },
      body: JSON.stringify({ model: model.id }),
    }));
    renderProbePanel();
    scheduleProbePoll();
  } catch (error) {
    renderProbePanel();
    els.probeStatus.textContent = `无法开始检测：${error.message}`;
  }
}

async function cancelProbe() {
  if (!probeIsActive(state.probeState)) return;
  try {
    state.probeState = await readJSON(await fetch("/api/probe", {
      method: "DELETE",
      headers: { "X-VidFast-Session": state.sessionToken },
    }));
    renderProbePanel();
    scheduleProbePoll();
  } catch (error) {
    els.probeStatus.textContent = `取消检测失败：${error.message}`;
  }
}

async function resetProbeCapability() {
  const model = selectedProbeModel();
  if (!model || !model.probe || !model.probe.supported) return;
  if (!window.confirm(`恢复 ${model.label} 在当前 Base URL 下的注册表默认上传上限？`)) return;
  try {
    await readJSON(await fetch(`/api/capabilities?model=${encodeURIComponent(model.id)}`, {
      method: "DELETE",
      headers: { "X-VidFast-Session": state.sessionToken },
    }));
    const capability = imageCapability(model);
    capability.last_valid = null;
    delete state.lastProbeResults[probeResultKey(model.id, state.bootstrap.base_url)];
    if (state.probeState && state.probeState.model === model.id) state.probeState = null;
    renderProbePanel();
    scheduleMediaPreflight();
    els.probeStatus.textContent = "已恢复注册表默认上传上限";
  } catch (error) {
    els.probeStatus.textContent = `恢复默认失败：${error.message}`;
  }
}

async function saveConfig(event) {
  event.preventDefault();
  const baseURL = els.baseURLInput.value.trim();
  if (!baseURL) return;
  els.keySave.disabled = true;
  try {
    const response = await fetch("/api/config", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-VidFast-Session": state.sessionToken,
      },
      body: JSON.stringify({
        base_url: baseURL,
        api_key: els.keyInput.value.trim(),
      }),
    });
    const payload = await readJSON(response);
    state.bootstrap.base_url = payload.base_url;
    els.baseURLInput.value = payload.base_url;
    els.keyInput.value = "";
    updateKeyState(payload.configured, payload.base_url);
    await refreshConnectionCapabilities();
    els.keyDialog.close();
    showError("");
  } catch (error) {
    showError(error.message);
  } finally {
    els.keySave.disabled = false;
  }
}

function bindEvents() {
  els.taskToggle.addEventListener("click", () => setSidebar(true));
  els.sidebarClose.addEventListener("click", () => setSidebar(false));
  els.sidebarBackdrop.addEventListener("click", () => setSidebar(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && document.body.classList.contains("sidebar-open")) {
      setSidebar(false);
    }
  });
  els.addAssets.addEventListener("click", () => els.assetInput.click());
  els.assetInput.addEventListener("change", () => {
    addFiles(els.assetInput.files);
    els.assetInput.value = "";
  });
  els.modelSelect.addEventListener("change", updateModelSettings);
  els.settingsToggle.addEventListener("click", () => {
    const opening = els.settingsPanel.hidden;
    els.settingsPanel.hidden = !opening;
    els.settingsToggle.setAttribute("aria-expanded", String(opening));
  });
  els.sendButton.addEventListener("click", openConfirmation);
  els.prompt.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      openConfirmation();
    }
  });
  els.confirmSubmit.addEventListener("click", (event) => {
    event.preventDefault();
    submitJob();
  });
  els.keyStatus.addEventListener("click", () => {
    els.baseURLInput.value = state.bootstrap.base_url || "";
    els.probeModel.value = els.modelSelect.value;
    renderProbePanel();
    els.keyDialog.showModal();
    refreshConnectionCapabilities().catch((error) => {
      els.probeStatus.textContent = `无法读取上传能力：${error.message}`;
    });
    refreshProbeState();
  });
  els.keyClose.addEventListener("click", () => els.keyDialog.close());
  els.keyForm.addEventListener("submit", saveConfig);
  els.probeModel.addEventListener("change", () => {
    renderProbePanel();
    refreshConnectionCapabilities().catch((error) => {
      els.probeStatus.textContent = `无法读取上传能力：${error.message}`;
    });
  });
  els.probeStart.addEventListener("click", startProbe);
  els.probeCancel.addEventListener("click", cancelProbe);
  els.probeReset.addEventListener("click", resetProbeCapability);
  for (const eventName of ["dragenter", "dragover"]) {
    els.composer.addEventListener(eventName, (event) => {
      event.preventDefault();
      els.composer.classList.add("dragging");
    });
  }
  for (const eventName of ["dragleave", "drop"]) {
    els.composer.addEventListener(eventName, (event) => {
      event.preventDefault();
      els.composer.classList.remove("dragging");
    });
  }
  els.composer.addEventListener("drop", (event) => addFiles(event.dataTransfer.files));
}

async function initialize() {
  Object.assign(els, {
    composer: byId("composer"), prompt: byId("prompt"), assetStrip: byId("asset-strip"),
    assetInput: byId("asset-input"), addAssets: byId("add-assets"), assetCount: byId("asset-count"),
    modelSelect: byId("model-select"), settingsToggle: byId("settings-toggle"),
    settingsPanel: byId("settings-panel"), modelParameters: byId("model-parameters"),
    saveName: byId("save-name"),
    sendButton: byId("send-button"), errorBanner: byId("error-banner"), statusPanel: byId("status-panel"),
    mediaReports: byId("media-reports"),
    resultVideo: byId("result-video"), confirmDialog: byId("confirm-dialog"),
    confirmSummary: byId("confirm-summary"), costNote: byId("cost-note"), confirmSubmit: byId("confirm-submit"),
    keyDialog: byId("key-dialog"), keyForm: byId("key-form"), keyInput: byId("key-input"),
    baseURLInput: byId("base-url-input"),
    keySave: byId("key-save"), keyClose: byId("key-close"), keyStatus: byId("key-status"),
    keyStatusText: byId("key-status-text"), taskSidebar: byId("task-sidebar"),
    taskList: byId("task-list"), taskToggle: byId("task-toggle"), sidebarClose: byId("sidebar-close"),
    sidebarBackdrop: byId("sidebar-backdrop"), historyWarning: byId("history-warning"),
    probeModel: byId("probe-model"), probeStart: byId("probe-start"),
    probeCancel: byId("probe-cancel"), probeReset: byId("probe-reset"),
    probeStatus: byId("probe-status"), probeProgress: byId("probe-progress"),
    probeLastResult: byId("probe-last-result"),
    probeContext: byId("probe-context"), probeSupport: byId("probe-support"),
    probeCleanupWarning: byId("probe-cleanup-warning"),
  });
  bindEvents();
  try {
    state.bootstrap = await readJSON(await fetch("/api/bootstrap"));
    state.sessionToken = state.bootstrap.session_token;
    els.modelSelect.replaceChildren(...state.bootstrap.models.map((model) => {
      const option = document.createElement("option");
      option.value = model.id;
      option.textContent = model.label;
      return option;
    }));
    els.probeModel.replaceChildren(...state.bootstrap.models.map((model) => {
      const option = document.createElement("option");
      option.value = model.id;
      option.textContent = model.label;
      return option;
    }));
    for (const model of state.bootstrap.models) {
      state.modelValues[model.id] = Object.fromEntries(
        model.parameters.map((parameter) => [parameter.name, parameter.default]));
    }
    updateModelSettings();
    els.probeModel.value = els.modelSelect.value;
    els.baseURLInput.value = state.bootstrap.base_url || "";
    updateKeyState(state.bootstrap.configured, state.bootstrap.base_url);
    renderProbePanel();
    loadJobs();
    if (!state.bootstrap.configured) {
      els.keyDialog.showModal();
      refreshProbeState();
    }
  } catch (error) {
    showError(`无法连接本地服务：${error.message}`);
    updateKeyState(false, "");
  }
}

window.addEventListener("DOMContentLoaded", initialize);
