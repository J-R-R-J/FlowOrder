/* 应用入口：装配 Store / Canvas / Panels，绑定工具栏、快捷键与 WebSocket。 */

import { api, WSClient } from './api.js';
import { Canvas } from './canvas.js';
import { downloadJSON, normalizeTemplate, safeFileStem, validateLocal } from './model.js';
import { NodeLibraryPage, RunsPage, TemplatesPage } from './pages.js';
import { Panels } from './panels.js';
import { SettingsView } from './settings.js';
import { Store } from './store.js';

const store = new Store();
const notify = (message, type) => panels?.toast(message, type);
let canvas = null;
let panels = null;
let settingsView = null;
let templatesPage = null;
let runsPage = null;
let nodeLibrary = null;
let ws = null;
let lastRunStatus = '';
let lastConnection = '';
let currentView = 'workflow';
let securityState = null;

const wsStatus = document.getElementById('ws-status');
const wsLabel = document.getElementById('ws-label');
const templateName = document.getElementById('template-name');
const dirtyDot = document.getElementById('dirty-dot');
const btnRun = document.getElementById('btn-run');
const btnStop = document.getElementById('btn-stop');
const fileInput = document.getElementById('file-input');

// ------------------------------------------------------------------
// 启动
// ------------------------------------------------------------------
async function boot() {
  applyTheme(localStorage.getItem('floworder.theme') || 'dark');
  canvas = new Canvas(store, { notify });
  panels = new Panels(store, {
    canvas,
    onAddNode: addNodeAtCenter,
    onLoadTemplate: loadTemplateById,
    onRefreshTemplates: refreshTemplates,
    onReloadPlugins: reloadPlugins,
    onCancelRun: cancelRun,
    onActivateRun: loadRunDetail,
    onRefreshRuns: refreshRuns,
    onRerun: runCurrent,
    onRunToNode: (id) => runCurrent(id),
    onOpenSettings: openSettings,
    onPanelResize: () => canvas.fitView(),
  });
  settingsView = new SettingsView(store, {
    notify,
    confirm: (title, message) => panels.confirm(title, message),
    onImport: () => fileInput?.click(),
    onExport: exportTemplate,
  });
  templatesPage = new TemplatesPage(store, {
    notify,
    onOpen: async (id) => {
      await loadTemplateById(id);
      showView('workflow');
    },
    onDelete: deleteTemplate,
    onNew: () => {
      newTemplate();
      showView('workflow');
    },
  });
  runsPage = new RunsPage(store, {
    notify,
    onOpen: openRunFromHistory,
    onCancel: cancelRun,
    onRefresh: refreshRuns,
  });
  nodeLibrary = new NodeLibraryPage(store, {
    notify,
    onRefresh: reloadPlugins,
    onGuide: (manifest) => panels.showNodeGuide(manifest),
    onAdd: (type) => {
      showView('workflow');
      requestAnimationFrame(() => {
        addNodeAtCenter(type);
        const name = store.manifestFor(type).name || type;
        notify(`已加入画布：${name}`, 'success');
      });
    },
  });

  bindToolbar();
  bindNavigation();
  bindCanvasDrop();
  bindKeyboard();
  bindStoreEvents();
  document.getElementById('btn-exit-bypass')?.addEventListener('click', () => exitBypass());
  api.security().then(applySecurityState).catch(() => {});
  await loadBootstrap();

  ws = new WSClient({
    onMessage: handleMessage,
    onStatus: handleWsStatus,
  });
  ws.connect();

  const last = localStorage.getItem('floworder.lastTemplate');
  if (last) {
    try {
      await loadTemplateById(last, { skipConfirm: true, silent: true });
    } catch {
      await loadInitialTemplate();
    }
  } else {
    await loadInitialTemplate();
  }
  updateRunButtons();
  const initial = (location.hash || '').replace('#', '');
  if (['nodes', 'templates', 'runs', 'plugin', 'approvals', 'settings'].includes(initial)) showView(initial);
}

function bindNavigation() {
  // 只绑定顶部导航按钮。#app 自身也用 data-view 标记当前页面，
  // 若用 [data-view] 会把整个应用外壳一起绑上，页面内任意点击都会触发重渲染。
  document.querySelectorAll('.main-nav [data-view]').forEach((button) => {
    button.addEventListener('click', () => showView(button.dataset.view));
  });
  document.getElementById('btn-settings')?.addEventListener('click', () => openSettings());
  document.getElementById('btn-refresh-approvals')?.addEventListener('click', () => renderApprovals());
  document.getElementById('btn-refresh-plugin-ui')?.addEventListener('click', () => renderPluginUi());
  window.addEventListener('hashchange', () => {
    const view = (location.hash || '').replace('#', '');
    if (['workflow', 'nodes', 'templates', 'runs', 'plugin', 'approvals', 'settings'].includes(view) && view !== currentView) {
      showView(view, { updateHash: false });
    }
  });
}

function showView(name, { updateHash = true } = {}) {
  if (!['workflow', 'nodes', 'templates', 'runs', 'plugin', 'approvals', 'settings'].includes(name)) return;
  const previous = currentView;
  currentView = name;
  document.getElementById('app').dataset.view = name;
  for (const view of ['workflow', 'nodes', 'templates', 'runs', 'plugin', 'approvals', 'settings']) {
    document.getElementById(`view-${view}`)?.classList.toggle('hidden', view !== name);
  }
  for (const item of document.querySelectorAll('.main-nav [data-view]')) {
    item.classList.toggle('active', item.dataset.view === name);
  }
  if (updateHash) {
    const next = name === 'workflow' ? '' : `#${name}`;
    if ((location.hash || '') !== next) history.replaceState(null, '', next || location.pathname);
  }
  // 重复点击当前导航不应重建页面，否则设置页里已输入但未保存的内容会被清空。
  if (previous === name) return;
  if (name === 'nodes') nodeLibrary?.render();
  if (name === 'templates') templatesPage?.render();
  if (name === 'runs') runsPage?.render();
  if (name === 'plugin') renderPluginUi();
  if (name === 'approvals') renderApprovals();
  if (name === 'settings') settingsView?.show();
  if (name === 'workflow') requestAnimationFrame(() => canvas?.drawMinimap());
}

async function renderPluginUi() {
  const nav = document.getElementById('plugin-ui-nav');
  const frame = document.getElementById('plugin-ui-frame');
  const layout = document.getElementById('plugin-ui-layout');
  const empty = document.getElementById('plugin-ui-empty');
  if (!nav || !frame || !layout || !empty) return;
  const hideFrame = () => {
    frame.hidden = true;
    frame.style.display = 'none';
    frame.removeAttribute('src');
  };
  const showOnly = (message) => {
    layout.hidden = true;
    empty.hidden = false;
    empty.textContent = message;
    nav.replaceChildren();
    hideFrame();
  };
  showOnly('正在读取插件页…');
  let tabs = [];
  try {
    const data = await api.pluginTabs();
    tabs = Array.isArray(data.tabs) ? data.tabs : [];
  } catch (error) {
    showOnly(`读取插件页失败：${error.message}`);
    return;
  }
  if (!tabs.length) {
    showOnly(
      '没有插件提供标签页。插件需在 manifest 声明 permissions:["ui"] 与 ui.tab.entry；只有设置项的插件请到「设置 → 插件设置」。',
    );
    return;
  }
  empty.hidden = true;
  empty.textContent = '';
  layout.hidden = false;
  hideFrame();
  const showError = (message) => {
    frame.hidden = true;
    frame.style.display = 'none';
    nav.append(approvalElement('p', 'page-note warn', message));
  };
  const open = async (tab, button) => {
    for (const item of nav.querySelectorAll('button')) {
      item.classList.toggle('active', item === button);
    }
    try {
      const response = await fetch(tab.url, { cache: 'no-store' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      frame.hidden = false;
      frame.style.display = 'block';
      frame.src = tab.url;
    } catch (error) {
      showError(`插件页加载失败：${error.message}`);
    }
  };
  nav.replaceChildren(
    ...tabs.map((tab) => {
      const item = approvalElement('button', 'plugin-ui-tab', '');
      item.type = 'button';
      item.append(
        approvalElement('strong', '', tab.title || '插件页'),
        approvalElement('span', '', tab.name || tab.id),
      );
      item.addEventListener('click', () => open(tab, item));
      return item;
    }),
  );
  const first = nav.querySelector('button');
  if (first) void open(tabs[0], first);
}

function approvalElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

async function renderApprovals() {
  const list = document.getElementById('approval-list');
  if (!list) return;
  await renderSecurityPanel();
  list.replaceChildren(approvalElement('p', 'page-note', '正在读取审批…'));
  let pending = [];
  try {
    const data = await api.approvals();
    pending = Array.isArray(data.pending) ? data.pending : [];
  } catch (error) {
    list.replaceChildren(approvalElement('p', 'page-note', `读取失败：${error.message}`));
    return;
  }
  if (!pending.length) {
    list.replaceChildren(
      approvalElement('p', 'page-note', '当前没有待审批的 Agent 工具调用。'),
    );
    return;
  }
  list.replaceChildren(
    ...pending.map((item) => {
      const card = approvalElement('article', 'approval-card');
      const head = approvalElement('div', 'approval-head');
      head.append(
        approvalElement('strong', '', item.tool || '工具'),
        approvalElement('span', 'node-chip', item.status || 'pending'),
      );
      if (item.risk === 'high') head.append(approvalElement('span', 'node-chip danger', '高危'));
      if (item.kind === 'escalation') head.append(approvalElement('span', 'node-chip', '越权申请'));
      const summary = approvalElement('p', 'approval-summary', item.summary || '无说明');
      const args = approvalElement(
        'pre',
        'approval-args',
        JSON.stringify(item.arguments || {}, null, 2).slice(0, 1200),
      );
      const meta = approvalElement(
        'div',
        'approval-meta',
        `ID ${item.id} · 创建 ${new Date((item.created_at || 0) * 1000).toLocaleTimeString()}` +
          ` · 过期 ${new Date((item.expires_at || 0) * 1000).toLocaleTimeString()}`,
      );
      const actions = approvalElement('div', 'approval-actions');
      const approve = approvalElement('button', 'btn primary small', '批准');
      approve.type = 'button';
      approve.addEventListener('click', async () => {
        approve.disabled = true;
        try {
          await api.approveTool(item.id);
          notify('已批准，把审批 ID 填回 Agent 节点的 approval_id 参数即可继续', 'success');
          renderApprovals();
        } catch (error) {
          approve.disabled = false;
          notify(error.message, 'error');
        }
      });
      const deny = approvalElement('button', 'btn subtle small', '拒绝');
      deny.type = 'button';
      deny.addEventListener('click', async () => {
        deny.disabled = true;
        try {
          await api.denyTool(item.id);
          notify('已拒绝该工具调用', 'info');
          renderApprovals();
        } catch (error) {
          deny.disabled = false;
          notify(error.message, 'error');
        }
      });
      const copy = approvalElement('button', 'btn subtle small', '复制 ID');
      copy.type = 'button';
      copy.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(item.id);
          notify('审批 ID 已复制', 'info');
        } catch {
          notify(item.id, 'info');
        }
      });
      actions.append(approve, deny, copy);
      if (
        securityState?.permission_level === 'full' &&
        !securityState?.bypass?.active &&
        (item.risk === 'high' || item.kind === 'escalation')
      ) {
        const insist = approvalElement('button', 'btn danger small', '坚持完全权限');
        insist.type = 'button';
        insist.title = '跳过人工审批，直接执行全部操作';
        insist.addEventListener('click', () => {
          const command = item.command_full || JSON.stringify(item.arguments || {}, null, 2);
          requestBypass(command).catch((error) => notify(error.message, 'error'));
        });
        actions.append(insist);
      }
      card.append(head, summary, args, meta, actions);
      return card;
    }),
  );
}

function applySecurityState(state) {
  securityState = state || null;
  const banner = document.getElementById('bypass-banner');
  const text = document.getElementById('bypass-banner-text');
  const active = Boolean(state?.bypass?.active);
  banner?.classList.toggle('hidden', !active);
  if (text && active) {
    text.textContent =
      `原因：${state.bypass.reason || '用户坚持完全权限'} · 人工审批已跳过；` +
      '后端仍执行白名单校验，单次命令最长 60 秒。';
  }
}

async function requestBypass(command = '') {
  const detail = [
    '豁免模式会跳过人工审批，Agent 的多步操作将直接执行，直至你退出、切换工作流或重启程序。',
    '后端仍会强制校验命令白名单与 AST，单次命令最长 60 秒，所有操作写入审计。',
    command ? `\n即将放行的操作：\n${String(command).slice(0, 800)}` : '',
    '\n确认开启？',
  ].join('\n');
  const ok = await panels.confirm('坚持完全权限（高风险）', detail, {
    confirmText: '我已知晓风险，开启豁免',
    danger: true,
  });
  if (!ok) return;
  const data = await api.activateBypass('用户坚持完全权限', String(command || '').slice(0, 2000));
  applySecurityState(data.state);
  notify('豁免模式已开启：切换工作流或重启后自动失效', 'warning');
  renderApprovals();
}

async function exitBypass() {
  try {
    const data = await api.clearBypass();
    applySecurityState(data.state);
    notify('已退出豁免模式', 'info');
    renderApprovals();
  } catch (error) {
    notify(error.message, 'error');
  }
}

function securityButton(label, detail, active, onClick) {
  const btn = approvalElement('button', `security-option${active ? ' active' : ''}`, '');
  btn.type = 'button';
  btn.append(approvalElement('strong', '', label), approvalElement('span', '', detail));
  btn.addEventListener('click', onClick);
  return btn;
}

function securityDirs(state) {
  const wrap = approvalElement('div', 'security-dirs');
  const label = approvalElement('label', '', '可写目录（每行一个，仅「指定目录修改」生效）');
  const area = document.createElement('textarea');
  area.rows = 3;
  area.value = (state.allowed_write_dirs || []).join('\n');
  area.placeholder = '例如：D:/FlowOrderData/outputs';
  const save = approvalElement('button', 'btn subtle small', '保存可写目录');
  save.type = 'button';
  save.addEventListener('click', async () => {
    const dirs = area.value
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
      .slice(0, 32);
    try {
      const data = await api.saveSecurity({ allowed_write_dirs: dirs });
      applySecurityState(data.state);
      notify('可写目录已保存', 'success');
    } catch (error) {
      notify(error.message, 'error');
    }
  });
  wrap.append(label, area, save);
  if (state.bypass?.active) {
    const off = approvalElement('button', 'btn danger small', '退出豁免模式');
    off.type = 'button';
    off.addEventListener('click', () => exitBypass());
    wrap.append(off);
  }
  return wrap;
}

async function renderSecurityPanel() {
  const root = document.getElementById('security-panel');
  if (!root) return;
  let state;
  try {
    state = await api.security();
  } catch (error) {
    root.replaceChildren(approvalElement('p', 'page-note', `安全设置读取失败：${error.message}`));
    return;
  }
  applySecurityState(state);
  const head = approvalElement('div', 'security-head');
  head.append(
    approvalElement('strong', '', '权限等级 × 审批方式'),
    approvalElement('span', 'page-note', `工作区：${state.workspace_root || ''}`),
  );
  const levels = approvalElement('div', 'security-grid');
  for (const level of state.matrix?.levels || []) {
    levels.append(
      securityButton(level.label, level.detail, level.value === state.permission_level, async () => {
        try {
          const data = await api.saveSecurity({ permission_level: level.value });
          applySecurityState(data.state);
          renderApprovals();
        } catch (error) {
          notify(error.message, 'error');
        }
      }),
    );
  }
  const modes = approvalElement('div', 'security-grid two');
  for (const mode of state.matrix?.modes || []) {
    modes.append(
      securityButton(mode.label, mode.detail, mode.value === state.approval_mode, async () => {
        try {
          const data = await api.saveSecurity({ approval_mode: mode.value });
          applySecurityState(data.state);
          renderApprovals();
        } catch (error) {
          notify(error.message, 'error');
        }
      }),
    );
  }
  root.replaceChildren(head, levels, modes, securityDirs(state));
}

function openSettings(section = 'providers') {  if (currentView === 'settings' && settingsView?.section === section) return;
  showView('settings');
  settingsView?.show(section);
}

async function deleteTemplate(id) {
  const ok = await panels.confirm('删除模板', '删除用户模板后不可恢复；内置模板不受影响。', {
    confirmText: '删除',
    danger: true,
  });
  if (!ok) return;
  try {
    await api.deleteTemplate(id);
    if (store.state.template.id === id) {
      store.state.template.id = null;
      store.markDirty();
    }
    await refreshTemplates();
    notify('模板已删除', 'success');
  } catch (error) {
    notify(error.message || '删除失败', 'error');
  }
}

async function openRunFromHistory(runId) {
  showView('workflow');
  store.setActiveRun(runId);
  store.setRightTab('run');
  store.setUi({ logCollapsed: false });
  await loadRunDetail(runId);
  panels.renderRunPanel();
}

async function loadBootstrap() {
  try {
    const [meta, nodes, templates, config, runs] = await Promise.all([
      api.meta(),
      api.nodes(),
      api.templates(),
      api.config(),
      api.runs(30),
    ]);
    store.setMeta(meta);
    store.setManifests(nodes.nodes || []);
    store.setPlugins(nodes.plugins || []);
    store.setRuntime(nodes.runtime || null);
    store.setTemplates(templates.templates || []);
    store.setConfig(config.config);
    store.setRuns(runs.runs || []);
    panels.renderAll();
  } catch (error) {
    notify(error.message || '无法连接后端', 'error');
  }
}

async function loadInitialTemplate() {
  const templates = store.state.templates;
  const hello = templates.find((item) => item.id === 'hello_flow') || templates[0];
  if (hello) {
    try {
      await loadTemplateById(hello.id, { skipConfirm: true, silent: true });
      return;
    } catch {
      // 回退到空白流程
    }
  }
  store.newTemplate();
  panels.renderAll();
  requestAnimationFrame(() => canvas.fitView());
}

// ------------------------------------------------------------------
// 工具栏
// ------------------------------------------------------------------
function bindToolbar() {
  templateName.addEventListener('input', () => {
    store.setName(templateName.value);
  });
  templateName.addEventListener('blur', () => {
    if (!templateName.value.trim()) {
      templateName.value = '未命名流程';
      store.setName(templateName.value);
    }
  });

  document.getElementById('btn-new')?.addEventListener('click', newTemplate);
  document.getElementById('btn-save')?.addEventListener('click', saveTemplate);
  document.getElementById('btn-import')?.addEventListener('click', () => fileInput.click());
  document.getElementById('btn-export')?.addEventListener('click', exportTemplate);
  btnRun?.addEventListener('click', () => runCurrent());
  btnStop?.addEventListener('click', cancelRunActive);
  document.getElementById('btn-theme')?.addEventListener('click', toggleTheme);
  fileInput?.addEventListener('change', async () => {
    const file = fileInput.files?.[0];
    fileInput.value = '';
    if (file) await importFile(file);
  });
}

function bindStoreEvents() {
  store.on('template', (template) => {
    if (document.activeElement !== templateName) {
      if (templateName.value !== template.name) templateName.value = template.name || '';
    }
    document.title = `${template.name || '未命名流程'} · 流序 FlowOrder`;
  });
  store.on('dirty', (dirty) => {
    dirtyDot.hidden = !dirty;
  });
  store.on('connection', ({ status }) => {
    if (!wsStatus) return;
    wsStatus.classList.toggle('online', status === 'online');
    wsStatus.classList.toggle('offline', status === 'offline');
    wsLabel.textContent = status === 'online' ? '已连接' : status === 'connecting' ? '连接中' : '未连接';
    if (status === 'offline' && lastConnection === 'online') {
      notify('WebSocket 已断开，正在重连…', 'warning');
    }
    lastConnection = status;
  });
  store.on('run', () => updateRunButtons());
  store.on('run-history', () => updateRunButtons());
}

function bindCanvasDrop() {
  const wrap = document.getElementById('canvas-wrap');
  wrap.addEventListener('dragover', (event) => {
    event.preventDefault();
    if (event.dataTransfer?.types?.includes('Files')) {
      wrap.classList.add('dragging-file');
    }
    event.dataTransfer.dropEffect = event.dataTransfer?.types?.includes('Files') ? 'copy' : 'copy';
  });
  wrap.addEventListener('dragleave', (event) => {
    if (!wrap.contains(event.relatedTarget)) wrap.classList.remove('dragging-file');
  });
  wrap.addEventListener('drop', async (event) => {
    event.preventDefault();
    wrap.classList.remove('dragging-file');
    const file = event.dataTransfer?.files?.[0];
    if (file) {
      const point = canvas.clientToWorld(event.clientX, event.clientY);
      if (file.name.toLowerCase().endsWith('.json')) {
        await importFile(file);
      } else {
        await importImage(file, point);
      }
      return;
    }
    const type =
      event.dataTransfer?.getData('application/x-floworder-node') ||
      event.dataTransfer?.getData('text/plain');
    if (type) {
      const point = canvas.clientToWorld(event.clientX, event.clientY);
      store.addNode(type, point.x - 118, point.y - 50);
      canvas.fitView();
    }
  });
}

function bindKeyboard() {
  document.addEventListener('keydown', (event) => {
    const tag = event.target?.tagName?.toLowerCase();
    const editing = tag === 'input' || tag === 'textarea' || tag === 'select' || event.target?.isContentEditable;
    const modifier = event.ctrlKey || event.metaKey;
    if (modifier && event.key.toLowerCase() === 's') {
      event.preventDefault();
      saveTemplate();
      return;
    }
    if (modifier && event.key === 'Enter') {
      event.preventDefault();
      runCurrent();
      return;
    }
    if (editing) return;
    if (modifier && (event.key.toLowerCase() === 'm' || event.key.toLowerCase() === 'b')) {
      const nodeId = store.state.selection.nodeId;
      const node = nodeId ? store.nodeById(nodeId) : null;
      if (!node) return;
      event.preventDefault();
      const key = event.key.toLowerCase();
      if (key === 'm') {
        const enable = !node.muted;
        store.updateNode(node.id, { muted: enable, bypassed: false }, { history: true });
        notify(enable ? '已静音节点' : '已取消静音', 'info');
      } else {
        const enable = !node.bypassed;
        store.updateNode(node.id, { bypassed: enable, muted: false }, { history: true });
        notify(enable ? '已旁路节点' : '已取消旁路', 'info');
      }
      return;
    }
    if (modifier && event.key.toLowerCase() === 'g') {
      event.preventDefault();
      canvas.createGroupFromSelection();
      return;
    }
    if (modifier && event.key.toLowerCase() === 'z') {
      event.preventDefault();
      if (event.shiftKey) store.redo();
      else store.undo();
      return;
    }
    if (modifier && event.key.toLowerCase() === 'y') {
      event.preventDefault();
      store.redo();
      return;
    }
    if (modifier && event.key.toLowerCase() === 'd') {
      event.preventDefault();
      if (store.state.selection.nodeId) store.duplicateNode(store.state.selection.nodeId);
      return;
    }
    if (event.key === 'Delete' || event.key === 'Backspace') {
      if ((store.state.selection.nodeIds || []).length) {
        event.preventDefault();
        store.deleteSelectedNodes();
      } else if (store.state.selection.nodeId) {
        event.preventDefault();
        store.deleteNode(store.state.selection.nodeId);
      } else if (store.state.selection.edgeId) {
        event.preventDefault();
        store.deleteEdge(store.state.selection.edgeId);
      } else if (store.state.selection.groupId) {
        event.preventDefault();
        store.deleteGroup(store.state.selection.groupId);
      }
      return;
    }
    if (event.key === 'Escape') {
      canvas.cancelConnection();
      store.clearSelection();
      return;
    }
    if (event.key === 'f' || event.key === 'F') {
      if (!modifier) canvas.fitView();
    }
  });
  window.addEventListener('beforeunload', (event) => {
    if (store.state.dirty) {
      event.preventDefault();
      event.returnValue = '';
    }
  });
}

// ------------------------------------------------------------------
// 模板操作
// ------------------------------------------------------------------
async function newTemplate() {
  if (store.state.dirty) {
    const ok = await panels.confirm('新建流程', '当前流程有未保存的修改，继续会丢弃这些修改。', {
      confirmText: '继续新建',
      danger: true,
    });
    if (!ok) return;
  }
  store.newTemplate();
  localStorage.removeItem('floworder.lastTemplate');
  panels.renderAll();
  document.getElementById('btn-undo').disabled = true;
  document.getElementById('btn-redo').disabled = true;
  requestAnimationFrame(() => canvas.fitView());
  notify('已新建空白流程', 'info');
}

async function saveTemplate() {
  const template = store.toTemplate();
  if (!template.name?.trim()) {
    template.name = '未命名流程';
    store.setName(template.name);
  }
  try {
    const response = await api.saveTemplate(template);
    store.markSaved(response.template);
    localStorage.setItem('floworder.lastTemplate', response.template.id);
    notify('模板已保存', 'success');
    await refreshTemplates();
  } catch (error) {
    notify(error.message || '保存失败', 'error');
  }
}

async function refreshTemplates() {
  try {
    const response = await api.templates();
    store.setTemplates(response.templates || []);
  } catch (error) {
    notify(error.message || '读取模板失败', 'error');
  }
}

async function loadTemplateById(id, { skipConfirm = false, silent = false } = {}) {
  if (!id) return;
  if (!skipConfirm && store.state.dirty) {
    const ok = await panels.confirm('打开模板', '当前流程有未保存的修改，继续会丢弃这些修改。', {
      confirmText: '继续打开',
      danger: true,
    });
    if (!ok) return;
  }
  const response = await api.template(id);
  store.loadTemplate(response.template);
  localStorage.setItem('floworder.lastTemplate', id);
  if (securityState?.bypass?.active) {
    api
      .clearBypass()
      .then((data) => applySecurityState(data.state))
      .catch(() => {});
  }
  panels.renderAll();
  requestAnimationFrame(() => canvas.fitView());
  if (!silent) notify(`已打开：${response.template.name}`, 'info');
}

async function exportTemplate() {
  const template = store.toTemplate();
  const filename = `${safeFileStem(template.name)}.json`;
  downloadJSON(filename, template);
  notify(`已导出 ${filename}`, 'success');
}

async function importFile(file) {
  if (!file.name.toLowerCase().endsWith('.json')) {
    notify('请选择 JSON 模板文件', 'warning');
    return;
  }
  if (file.size > 2 * 1024 * 1024) {
    notify('模板文件超过 2MB', 'error');
    return;
  }
  try {
    const text = await file.text();
    const raw = JSON.parse(text);
    const template = normalizeTemplate(raw);
    if (store.state.dirty) {
      const ok = await panels.confirm('导入模板', '当前流程有未保存的修改，继续会丢弃这些修改。', {
        confirmText: '继续导入',
        danger: true,
      });
      if (!ok) return;
    }
    template.id = null;
    store.loadTemplate(template, { dirty: true });
    panels.renderAll();
    localStorage.removeItem('floworder.lastTemplate');
    requestAnimationFrame(() => canvas.fitView());
    notify(`已导入：${template.name}`, 'success');
  } catch (error) {
    notify(`导入失败：${error.message}`, 'error');
  }
}

async function importImage(file, point) {
  if (!file.type.startsWith('image/')) {
    notify('只支持拖入 JSON 模板或图片文件', 'warning');
    return;
  }
  if (file.size > 25 * 1024 * 1024) {
    notify('图片超过 25MB 上限', 'error');
    return;
  }
  try {
    const buffer = new Uint8Array(await file.arrayBuffer());
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < buffer.length; i += chunk) {
      binary += String.fromCharCode(...buffer.subarray(i, i + chunk));
    }
    const response = await api.uploadFile(file.name, btoa(binary));
    const uploaded = response.file;
    const node = store.addNode('file_upload', point.x - 118, point.y - 50);
    if (node) {
      store.setNodeParams(node.id, { ...(node.params || {}), path: uploaded.path });
      store.updateNode(node.id, { label: file.name }, { history: true });
    }
    notify(`已导入图片：${file.name}`, 'success');
  } catch (error) {
    notify(`图片导入失败：${error.message}`, 'error');
  }
}

function addNodeAtCenter(type) {
  const rect = document.getElementById('canvas-wrap').getBoundingClientRect();
  const point = canvas.clientToWorld(rect.left + rect.width / 2, rect.top + rect.height / 2);
  store.addNode(type, point.x - 124, point.y - 68);
}

// ------------------------------------------------------------------
// 运行
// ------------------------------------------------------------------
async function runCurrent(targetNode = null) {
  const template = store.toTemplate();
  if (!template.nodes.length) {
    notify('流程还没有节点，先从左侧拖入一个吧', 'warning');
    return;
  }
  const errors = validateLocal(template, store.state.manifestById);
  if (errors.length) {
    notify(errors[0], 'error');
    return;
  }
  try {
    const response = await api.run({ template, target_node: targetNode || undefined });
    store.startRun(response);
    store.setRightTab('run');
    store.setUi({ logCollapsed: false, logRun: '', autoscroll: true });
    panels.renderRunPanel();
    panels.renderLogs();
    notify(targetNode ? '已开始运行到此节点' : '已开始运行', 'info');
    updateRunButtons();
  } catch (error) {
    notify(error.message || '运行失败', 'error');
  }
}

async function cancelRunActive() {
  const run = store.activeRun();
  if (!run) return;
  await cancelRun(run.run_id);
}

async function cancelRun(runId) {
  if (!runId) return;
  try {
    await api.cancelRun(runId);
    notify('已发送取消请求', 'warning');
    await loadRunDetail(runId);
  } catch (error) {
    notify(error.message || '取消失败', 'error');
  }
}

async function loadRunDetail(runId) {
  try {
    const response = await api.runDetail(runId);
    store.mergeRunDetail(response.run);
    panels.renderRunPanel();
    panels.renderLogs();
    panels.updateNodeRuntime();
  } catch (error) {
    notify(error.message || '读取运行详情失败', 'error');
  }
}

async function refreshRuns() {
  try {
    const response = await api.runs(30);
    store.setRuns(response.runs || []);
    panels.renderRunPanel();
  } catch (error) {
    notify(error.message || '刷新运行列表失败', 'error');
  }
}

function updateRunButtons() {
  if (!btnStop) return;
  const run = store.activeRun();
  const busy = run && ['queued', 'running', 'cancelling'].includes(run.status);
  btnStop.disabled = !busy;
  if (btnRun) btnRun.disabled = false;
}

// ------------------------------------------------------------------
// WebSocket 消息
// ------------------------------------------------------------------
function handleWsStatus(status, detail) {
  store.setConnection(status, detail);
}

function handleMessage(message) {
  switch (message.type) {
    case 'hello': {
      store.setMeta(message.meta);
      store.setManifests(message.nodes || []);
      store.setPlugins(message.plugins || []);
      store.setConfig(message.config);
      store.setRuns(message.runs || []);
      store.setConnection('online');
      panels.renderAll();
      break;
    }
    case 'run_status': {
      store.applyRunStatus(message);
      updateRunButtons();
      if (['success', 'failed', 'cancelled'].includes(message.status)) {
        if (lastRunStatus !== `${message.run_id}:${message.status}`) {
          lastRunStatus = `${message.run_id}:${message.status}`;
          if (message.status === 'success') notify('运行完成', 'success');
          else if (message.status === 'failed') notify(`运行失败：${message.error || '查看日志'}`, 'error');
          else notify('运行已取消', 'warning');
        }
        setTimeout(() => loadRunDetail(message.run_id), 150);
      }
      break;
    }
    case 'node_status': {
      store.applyNodeStatus(message);
      updateRunButtons();
      break;
    }
    case 'log': {
      store.addLog(message);
      break;
    }
    case 'plugin_reloaded': {
      if (message.ok) {
        notify(`插件已重载：${message.id}`, 'success');
        refreshNodes();
      } else {
        notify(`插件重载失败：${message.error || message.id}`, 'error');
      }
      break;
    }
    case 'template_saved': {
      refreshTemplates();
      break;
    }
    case 'trigger_fired': {
      notify(`触发器已启动流程（${message.reason || message.node_id}）`, 'info');
      refreshRuns();
      break;
    }
    case 'direct_reply': {
      const text = String(message.message || '');
      store.addLog({
        run_id: message.run_id || '',
        node_id: message.node_id || '',
        level: message.level || 'info',
        message: `[直接回复] ${text}`,
        ts: message.ts || new Date().toISOString(),
        local: true,
      });
      notify(text.length > 180 ? `${text.slice(0, 180)}…` : text || '流程回复', message.level || 'info');
      break;
    }
    case 'storage_cleaned': {
      notify(`已清理 ${message.removed_files || 0} 个文件`, 'success');
      break;
    }
    default:
      break;
  }
}

async function refreshNodes() {
  try {
    const response = await api.nodes();
    store.setManifests(response.nodes || []);
    store.setPlugins(response.plugins || []);
    store.setRuntime(response.runtime || null);
  } catch (error) {
    notify(error.message || '刷新节点失败', 'error');
  }
}

async function reloadPlugins() {
  try {
    const response = await fetch('/api/plugins/reload', { method: 'POST' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || '重载失败');
    await refreshNodes();
    notify(`插件已重载（${data.loaded ?? 0} 个可用）`, 'success');
    await refreshTemplates();
  } catch (error) {
    notify(error.message || '重载失败', 'error');
  }
}

// ------------------------------------------------------------------
// 主题
// ------------------------------------------------------------------
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme === 'dark' ? 'dark' : 'light';
  const icon = document.querySelector('#btn-theme use');
  if (icon) icon.setAttribute('href', theme === 'dark' ? '#i-sun' : '#i-moon');
  localStorage.setItem('floworder.theme', theme === 'dark' ? 'dark' : 'light');
  // 小地图用 canvas 绘制，不随 CSS 变量自动重绘。
  canvas?.drawMinimap();
}

function toggleTheme() {
  applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
}

// ------------------------------------------------------------------
boot().catch((error) => {
  console.error(error);
  window.showFlowFatal?.(error.stack || error.message || String(error));
  const list = document.getElementById('log-list');
  if (list) list.textContent = `应用启动失败：${error.message}`;
});
