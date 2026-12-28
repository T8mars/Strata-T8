"use strict";
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="strata-setup-token"]').content;
let initialized = false, redirect = new URLSearchParams(location.search).get("enter") === "1", state = null, polling = false, choosing = false, preparedPath = null;
let updateStartedAt = 0, statusRevision = 0, updatePosting = false;
let networkPosting = false, networkApplying = false;
let modelHasVision = false;
let selectedFamily = null, qwenSettings = null, shapeSelected = false, q4Temporal = false, previousModelId = null;
let editedContext = null, editedContextPath = null;
let confirmedPort = null, confirmedScope = 'local';
let checkedModelPath = null, modelCheckSerial = 0, scanSerial = 0, backupListSerial = 0;
async function api(path, body) {
  const options = {headers: {"X-Strata-Setup-Token": token}, cache: "no-store"};
  if (body !== undefined) { options.method = "POST"; options.headers["Content-Type"] = "application/json"; options.body = JSON.stringify(body); }
  const statusRequest = ['/api/status', '/api/identity'].includes(path);
  const controller = statusRequest || ['/api/update/check','/api/update/start','/api/update/restore'].includes(path) ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), statusRequest ? 5000 : 15000) : null;
  if (controller) options.signal = controller.signal;
  try {
    const response = await fetch(path, options);
    const result = await response.json();
    if (!response.ok) { const error = new Error(result.error || "操作未完成，请重试。"); error.responseReceived = true; throw error; }
    return result;
  } finally { if (timer !== null) clearTimeout(timer); }
}
function fail(error, before = 'log-box') {
  const box = $('error-box');
  delete box.dataset.pollError;
  if (box.nextElementSibling !== $(before)) $(before).before?.(box);
  const raw = error.message || String(error);
  const trace = $('error-trace');
  const technical = raw.includes('Traceback (most recent call last):');
  const summary = raw.includes('Not enough space to prepare the Qwen4 GGUF')
    ? '模型缓存所在磁盘空间不足。请释放空间，或在启动前用 STRATA_T8_MODEL_CACHE 指定已有缓存目录。'
    : technical ? (raw.match(/^[\w.]+(?:Error|Exception): .+$/m)?.[0] || '配置失败，请查看技术详情。') : raw;
  $('error-detail').textContent = summary;
  if (trace) {
    if ($('error-raw').textContent !== raw) trace.open = false;
    trace.hidden = !technical;
    $('error-raw').textContent = technical ? raw : '';
  }
  box.hidden = false;
}
function clearError() { $("error-box").hidden = true; }
function resetModelCheck() {
  modelCheckSerial++;
  $('check-result').hidden = true;
  if ($('ds-components')) $('ds-components').hidden = true;
  renderCheckedModelId();
  clearError();
}
function markSelectedModel() {
  refreshEngineControls();
  if (checkedModelPath && checkedModelPath !== $("model-path").value.trim()) renderCheckedModelId();
  for (const card of $("candidates").querySelectorAll(".candidate")) {
    const selected = card.dataset.path === $("model-path").value.trim();
    card.classList.toggle("selected", selected); card.querySelector('.candidate-select').setAttribute("aria-pressed", String(selected));
  }
}
function renderModelIds() {
  for (const card of $('candidates').querySelectorAll('.candidate')) {
    const live = !$('api-connection').hidden && state?.model?.path?.toLowerCase() === card.dataset.path.toLowerCase();
    const field = card.querySelector('.candidate-api-id');
    if (!field) continue;
    const value = live ? $('api-model-id').value : card.dataset.apiModelId;
    if (field.value !== value) { card.querySelector('.candidate-copy-status').textContent = ''; field.value = value; }
    field.title = value;
    card.querySelector('.candidate-api-label').textContent = live ? '当前 API 模型 ID' : '配置后的 API 模型 ID';
  }
}
function localChatURL(value) {
  try { const u = new URL(value); if (u.protocol === "http:" && u.hostname === "127.0.0.1" && u.pathname === "/" && !u.username && !u.password && !u.search && !u.hash) return u.href; } catch (e) {}
  return null;
}
function renderChatLinks(chat, model) {
  const top = $('top-chat');
  const entry = $('enter-chat');
  entry.hidden = !chat;
  for (const link of [entry, top]) {
    if (!link) continue;
    if (chat) link.href = chat;
    else link.removeAttribute('href');
  }
  if (top) {
    top.setAttribute('aria-disabled', String(!chat));
    top.title = chat ? '进入当前服务的聊天' + (model ? ' · ' + model : '') : '服务就绪后可进入聊天';
  }
}
function renderApiConnection(current, chat) {
  const info = current.api_connection;
  const model = info?.model_id;
  const base = chat ? chat + 'v1' : null;
  // WHATWG URL serialization omits HTTP's default port, but the API may send :80 explicitly.
  let matchesBase = false;
  try { matchesBase = !!base && typeof info?.base_url === 'string' && new URL(info.base_url).href === base; } catch (_) {}
  const visible = !!(current.running && !choosing && matchesBase &&
    typeof model === 'string' && model.trim() && model.length <= 200 && !/[\x00-\x1f\x7f]/.test(model));
  const nextModel = visible ? model : '';
  if ($('api-model-id').value !== nextModel || $('api-base-url').value !== (visible ? base : '')) $('api-copy-status').textContent = '';
  $('api-connection').hidden = !visible;
  if ($('api-model-id').value !== nextModel) $('api-model-id').value = nextModel;
  if ($('api-base-url').value !== (visible ? base : '')) $('api-base-url').value = visible ? base : '';
  $('copy-api-model').disabled = !visible; $('copy-api-base').disabled = !visible;
  $('api-key-hint').textContent = visible ? (info.api_key_required ? 'API Key：填写你为此服务设置的密钥。' : '当前服务未启用 API Key；客户端要求填写时，可填本地占位值 strata。') : '';
  $('api-models-link').hidden = !visible;
  if (visible) $('api-models-link').href = base + '/models'; else $('api-models-link').removeAttribute('href');
  const lan = visible && info.api_key_required ? (info.lan_base_urls || []).filter(value => validLanBase(value, new URL(base).port)) : [];
  $('lan-connection').hidden = !lan.length;
  if ($('lan-base-url').value !== (lan[0] || '')) $('api-copy-status').textContent = '';
  $('lan-base-url').value = lan[0] || '';
  $('lan-alt-addresses').textContent = lan.length > 1 ? '其他网卡地址：' + lan.slice(1).join('；') : '';
  $('copy-lan-base').disabled = !lan.length;
}
function validLanBase(value, port) {
  try {
    const u = new URL(value), a = u.hostname.split('.').map(Number);
    return u.protocol === 'http:' && (u.port || '80') === (port || '80') && u.pathname === '/v1' && !u.search && !u.hash && !u.username && !u.password &&
      /^\d+\.\d+\.\d+\.\d+$/.test(u.hostname) && a.every(x => x >= 0 && x <= 255) &&
      (a[0] === 10 || (a[0] === 192 && a[1] === 168) || (a[0] === 172 && a[1] >= 16 && a[1] <= 31));
  } catch(e) { return false; }
}
async function copyModelField(field, status, available = () => true) {
  const value = field.value;
  if (!available() || !value) return;
  try {
    if (!globalThis.navigator?.clipboard?.writeText) throw new Error('clipboard unavailable');
    await navigator.clipboard.writeText(value);
    if (available() && field.value === value) status.textContent = '已复制。';
  } catch (e) {
    if (available() && field.value === value) {
      field.focus(); field.select();
      let copied = false;
      try { copied = !!document.execCommand?.('copy'); } catch (e) {}
      status.textContent = copied ? '已复制。' : '请按 Ctrl+C 复制已选中的内容。';
    }
  }
}
async function copyApiValue(id) {
  await copyModelField($(id), $('api-copy-status'), () => !$('api-connection').hidden);
}
function renderCheckedModelId(model = null) {
  if (!$('checked-api-model')) return;
  const id = model?.api_model_id;
  const valid = typeof id === 'string' && id.trim() && id.length <= 200 && model.path === $('model-path').value.trim();
  $('checked-api-model').hidden = !valid;
  $('checked-api-model-id').value = valid ? id : '';
  $('checked-api-copy-status').textContent = '';
  checkedModelPath = valid ? model.path : null;
}
if ($('copy-checked-api-model')) $('copy-checked-api-model').onclick = () => copyModelField(
  $('checked-api-model-id'), $('checked-api-copy-status'),
  () => !$('checked-api-model').hidden && checkedModelPath === $('model-path').value.trim());
function setupJobBusy(current) {
  return ["preparing", "configuring", "starting", "stopping", "updating"].includes(current?.job?.state);
}
function render(current) {
  if (updatePosting && state?.job.state === 'updating' && current.job.state !== 'updating') {
    current = {...current, job:state.job};
  }
  state = current;
  const first = !initialized;
  if (first) {
    const d = current.defaults;
    $("model-path").value = d.path || ""; $("port").value = d.port; $("context").value = String(d.context);
    confirmedPort = d.port;
    $("backend").value = d.backend; $("vision").value = d.vision; $("native-video").checked = d.native_video;
    if ($('q4-mtp')) $('q4-mtp').checked = d.qwen4_mtp === 'on';
    if ($('q4-loop')) $('q4-loop').checked = d.qwen4_loop === 'on';
    if ($('runtime-lane')) $('runtime-lane').value = d.runtime_lane || 'compat';
    $('deepseek-speed').value = d.speed || 'full';
    if (current.model) applyModelCapabilities(current.model);
    $("browse").hidden = !current.folder_picker;
    if ($('browse-deepseek')) $('browse-deepseek').hidden = !current.folder_picker;
    $("download-path").value = d.path || "";
    $('api-scope').value = confirmedScope = current.network?.scope === 'lan' ? 'lan' : 'local';
    if (current.configuration_error && !current.job.error) {
      fail('上次保存的配置无法读取，请检查模型目录和 API 设置。\n' + current.configuration_error, 'candidates');
    }
    initialized = true;
  }
  if (current.running && current.job.state === 'ready') {
    const actualPort = current.defaults?.port;
    if (Number.isInteger(actualPort) && actualPort >= 1 && actualPort <= 65535) {
      // Follow a completed restart's port fallback, preserving unsaved edits.
      if (Number($("port").value) === confirmedPort) $("port").value = String(actualPort);
      confirmedPort = actualPort;
    }
  }
  const actualScope = current.network?.scope;
  if (actualScope === 'local' || actualScope === 'lan') {
    if ($('api-scope').value === confirmedScope) $('api-scope').value = actualScope;
    confirmedScope = actualScope;
  }
  const busy = setupJobBusy(current);
  const blocked = busy || choosing || networkPosting;
  if (blocked) backupListSerial++;
  if (networkApplying && !busy) {
    networkApplying = false;
    $('network-save-status').textContent = current.job.error || current.job.state === 'error'
      ? 'API 设置未应用，请查看服务状态和错误详情。'
      : 'API 访问设置已保存。' + (current.running ? '服务已重新启动。' : '启动模型服务后生效。');
  }
  for (const id of ['api-scope','network-key','generate-network-key','copy-network-key','clear-network-key','save-network']) $(id).disabled = blocked;
  $('clear-network-key').disabled = blocked || $('api-scope').value === 'lan';
  if ($('api-scope').value === 'lan') $('clear-network-key').checked = false;
  $('network-key-status').textContent = current.network?.api_key_configured ? '已有密钥；页面不回显。留空保留，填写新值则替换。' : '尚未设置密钥。局域网模式必须先设置。';
  for (const id of ["model-path", "browse", "check", "scan", "port", "context", "backend", "vision", "native-video", "deepseek-speed", "save"]) $(id).disabled = blocked;
  for (const id of ['runtime-lane', 'q4-mtp', 'q4-loop', 'shape-archive', 'browse-deepseek']) if ($(id)) $(id).disabled = blocked;
  if ($('glimmer-draft')) $('glimmer-draft').disabled = blocked || $('glimmer-draft').dataset?.missing === '1';
  if ($('comfy-port')) $('comfy-port').disabled = blocked || $('glimmer-comfy').hidden;
  syncVisionControls();
  for (const id of ["download-path", "download-consent", "prepare"]) $(id).disabled = blocked || current.running;
  for (const cls of ['.candidate-select', '.candidate-turbo'])
    for (const button of $("candidates").querySelectorAll(cls)) button.disabled = blocked;
  $("running-notice").hidden = !current.running;
  $("save").textContent = current.running ? "保存并切换模型" : "保存并进入";
  markSelectedModel();
  $("start").hidden = !current.configured || current.running; $("start").disabled = blocked;
  $("stop").hidden = !current.running; $("stop").disabled = blocked;
  const badges = {idle: "待设置", preparing: "准备模型", prepared: "模型已准备", configuring: "保存配置", starting: "正在启动", stopping: "正在停止", updating: "正在更新", ready: "已就绪", error: "需要处理"};
  $("status-badge").textContent = badges[current.job.state] || "待设置"; $("status-badge").dataset.state = current.job.state;
  $("status-message").textContent = current.job.message;
  if (current.statusLost && current.job.state !== 'updating') showDisconnectedStatus();
  const update = current.update;
  $("update-message").textContent = current.job.state === 'updating' ? current.job.message :
    update ? update.message + (!update.supported ? ' 源码仓库请使用 Git 更新。' : '') : '重启此启动器后可检查版本更新。';
  $("update-check").disabled = blocked || update?.state === 'checking' || !update;
  $("update-start").disabled = blocked || !update?.supported || update.state !== 'ready' || !update.available;
  if ($('backup-list')) $('backup-list').disabled = blocked;
  for (const button of $('backup-versions')?.querySelectorAll('.backup-restore') || []) button.disabled = blocked || button.dataset.restoreAvailable !== 'true';
  if (current.job.state === 'updating') { redirect = false; if (!updateStartedAt) updateStartedAt = Date.now(); }
  else updateStartedAt = 0;
  $("current-model").textContent = current.model ? current.model.label + " · " + current.model.path : "尚未连接模型";
  const chat = current.running && current.job.state === "ready" ? localChatURL(current.chat_url) : null;
  renderApiConnection(current, chat);
  renderModelIds();
  renderChatLinks(blocked || updatePosting ? null : chat, current.model?.label);
  if (current.job.error && !choosing && !networkPosting) {
    redirect = false;
    fail(current.job.error, 'current-model');
  }
  $("log-box").hidden = !current.log_tail; $("log-detail").textContent = current.log_tail || "";
  if (current.job.state !== 'prepared') preparedPath = null;
  else if (current.prepared_model && !current.running && current.prepared_model.path !== preparedPath) {
    resetModelCheck();
    preparedPath = current.prepared_model.path; $("model-path").value = preparedPath; $("check-result").hidden = false;
    applyModelCapabilities(current.prepared_model); markSelectedModel();
    $("check-result").textContent = "模型已准备好，可保存设置并进入。";
  }
  if (first) previewContext(current);
  if (first && redirect && current.configured && !current.running && current.job.state === "idle") {
    $("start").onclick();
  }
  if (chat && redirect && !choosing && !current.job.error) { redirect = false; window.location.assign(chat); }
}
// Quick context changes are preview-only until confirmed in this origin.
// Opening a link cannot reconfigure the service by itself.
function previewContext(current) {
  const request = /^#context=(2048|4096|8192|16384|32768|65536|131072)$/.exec(location.hash || '');
  if (!request || !current.running || current.job.state !== 'ready' || !current.model) return;
  const ds = current.model.family === 'deepseek41';
  const limit = ds ? current.model.context_limit || 131072 : 131072;
  const n = Number(request[1]);
  const prompt = $('context-preview');
  if (!prompt || (n === 2048 && !ds)) return;
  if (n > limit) {
    $('runtime-settings').open = true;
    fail('当前模型包的上下文上限为 ' + limit + ' tokens，请选择较小的值。', 'context');
    return;
  }
  const original = current.model.path;
  const old = current.defaults.context;
  $('runtime-settings').open = true;
  $('context-preview-text').textContent = current.model.label + ' · 上下文：' + old + ' → ' + n +
    ' tokens。保存后服务将重启，正在生成的回答会中断。更长的上下文需要更多内存。';
  prompt.hidden = false;
  $('context-cancel').onclick = () => {
    prompt.hidden = true;
    history.replaceState(null, '', location.pathname);
  };
  $('context-apply').onclick = async () => {
    if (choosing || networkPosting || updatePosting || state?.statusLost || !state?.running ||
        state.job.state !== 'ready' || state.model?.path !== original || $('model-path').value !== original ||
        Number($('context').value) !== old || state.defaults?.context !== old) {
      fail('模型或设置已改变，请刷新后重新选择。', 'context-preview'); return;
    }
    $('context').value = String(n);
    editedContext = $('context').value;
    editedContextPath = original;
    prompt.hidden = true;
    history.replaceState(null, '', location.pathname);
    await importSelectedModel();
  };
  requestAnimationFrame(() => prompt.scrollIntoView({block:'center'}));
}
function showDisconnectedStatus() {
  $('status-badge').textContent = '连接中断';
  $('status-badge').dataset.state = 'error';
  $('status-message').textContent = '无法确认服务状态，正在重试连接。';
}
function invalidateStatus() {
  // Only a fresh status can confirm that the service still owns its port.
  if (!state) return;
  state = {...state, statusLost:true, chat_url:null, api_connection:null};
  renderChatLinks(null);
  renderApiConnection(state, null);
  renderModelIds();
  if (state.job.state !== 'updating') showDisconnectedStatus();
}
async function poll() {
  if (polling) return;
  polling = true;
  // A status response that predates a write must not unlock controls or redirect into the old service.
  const serial = statusRevision;
  const pending = () => updatePosting || networkPosting || choosing;
  const duringPost = pending();
  const fresh = () => !duringPost && !pending() && serial === statusRevision;
  try {
    const current = await api("/api/status");
    if (fresh()) {
      if ($('error-box').dataset.pollError) clearError();
      render(current);
    }
  }
  catch (e) {
    if (fresh()) {
      invalidateStatus();
      if (state?.job.state === 'updating') await reconnectAfterUpdate();
      else {
        fail(e);
        $('error-box').dataset.pollError = 'true';
      }
    }
  }
  finally { polling = false; }
  setTimeout(poll, state && ["preparing", "configuring", "starting", "stopping"].includes(state.job.state) ? 600 : 2500);
}
async function reconnectAfterUpdate() {
  $('update-message').textContent = '更新时启动器会暂时断开。请查看更新窗口或 logs/update-helper.log；服务恢复后本页会自动刷新。';
  try {
    const identity = await api('/api/identity');
    const sameApp = identity.service === 'strata-portable-ui' && state.app_root && identity.app_root === state.app_root;
    const restarted = identity.instance_id && identity.instance_id !== state.instance_id;
    if (sameApp && (restarted || identity.version !== state.version)) { window.location.replace('/'); return; }
  } catch (_) { /* The helper is still working, or it failed before a restart. */ }
  if (updateStartedAt && Date.now() - updateStartedAt > 120000) {
    $('update-message').textContent = `仍在等待更新后的启动器（${Math.floor((Date.now()-updateStartedAt)/1000)} 秒）。下载与校验可能持续几分钟，请查看更新窗口的进度或 logs/update-helper.log；窗口报错时可运行 UPDATE-PORTABLE.bat 重试。`;
  }
}
async function requestUpdate(path, body, message) {
  if (updatePosting) return;
  updatePosting = true;
  statusRevision++;
  const previous = state;
  if (state) render({...state,job:{state:'updating',message}});
  try { await api(path,body); }
  catch(error) {
    updatePosting = false;
    if (error.responseReceived) { if(previous)render(previous); fail(error); return; }
    // The launcher can exit after accepting the request but before its reply arrives.
    // Keep reconnecting in that case; a lost reply is not proof of a failed update.
    try { const current=await api('/api/status');render(current);if(!['updating','error'].includes(current.job?.state))fail(error); }
    catch(_) { await reconnectAfterUpdate(); }
  } finally { updatePosting = false; }
}
async function scan() {
  const serial = ++scanSerial;
  clearError();
  try {
    const result = await api("/api/models");
    if (serial !== scanSerial) return;
    const container = $("candidates"); container.replaceChildren(); container.hidden = false;
    container.dataset.empty = String(!result.models.length && !result.pending?.length);
    if (container.dataset.empty === 'true') {
      container.hidden = !!checkedModelPath;
      container.textContent = '未在程序附近发现完整模型，请选择模型所在文件夹。';
      return;
    }
    let index = 0;
    for (const model of result.models) {
      const card = document.createElement('div'); card.className = 'candidate'; card.dataset.path = model.path;
      const button = document.createElement("button"); button.type = "button"; button.className = "candidate-select";
      const title = document.createElement("strong"), path = document.createElement("span");
      title.textContent = model.label + (model.bytes ? " · " + (model.bytes / 1e9).toFixed(1) + " GB" : ""); path.textContent = model.path;
      if (model.qwen4_temporal) title.textContent += ' · 支持图片和视频';
      else if (model.text_only) title.textContent += ' · 仅文本';
      button.append(title, path); card.append(button);
      if (model.api_model_id) {
        card.dataset.apiModelId = model.api_model_id;
        const label = document.createElement('label'), row = document.createElement('div'), field = document.createElement('input');
        const copy = document.createElement('button'), status = document.createElement('span');
        field.id = 'candidate-api-'+index++; field.type = 'text'; field.readOnly = true; field.spellcheck = false;
        field.className = 'candidate-api-id'; field.onfocus = field.onclick = () => field.select();
        label.className = 'candidate-api-label'; label.htmlFor = field.id;
        row.className = 'candidate-id-row'; copy.type = 'button'; copy.className = 'button secondary candidate-copy'; copy.textContent = '复制 ID';
        copy.setAttribute('aria-label', '复制 '+model.label+' 的 API 模型 ID');
        status.className = 'candidate-copy-status'; status.setAttribute('role', 'status');
        copy.onclick = () => copyModelField(field, status);
        row.append(field, copy); card.append(label, row, status);
      }
      button.disabled = choosing || networkPosting || setupJobBusy(state);
      button.onclick = async () => {
        if (choosing || networkPosting || setupJobBusy(state)) return;
        resetModelCheck();
        $("model-path").value = model.path; applyModelCapabilities(model); markSelectedModel();
        if (state?.running && state.model?.path?.toLowerCase() === model.path.toLowerCase()) return;
        await importSelectedModel();
      };
      if (model.family === 'deepseek41' && model.turbo_available && model.dspark_available) {
        // One recommended entry point; faster lossy modes remain in the selector.
        const mode = model.smart_available ? 'smart' : model.quality_available ? 'quality' : 'dspark';
        const quick = document.createElement('button');
        quick.type = 'button'; quick.className = 'button secondary candidate-turbo';
        quick.textContent = mode === 'smart' ? '设置智能加速（6 专家）'
          : mode === 'quality' ? '设置质量优先（6 专家）' : '设置 DSpark（6 专家）';
        quick.disabled = button.disabled;
        quick.onclick = () => {
          if (choosing || networkPosting || setupJobBusy(state)) return;
          resetModelCheck();
          $('model-path').value = model.path;
          applyModelCapabilities(model);
          markSelectedModel();
          $('deepseek-speed').value = mode;
          $('deepseek-speed').onchange();
          $('deepseek-speed').focus();
        };
        card.append(quick);
      }
      container.append(card);
    }
    // Raw checkpoints are informative only. Never offer a switch or API ID.
    for (const item of result.pending || []) {
      const notice = document.createElement("div");
      notice.className = "running-notice";
      const text = document.createElement("div"), folder = document.createElement("small");
      text.textContent = item.message;
      folder.textContent = item.path;
      folder.style.overflowWrap = "anywhere";
      notice.append(text, folder);
      if (!item.sizes_complete) {
        const progress = document.createElement("progress");
        progress.max = item.total; progress.value = item.received;
        progress.setAttribute("aria-label", "DeepSeek 1214 已接收字节");
        progress.style.width = "100%";
        notice.append(progress);
        const hint = document.createElement("small");
        hint.textContent = "点击「发现本机模型」刷新进度，不会打断当前服务。";
        notice.append(hint);
      }
      container.append(notice);
    }
    markSelectedModel();
    renderModelIds();
  } catch (e) { if (serial === scanSerial) fail(e, 'candidates'); }
}
async function check() {
  clearError();
  const requested = $("model-path").value.trim(), serial = ++modelCheckSerial;
  const fresh = () => serial === modelCheckSerial && $("model-path").value.trim() === requested;
  renderCheckedModelId();
  try {
    const {model} = await api("/api/check", {path: requested});
    if (!fresh()) return false;
    $("model-path").value = model.path;
    if ($('candidates').dataset.empty === 'true') $('candidates').hidden = true;
    applyModelCapabilities(model); markSelectedModel(); renderCheckedModelId(model);
    $("check-result").textContent = model.local_weights
      ? "已定位模型包 · " + model.path + "。选好推理速度和图片与视频模式后，点击下方保存。"
      : "检查通过 · " + model.label + (model.text_only ? " · 当前目录仅支持文本；使用视觉需添加与此模型匹配的投影器" : " · 模型与辅助文件完整") + (model.vision_issue ? " · " + model.vision_issue : "");
    $("check-result").hidden = false;
    return true;
  } catch (e) {
    if (fresh()) { $("check-result").hidden = true; renderCheckedModelId(); fail(e, 'candidates'); }
    return false;
  }
}
// Keep one source of truth for both the quick choices and the import payload.
function selectMediaMode(mode) {
  $('vision').value = mode === 'text' ? 'no' : selectedFamily === 'deepseek41' ? 'gpu' : 'cpu';
  $('native-video').checked = mode === 'native';
}
for (const mode of ['text', 'frames', 'native']) {
  const button = $('mode-' + mode);
  if (button) button.onclick = () => {
    if (button.disabled || (!q4Temporal && (selectedFamily !== 'deepseek41' || mode === 'native'))) return;
    selectMediaMode(mode);
    syncVisionControls();
  };
}
function renderMediaOptions(available, canUseNative) {
  const note = $('media-note');
  if (!note) return;
  const text = !available || $('vision').value === 'no';
  const mode = text ? 'text' : $('native-video').checked ? 'native' : 'frames';
  const locked = choosing || networkPosting || setupJobBusy(state);
  const deepseek = selectedFamily === 'deepseek41';
  $('q4-modes').hidden = !q4Temporal && !deepseek;
  $('mode-native').hidden = deepseek;
  $('vision-manual').hidden = deepseek || q4Temporal || (shapeSelected && !available);
  for (const id of ['text', 'frames', 'native']) {
    const button = $('mode-' + id);
    button.setAttribute('aria-pressed', String(mode === id));
    button.disabled = locked || (!q4Temporal && !deepseek) ||
      (id === 'frames' && !available) || (id === 'native' && !canUseNative);
  }
  note.dataset.warning = String(text);
  if (!selectedFamily) note.textContent = '请先选择模型，或点击「检查目录」查看它支持的模式。';
  else if (deepseek) note.textContent = !available
    ? '当前为仅文本。使用配套视觉塔或还原包内 vision/vision.bin 后点「检查目录」。'
    : text ? '当前仅文本。点击「图片和视频」启用 NVIDIA GPU 视觉，再保存。'
      : '已选择 GPU 视觉：支持图片与带时间戳的视频抽帧，不是 Qwen 原生时序编码。保存后生效。';
  else if (selectedFamily === 'qwen4-35b-a3b' && !q4Temporal) {
    note.textContent = (available ? '此版本可用图片和抽帧视频。' : '此目录目前只能进行文字对话。') +
      '原生视频需要 OpenUncensored Q4_K_M 或 AtomicChat AD Q4_K_M 和同版 mmproj，放在同一目录后点「检查目录」。VisionReady 附带的 Qwen3.8 投影器不能用于 Qwen4。';
  } else if (!available) note.textContent = shapeSelected
    ? '此目录目前只能进行文字对话。请使用支持视觉的模型，并把匹配的 mmproj 视觉文件放在模型目录后重新检查。'
    : '当前模型或显卡配置未启用视觉，不能分析图片或视频。';
  else if (q4Temporal) {
    const hint = text ? '仅文本不能识别图片或视频。请选择「图片和视频」或「原生视频」。'
      : mode === 'native' ? 'Qwen4 原生模式用 CPU 联合编码相邻两帧，需要 RTX 30 / 40 / 50 系列、支持 CUDA 13 的驱动及配套 mmproj。'
      : '支持图片和抽帧视频，使用 CPU 视觉。需要分析连续动作时可选「原生视频」（RTX 30 / 40 / 50 系列，CUDA 13）。';
    note.textContent = hint + (canUseNative ? '' : '原生视频需选择 NVIDIA 显卡。') + ' 修改后点击下方「' +
      (state?.running ? '保存并切换模型' : '保存并进入') + '」生效。';
  } else note.textContent = text ? '仅文本不能分析图片或视频。请选择可用的视觉模式，保存后生效。'
    : '选择视觉模式后请保存。是否支持视频取决于当前模型和引擎。';
}
function syncVisionControls() {
  const ds = selectedFamily === 'deepseek41';
  // Explicitly enabling pictures must never leave an incompatible speed selected.
  if (ds && $('vision').value === 'gpu' && ['quality', 'smart', 'balance4'].includes($('deepseek-speed').value)) {
    $('deepseek-speed').value = 'full';
  }
  const hip = $('backend').value === 'hip';
  const regular = !shapeSelected && (!selectedFamily || selectedFamily === 'qwen');
  const standard = regular && $('runtime-lane')?.value === 'standard';
  const available = ds || shapeSelected ? modelHasVision : regular && !hip && !!state?.vision_available;
  for (const option of $('vision').options) {
    if (option.value === 'gpu') option.disabled = !available || shapeSelected;
    if (option.value === 'cpu') option.disabled = !available || ds;
  }
  for (const option of $('backend').options) if (option.value === 'hip') option.disabled = ds;
  if (!available && ['gpu','cpu'].includes($('vision').value)) $('vision').value = 'no';
  const canUseNative = !hip && !standard && available && (regular || q4Temporal);
  if (!canUseNative) $('native-video').checked = false;
  $('native-video').disabled = !canUseNative || choosing || networkPosting || setupJobBusy(state);
  renderMediaOptions(available, canUseNative);
  if (ds) updateDeepSeekHint();
}
function updateDeepSeekHint() {
  const mode = $('deepseek-speed').value;
  const hint = $('deepseek-hint');
  if (!hint) return;
  hint.textContent = ({
    full: '保留全部 6 个专家，适合复杂推理。速度优先可切换其他档位。',
    faster: '每个 token 使用 5 个专家，速度与回答质量可能改变。',
    dspark: '由草稿模型预测后再用 6 个专家验证。实际加速取决于命中率。',
    smart: '仅文本 · 0.1.91 引擎，保留 6 个专家。适合同一份资料连续追问，普通短问不一定更快。草稿命中率低时会暂时直出。切换图片和视频将恢复完整质量，保存后生效。',
    quality: '仅文本 · 支持 sm_89 / sm_120（含 RTX 5090）。保留全部 6 个专家，由主模型严格验证草稿。计算和代码建议把聊天设置中的思考调为高。启用 GPU 视觉时切回完整质量。保存后生效。',
    balance4: '仅文本 · 4 个专家验证 DSpark 草稿，适合日常对话和写作初稿。仍有精度损失，重要推理请选完整质量。启用图片与视频时切回完整质量。保存后生效。',
    light3: ($('vision').value === 'gpu' ? '图片与视频' : '仅文本') +
      ' · 3 个专家验证 DSpark 草稿。精度有损，可能遗漏条件，重要任务请选 6 专家。保存后生效。'
  })[mode] || '';
  hint.dataset.warning = String(['balance4', 'light3'].includes(mode));
}
$('deepseek-speed').onchange = () => {
  if (['quality', 'smart', 'balance4'].includes($('deepseek-speed').value)) {
    $('vision').value = 'no';
    syncVisionControls();
  }
  updateDeepSeekHint();
};
function applyModelCapabilities(model) {
  // The API ID alone is shared by copies in different folders. Paths come
  // from the launcher's resolved model summary, not from the editable field.
  const modelId = JSON.stringify([model.api_model_id || model.model_name || '', model.path || '']);
  const changed = previousModelId && previousModelId !== modelId;
  const firstPick = !previousModelId && !state?.model;
  const ds = model.family === 'deepseek41';
  const comfy = model.glimmer === 'comfy';
  const limit = ds ? model.context_limit || 131072 : (comfy ? 32768 : 131072);
  $('context').max = String(limit);
  const help = $('context-help');
  if (help) help.textContent = (ds
    ? 'DeepSeek 默认 ' + Math.min(8192, limit) + '，当前上限 ' + limit + '。'
    : 'Qwen 默认 32768，当前上限 131072。') + '上下文包含输入和输出；越长越占显存和内存。';
  modelHasVision = !!model.vision_available;
  $('deepseek-options').hidden = model.family !== 'deepseek41';
  const parts = $('ds-components');
  if (parts) {
    parts.hidden = !model.local_weights;
    parts.textContent = model.local_weights ? '当前目录 · 主模型与 Engram 已就绪 ｜ 视觉：' +
      (model.vision_available ? '可用' : '未安装（可选）') + ' ｜ DSpark：' +
      (model.dspark_available ? '可用' : '未安装（可选，放入 draft/dspark.bin 后重新检查）') : '';
  }
  if (model.family === 'deepseek41') {
    const saved = (firstPick || (changed && initialized)) && model.deepseek_saved;
    if (saved) {
      const cli = firstPick ? state?.defaults : null;
      $('deepseek-speed').value = cli?.speed || saved.speed || 'full';
    }
    if ($('dspark-mode')) $('dspark-mode').disabled = !model.dspark_available;
    const turbo = !!(model.dspark_available && model.turbo_available);
    for (const mode of ['balance4', 'light3']) {
      const option = $(mode + '-mode');
      option.disabled = option.hidden = !turbo;
      if (!turbo && $('deepseek-speed').value === mode) $('deepseek-speed').value = 'full';
    }
    const smart = turbo && !!model.smart_available;
    if ($('smart-mode')) $('smart-mode').disabled = $('smart-mode').hidden = !smart;
    if ((!smart || (changed && !saved)) && $('deepseek-speed').value === 'smart') $('deepseek-speed').value = 'full';
    const quality = turbo && !!model.quality_available;
    $('quality-mode').disabled = $('quality-mode').hidden = !quality;
    if (!quality && $('deepseek-speed').value === 'quality') $('deepseek-speed').value = 'full';
    if (!model.dspark_available && $('deepseek-speed').value === 'dspark') $('deepseek-speed').value = 'full';
    if (selectedFamily && selectedFamily !== 'deepseek41') {
      qwenSettings = {modelId:previousModelId, context:$('context').value, vision:$('vision').value, native:$('native-video').checked, backend:$('backend').value};
    }
    // Start a newly selected pack at its own saved value or 8K. Rechecking
    // the same pack on submit must never rewrite the user's input.
    const editedHere = editedContext !== null && (firstPick || editedContextPath === model.path);
    if ((firstPick || (changed && initialized)) && !state?.context_explicit && !editedHere) {
      $('context').value = String(saved?.context || Math.min(8192, limit));
    }
    // Never carry a different pack's GPU opt-in or speed mode into this one.
    if (saved) $('vision').value = modelHasVision && saved.vision === 'gpu' ? 'gpu' : 'no';
    else if (!modelHasVision || (initialized && selectedFamily !== 'deepseek41') || $('vision').value !== 'gpu') $('vision').value = 'no';
    $('native-video').checked = false; $('backend').value = 'cuda';
  } else if (selectedFamily === 'deepseek41') {
    // Older launchers can omit identity; otherwise only restore the same pack.
    const samePack = qwenSettings && (qwenSettings.modelId === modelId ||
      (!model.path && !model.api_model_id && !model.model_name));
    const saved = samePack ? qwenSettings : {context:'32768', vision:state?.vision_available ? 'auto' : 'no', native:false, backend:'auto'};
    // Restore Qwen's previous value rather than inheriting a DeepSeek default.
    $('context').value = editedContext ?? (state?.context_explicit ? String(state.defaults.context) : saved.context);
    $('vision').value = saved.vision;
    $('native-video').checked = saved.native; $('backend').value = saved.backend;
  }
  if ($('glimmer-options')) {
    $('glimmer-options').hidden = !model.glimmer;
    $('glimmer-comfy').hidden = !comfy;
    $('comfy-port').disabled = !comfy;
    if (model.glimmer) {
      if (help) help.textContent = comfy ? '本地桥接默认预算 4096，按 UTF-8 字节保守估算输入，不是模型最大长度。' : '默认 4096，长上下文需要更多内存。';
      $('glimmer-note').textContent = comfy
        ? '单文件 · 仅文本。先在本机 ComfyUI 的 text_encoders 注册所选文件。勾选 DFlash 仅表示请求内置草稿，外部队列无法确认是否执行，也不保证更快。结果生成完一次返回。停止等待不会中断共享队列中已执行的任务。'
        : '独立 GGUF · 使用专用引擎。图片需同源 mmproj-Q8_0，视频仅抽帧；' + (model.draft_available ? '已检测到草稿。' : '可选草稿 dflash Q4_K_M 未安装。');
      $('glimmer-draft').dataset.missing = model.draft_available ? '0' : '1';
      $('glimmer-draft').disabled = !model.draft_available;
      if (!previousModelId || changed) {
        const saved = state?.model?.path === model.path ? state.defaults : null;
        $('glimmer-draft').checked = !!model.draft_available && saved?.glimmer_draft === 'on';
        $('comfy-port').value = String(saved?.comfy_port || 8188);
        if (editedContextPath !== model.path) $('context').value = String(saved?.context || 4096);
        $('vision').value = model.vision_available && saved?.vision === 'cpu' ? 'cpu' : 'no';
        $('backend').value = comfy ? 'auto' : saved?.backend || 'auto';
      }
    }
  }
  if ($('q4-sidecars')) $('q4-sidecars').hidden = model.family !== 'qwen4-35b-a3b' || model.qwen4_sidecars === false;
  shapeSelected = !!model.shape_engine;
  const wasQ4Temporal = q4Temporal;
  q4Temporal = model.qwen4_temporal === true;
  // The previously selected model's video checkbox must not follow a model switch.
  const newQ4 = model.family === 'qwen4-35b-a3b' && (changed || firstPick);
  if (newQ4) {
    // On an empty first launch only explicit CLI choices appear in defaults.
    const initial = firstPick ? state?.defaults : null;
    for (const key of ['mtp', 'loop']) {
      const box = $('q4-' + key);
      const explicit = initial?.['qwen4_' + key];
      const other = key === 'mtp' ? 'loop' : 'mtp';
      if (box) box.checked = model.qwen4_sidecars !== false && (explicit !== undefined
        ? explicit === 'on' : initial?.['qwen4_' + other] !== 'on' && model['qwen4_saved_' + key] === true);
    }
  }
  if (newQ4 && !q4Temporal && ['text','frames'].includes(model.qwen4_saved_mode)) {
    $('vision').value = model.qwen4_saved_mode === 'frames' && modelHasVision ? 'cpu' : 'no';
  }
  if (q4Temporal && firstPick) selectMediaMode(model.qwen4_saved_mode || 'frames');
  // A different pack may have its own context, even if the current one is
  // already at 32K or above. Never reset a manual edit or a CLI override.
  if (newQ4 && editedContext === null && !state?.context_explicit) {
    $('context').value = String(model.qwen4_saved_context || 32768);
  }
  if (changed && (q4Temporal || wasQ4Temporal)) $('native-video').checked = false;
  if (q4Temporal && changed) {
    // Fresh visual models start with frames; native encoding always needs an
    // explicit choice for this model. Never copy a text-only model's 'no'.
    const saved = model.qwen4_saved_mode;
    selectMediaMode(saved === 'native' || saved === 'text' ? saved : 'frames');
  }
  previousModelId = modelId;
  const hint = $('native-video-hint');
  if (hint) hint.textContent = q4Temporal
    ? 'Qwen4 专用时序编码。支持 CUDA 13 的 sm_86（RTX 30）、sm_89（RTX 40）和 sm_120（RTX 50，含 5090），视觉编码使用 CPU；默认关闭，启动后检查握手。'
    : '需要兼容的 Qwen 模型和视觉权重；默认关闭。';
  const regular = ['qwen','qwen36'].includes(model.family) && !shapeSelected;
  const standard = regular && $('runtime-lane')?.value === 'standard';
  if (standard) $('native-video').checked = false;
  if ($('runtime-lane-field')) $('runtime-lane-field').hidden = !regular;
  if ($('shape-install')) $('shape-install').hidden = comfy || !shapeSelected && !(regular && $('runtime-lane')?.value === 'standard');
  if (shapeSelected) {
    if (!q4Temporal) $('native-video').checked = false;
    if ($('vision').value === 'gpu') $('vision').value = model.vision_available ? 'cpu' : 'no';
    if (!model.vision_available) $('vision').value = 'no';
  }
  selectedFamily = model.family || 'qwen'; // Older launchers omit the family for Qwen cards.
  syncVisionControls();
  refreshEngineControls();
}
$("context").oninput = () => {
  editedContext = $("context").value;
  editedContextPath = $("model-path").value.trim();
};
$("model-path").oninput = () => { resetModelCheck(); markSelectedModel(); };
$("scan").onclick = scan; $("check").onclick = check;
async function browseModel(gguf) {
  if (choosing || networkPosting || setupJobBusy(state)) return;
  clearError(); choosing = true; if (state) render(state); let selected = false;
  try { const result = await api(gguf ? '/api/browse-deepseek' : '/api/browse', {}); if (result.path) { resetModelCheck(); $("model-path").value = result.path; markSelectedModel(); selected = await check(); } }
  catch (e) { fail(e); }
  finally { choosing = false; if (state) render(state); }
  // Do not stop a running model until users have chosen the 1214 components and saved.
  if (selected && selectedFamily !== 'deepseek41') await importSelectedModel();
  else if (selected) $('deepseek-speed').focus();
}
$('browse').onclick = () => browseModel(false);
if ($('browse-deepseek')) $('browse-deepseek').onclick = () => browseModel(true);
$("backend").onchange = () => {
  if ($("backend").value === "hip") { $("vision").value = "no"; $("native-video").checked = false; }
  syncVisionControls();
  refreshEngineControls();
};
$("vision").onchange = () => {
  if ($("vision").value === "no") $("native-video").checked = false;
  syncVisionControls();
};
$("native-video").onchange = () => {
  if ($("native-video").checked && $("vision").value === "no") $("vision").value = q4Temporal ? "cpu" : "auto";
  syncVisionControls();
};
async function importSelectedModel() {
  if (choosing || networkPosting || setupJobBusy(state) || !$("model-form").reportValidity()) return;
  modelCheckSerial++; statusRevision++;
  clearError(); redirect = false; choosing = true; if (state) render(state);
  let awaitingStatus = false;
  // A lost POST response can mean the switch is already running. A rejection is different.
  async function change(path, body) {
    try { await api(path, body); awaitingStatus = true; }
    catch (error) { awaitingStatus = !error.responseReceived; throw error; }
  }
  try {
    const checked = await api('/api/check', {path:$('model-path').value.trim()});
    applyModelCapabilities(checked.model);
    const payload = {path: checked.model.path, port: Number($("port").value), context: Number($("context").value), vision: $("vision").value, backend: $("backend").value, native_video: $("native-video").checked};
    if (checked.model.glimmer) {
      payload.glimmer_draft = $('glimmer-draft').checked ? 'on' : 'off';
      if (checked.model.glimmer === 'comfy') payload.comfy_port = Number($('comfy-port').value);
    }
    if (checked.model.family === 'qwen4-35b-a3b' && checked.model.qwen4_sidecars !== false) {
      payload.qwen4_mtp = $('q4-mtp').checked ? 'on' : 'off';
      payload.qwen4_loop = $('q4-loop').checked ? 'on' : 'off';
    }
    if (['qwen','qwen36'].includes(checked.model.family) && !checked.model.shape_engine && $('runtime-lane'))
      payload.runtime_lane = $('runtime-lane').value;
    if (checked.model.family === 'deepseek41') payload.speed = $('deepseek-speed').value;
    try { await change("/api/import", payload); }
    catch (error) {
      // Older local launchers validate the model, then require a separate stop.
      // Keep this transition automatic until that launcher is restarted.
      if (!String(error.message).includes('请先停止当前服务，再更换模型')) throw error;
      await change('/api/stop', {});
      const deadline = Date.now() + 35000;
      let stopped = false;
      while (Date.now() < deadline) {
        const current = await api('/api/status'); render(current);
        if (current.job.state === 'error') throw new Error(current.job.error || current.job.message);
        if (!current.running && current.job.state === 'idle') { stopped = true; break; }
        await new Promise(resolve => setTimeout(resolve, 500));
      }
      if (!stopped) throw new Error('停止当前模型超时，请查看服务状态后重试。');
      await change('/api/import', payload);
    }
    confirmedPort = payload.port;
    render(await api('/api/status'));
    redirect = !state.job.error;
  } catch (error) {
    redirect = false;
    if (awaitingStatus) invalidateStatus();
    fail(error, 'candidates');
    if (awaitingStatus) $('error-box').dataset.pollError = 'true';
  } finally { choosing = false; if (state) render(state); }
}
$("model-form").onsubmit = async e => { e.preventDefault(); await importSelectedModel(); };
// A 202 acknowledges a job, not its completion. Keep the controls locked
// until a poll issued after the write confirms the resulting service state.
async function serviceAction(path, body, phase, message) {
  if (!state || choosing || networkPosting || updatePosting || setupJobBusy(state)) return;
  choosing = true;
  statusRevision++;
  redirect = false;
  clearError();
  render(state);
  try {
    await api(path, body);
    redirect = phase === 'starting';
    render({...state, job:{state:phase, message}});
    return true;
  } catch (error) {
    redirect = false;
    if (!error.responseReceived) invalidateStatus();
    fail(error);
    if (!error.responseReceived) $('error-box').dataset.pollError = 'true';
  } finally {
    choosing = false;
    render(state);
  }
}
$("start").onclick = () => serviceAction("/api/start", {}, "starting", "正在启动模型服务…");
$("stop").onclick = () => serviceAction("/api/stop", {}, "stopping", "正在停止模型服务…");
$("prepare").onclick = () => serviceAction("/api/prepare", {
  path: $("download-path").value.trim(), accept_download: $("download-consent").checked
}, "preparing", "正在准备模型…");
$("update-check").onclick = async () => {
  if (choosing || networkPosting || updatePosting || setupJobBusy(state)) return;
  const serial = ++statusRevision;
  const fresh = () => serial === statusRevision && !choosing && !networkPosting && !updatePosting && !setupJobBusy(state);
  clearError();
  try {
    await api('/api/update/check', {});
    if (!fresh()) return;
    const current = await api('/api/status');
    if (fresh()) render(current);
  } catch (error) { if (fresh()) fail(error); }
};
$("update-start").onclick = async () => {
  clearError(); redirect = false; $("update-start").disabled = true;
  await requestUpdate('/api/update/start', {}, '正在确认更新程序是否就绪，随后会自动停止服务。进度见更新窗口和 logs/update-helper.log。');
};
if ($('backup-list')) $('backup-list').onclick=async()=>{
  if (setupJobBusy(state)) return;
  const list=$('backup-versions'), serial=++backupListSerial;
  const fresh=()=>serial===backupListSerial && !choosing && !networkPosting && !setupJobBusy(state);
  clearError();
  try {
    const result=await api('/api/update/backups',{});
    if (!fresh()) return;
    list.replaceChildren();
    if(!result.backups.length){list.textContent='尚无成功升级后的备份。';return;}
    for(const backup of result.backups) {
      const row=document.createElement('p'),text=document.createElement('span'),button=document.createElement('button');
      text.textContent=`${backup.to_version} → ${backup.from_version} `;button.type='button';button.className='text-button backup-restore';button.dataset.restoreAvailable=String(backup.available);
      button.textContent=backup.available?'回退到此版本':'当前不可回退';button.disabled=!backup.available;
      button.onclick=async()=>{
        if (!backup.available || setupJobBusy(state)) return;
        clearError();button.disabled=true;redirect=false;
        await requestUpdate('/api/update/restore',{id:backup.id},'正在确认回退程序就绪，进度见更新窗口和 logs/update-helper.log。');};
      row.append(text,button);list.append(row);
    }
  }catch(error){if(fresh())fail(error);}
};
$('copy-api-model').onclick = () => copyApiValue('api-model-id');
$('copy-api-base').onclick = () => copyApiValue('api-base-url');
$('copy-lan-base').onclick = () => copyModelField($('lan-base-url'),$('api-copy-status'),()=>!$('lan-connection').hidden);
for (const id of ['api-model-id', 'api-base-url','lan-base-url']) $(id).onclick = () => $(id).select();
$('api-scope').onchange = () => {
  $('clear-network-key').disabled = $('api-scope').value === 'lan';
  if ($('api-scope').value === 'lan') $('clear-network-key').checked = false;
};
$('network-key').oninput = () => {
  if ($('network-key').value) $('clear-network-key').checked = false;
};
$('clear-network-key').onchange = () => {
  if ($('clear-network-key').checked) $('network-key').value = '';
};
$('generate-network-key').onclick = () => {
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  $('network-key').value = 'strata_' + Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
  $('clear-network-key').checked = false;
  $('network-save-status').textContent = '已生成新密钥；请先复制给客户端，再保存设置。';
};
$('copy-network-key').onclick = () => copyModelField($('network-key'),$('network-save-status'));
$('network-form').onsubmit = async e => {
  e.preventDefault();
  if (!state || networkPosting || choosing || setupJobBusy(state)) return;
  networkPosting = true; statusRevision++;
  render(state); clearError();
  $('network-save-status').textContent = '正在保存 API 访问设置…';
  try {
    const scope = $('api-scope').value, key = $('network-key').value;
    const clear = scope === 'local' && !key && $('clear-network-key').checked;
    await api('/api/network',{scope,api_key:key,clear_api_key:clear});
    $('network-key').value='';$('clear-network-key').checked=false;
    networkApplying = true;
    $('network-save-status').textContent='正在应用访问设置；已运行的模型服务会自动重启。';
    render({...state,job:{state:'configuring',message:'正在应用 API 访问设置…'}});
  } catch(e) {
    if (!e.responseReceived) {
      redirect = false;
      invalidateStatus();
    }
    $('network-save-status').textContent = e.responseReceived ? 'API 设置未保存。' : '连接中断，无法确认是否已保存，请核对服务状态。';
    fail(e, 'network-save-status');
    if (!e.responseReceived) $('error-box').dataset.pollError = 'true';
  } finally {
    networkPosting = false; render(state);
  }
};
const asrFields = ['model_dir','vad_dir','quantization','device','language','context','audio_track','channel','offset_ms'];
const asrElement = key => $('asr-'+key.replaceAll('_','-'));
let asrRequest = 0, asrRevision = 0, asrSavedRevision = 0, asrPosting = false;
const asrEdits = new Map();
function asrEdited(key) {
  asrEdits.set(key,++asrRevision);
  $('asr-settings-status').textContent = '语音设置已修改，请保存。';
}
for (const key of asrFields) asrElement(key).oninput = () => asrEdited(key);
function showAsrSettings(result, revision) {
  for (const key of asrFields) {
    if ((asrEdits.get(key)||0) <= revision) asrElement(key).value = result.settings[key];
  }
  if (asrRevision > revision) return; // An edit has its own unsaved status.
  $('asr-settings-status').textContent = result.capabilities.supported ? '语音组件与模型路径已就绪；视频处勾选后才转录。' : '尚需准备：'+result.capabilities.missing.join('、')+'。普通视频分析仍可使用。';
}
async function loadAsrSettings() {
  if (asrPosting) return;
  const request = ++asrRequest;
  try {
    const result = await api('/api/asr/settings');
    if (request === asrRequest) showAsrSettings(result,asrSavedRevision);
  } catch(e) {
    if (request === asrRequest && asrRevision === asrSavedRevision)
      $('asr-settings-status').textContent = '语音设置尚不可用，请重启更新后的启动器。';
  }
}
$('asr-form').onsubmit = async e => {
  e.preventDefault();
  if (asrPosting) return;
  asrPosting = true; $('asr-save').disabled = true;
  const request = ++asrRequest, revision = asrRevision;
  const settings = Object.fromEntries(asrFields.map(key => [key, ['audio_track','offset_ms'].includes(key) ? Number(asrElement(key).value) : asrElement(key).value.trim()]));
  try {
    const saved = await api('/api/asr/settings',settings);
    if (request === asrRequest) {
      asrSavedRevision = revision;
      showAsrSettings(saved,revision);
    }
  } catch(e) { $('asr-settings-status').textContent = e.message; }
  finally { asrPosting = false; $('asr-save').disabled = false; }
};
$('asr-browse').onclick = async () => {
  $('asr-browse').disabled = true;
  const revision = asrEdits.get('model_dir');
  try {
    const result = await api('/api/browse',{});
    if (result.path && asrEdits.get('model_dir') === revision) {
      asrElement('model_dir').value = result.path; asrEdited('model_dir');
    }
  } catch(e) { $('asr-settings-status').textContent = e.message; }
  finally { $('asr-browse').disabled=false; }
};

let plannedEngine = null, engineSelection = '', enginePlanSerial = 0;
function engineInputs() {
  return {path:$('model-path').value.trim(),backend:$('backend').value};
}
function engineBlocked() { return choosing || networkPosting || setupJobBusy(state); }
function refreshEngineControls() {
  if (!$('shape-plan') || !$('shape-install-go')) return;
  const {path,backend} = engineInputs();
  const selection = JSON.stringify([path,backend,$('runtime-lane')?.value]);
  if (engineSelection !== selection) {
    if (plannedEngine) $('shape-info').textContent = '选择已变更，请重新检查。';
    engineSelection = selection;
    enginePlanSerial++; plannedEngine = null;
  }
  $('shape-plan').disabled = engineBlocked();
  $('shape-install-go').disabled = engineBlocked() || !plannedEngine;
}
if ($('shape-plan')) $('shape-plan').onclick = async () => {
  refreshEngineControls();
  if (engineBlocked()) return;
  const serial = ++enginePlanSerial, input = engineInputs();
  plannedEngine = null; refreshEngineControls(); clearError();
  try {
    const item = await api('/api/engine/plan',input);
    refreshEngineControls();
    if (serial !== enginePlanSerial) return;
    $('shape-info').textContent = item.name + ' · 下载 ' + (item.size/1048576).toFixed(0) +
      ' MiB · 安装 ' + (item.installed_bytes/1048576).toFixed(0) + ' MiB。填写本地包路径则不使用网络。';
    plannedEngine = {...input,sha256:item.sha256}; refreshEngineControls();
  } catch(e) {
    refreshEngineControls();
    if (serial === enginePlanSerial) fail(e);
  }
};
if ($('shape-install-go')) $('shape-install-go').onclick = async () => {
  refreshEngineControls();
  if (engineBlocked()) return;
  if (!plannedEngine) {
    $('shape-info').textContent = '选择已变更，请重新检查。'; return;
  }
  const serial = enginePlanSerial;
  const accepted = await serviceAction('/api/engine/install',
    {...plannedEngine,accept:true,archive:$('shape-archive').value.trim()}, 'preparing', '正在校验并安装引擎…');
  if (accepted && serial === enginePlanSerial) {
    plannedEngine = null;
    $('shape-info').textContent = '安装请求已接受，请查看服务状态。需要重试时请重新检查引擎。';
    refreshEngineControls();
  }
};

if ($('runtime-lane')) $('runtime-lane').onchange = () => {
  const standard = $('runtime-lane').value === 'standard';
  $('shape-install').hidden = !standard;
  if (standard) $('native-video').checked = false;
  syncVisionControls();
  refreshEngineControls();
};

if ($('q4-mtp')) $('q4-mtp').onchange = () => { if ($('q4-mtp').checked) $('q4-loop').checked = false; };
if ($('q4-loop')) $('q4-loop').onchange = () => { if ($('q4-loop').checked) $('q4-mtp').checked = false; };
loadAsrSettings();
poll();
scan();
