/* 面板：节点库、模板库、属性检查器、运行历史、日志、设置与弹窗。 */

import { api } from './api.js';
import { collectImagePreviews, imageThumb, imageThumbSrc } from './image.js';
import { renderMarkdown } from './markdown.js';
import { CATEGORIES, FUNNEL_LIMIT, categoryClass, formatDateTime, formatDuration, formatTime, funnelEntries, escapeHtml, truncate, manifestMissing } from './model.js';

const STATUS_TEXT = {
  queued: '排队',
  running: '运行中',
  cancelling: '取消中',
  success: '成功',
  failed: '失败',
  cancelled: '已取消',
  skipped: '跳过',
  idle: '空闲',
};

const LEVEL_TEXT = {
  debug: 'DEBUG',
  info: 'INFO',
  warning: 'WARN',
  error: 'ERROR',
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, className = 'btn', onClick) {
  const node = el('button', className, text);
  node.type = 'button';
  if (onClick) node.addEventListener('click', onClick);
  return node;
}

function funnelValueText(value) {
  if (value === null) return 'null';
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }
  return String(value ?? '');
}

function parseFunnelValue(text) {
  const trimmed = String(text ?? '').trim();
  if (!trimmed) return '';
  if (/^-?(?:0|[1-9]\d*)(?:\.\d+)?$/.test(trimmed)) return Number(trimmed);
  if (trimmed === 'true') return true;
  if (trimmed === 'false') return false;
  if (trimmed === 'null') return null;
  if (/^[\[{]/.test(trimmed)) {
    try {
      return JSON.parse(trimmed);
    } catch {
      return text;
    }
  }
  return text;
}

function statusPill(status) {
  const node = el('span', `status-pill ${status || 'idle'}`, STATUS_TEXT[status] || status || '未知');
  return node;
}

function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 * 1024 * 1024) return `${(value / 1024 / 1024).toFixed(2)} MB`;
  return `${(value / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function parseJSON(text) {
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch (error) {
    return { ok: false, error: error.message };
  }
}

export class Panels {
  constructor(store, options = {}) {
    this.store = store;
    this.options = options;
    this.searchTerm = '';
    this.logTimer = null;
    this.runSelectKey = '';
    this.palette = document.getElementById('palette');
    this.paletteSearch = document.getElementById('palette-search');
    this.paletteCount = document.getElementById('palette-count');
    this.templateList = document.getElementById('template-list');
    this.templateSearch = document.getElementById('template-tab-search');
    this.templateSearchTerm = '';
    this.inspector = document.getElementById('inspector');
    this.runPanel = document.getElementById('run-panel');
    this.logList = document.getElementById('log-list');
    this.logCount = document.getElementById('log-count');
    this.logLevel = document.getElementById('log-level');
    this.logRun = document.getElementById('log-run');
    this.logAutoscroll = document.getElementById('log-autoscroll');
    this.runSummary = document.getElementById('run-summary');
    this.appShell = document.getElementById('app');
    this.logbar = document.getElementById('logbar');
    this.workspace = document.getElementById('workspace');
    this.leftPanel = document.getElementById('left-panel');
    this.rightPanel = document.getElementById('right-panel');
    this.modalRoot = document.getElementById('modal-root');
    this.toastContainer = document.getElementById('toast-container');
    this.jumpRoot = document.getElementById('palette-jumps');
    // v3：初始全部展开；允许用户主动收起全部分类，不再自动展开。
    this.collapsedCategories = new Set(this.readJson('floworder.palette.collapsed.v3', []));
    this.visibleCategories = [];
    this.panelState = { left: false, right: false, ...this.readJson('floworder.panels', {}) };
    this.bind();
    this.subscribe();
    this.applyPanelState();
    this.renderAll();
  }

  readJson(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch {
      return fallback;
    }
  }

  writeJson(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // localStorage 不可用时只保留当前会话状态。
    }
  }

  // ------------------------------------------------------------------
  subscribe() {
    this.store.on('manifests', () => {
      this.renderPalette();
      this.renderInspector();
    });
    this.store.on('plugins', () => this.renderPalette());
    this.store.on('templates', () => this.renderTemplates());
    this.store.on('graph', () => this.renderInspector());
    this.store.on('selection', () => this.renderInspector());
    this.store.on('run', () => {
      this.renderRunPanel();
      this.updateNodeRuntime();
      this.renderRunSelect();
      this.renderRunSummary();
    });
    this.store.on('run-history', () => {
      this.renderRunPanel();
      this.renderRunSelect();
      this.renderRunSummary();
    });
    this.store.on('log', () => this.scheduleLogs());
    this.store.on('logs-clear', () => this.renderLogs());
    this.store.on('ui', () => {
      this.syncUi();
      this.renderLogs();
    });
    this.store.on('connection', () => this.renderRunSummary());
  }

  bind() {
    this.bindPanelControls();
    this.paletteSearch?.addEventListener('input', () => {
      this.searchTerm = this.paletteSearch.value.trim().toLowerCase();
      this.renderPalette();
    });
    this.templateSearch?.addEventListener('input', () => {
      this.templateSearchTerm = this.templateSearch.value.trim().toLowerCase();
      this.renderTemplates();
    });

    document.querySelectorAll('[data-left-tab]').forEach((tab) => {
      tab.addEventListener('click', () => this.store.setLeftTab(tab.dataset.leftTab));
    });
    document.querySelectorAll('[data-right-tab]').forEach((tab) => {
      tab.addEventListener('click', () => this.store.setRightTab(tab.dataset.rightTab));
    });
    document.getElementById('btn-template-tab')?.addEventListener('click', () => {
      this.store.setLeftTab('templates');
    });
    document.getElementById('btn-empty-template')?.addEventListener('click', () => {
      this.store.setLeftTab('templates');
    });

    this.templateList.addEventListener('click', (event) => {
      const deleteButton = event.target.closest('[data-delete-template]');
      if (deleteButton) {
        event.stopPropagation();
        this.deleteTemplate(deleteButton.dataset.deleteTemplate);
        return;
      }
      const card = event.target.closest('[data-template-id]');
      if (card) this.options.onLoadTemplate?.(card.dataset.templateId);
    });

    this.logLevel?.addEventListener('change', () => {
      this.store.setUi({ logLevel: this.logLevel.value });
    });
    this.logRun?.addEventListener('change', () => {
      this.store.setUi({ logRun: this.logRun.value });
    });
    this.logAutoscroll?.addEventListener('change', () => {
      this.store.setUi({ autoscroll: this.logAutoscroll.checked });
    });
    document.getElementById('btn-clear-log')?.addEventListener('click', () => {
      const runId = this.store.state.ui.logRun || this.store.state.activeRunId || '';
      this.store.clearLogs(runId);
      this.toast('日志已清空', 'info');
    });
    document.getElementById('btn-log-toggle')?.addEventListener('click', () => {
      this.store.setUi({ logCollapsed: !this.store.state.ui.logCollapsed });
    });

    document.getElementById('btn-reload-plugins')?.addEventListener('click', () => {
      this.options.onReloadPlugins?.();
    });
    document.getElementById('btn-expand-palette')?.addEventListener('click', () => {
      this.setAllCategories(false);
    });
    document.getElementById('btn-collapse-palette')?.addEventListener('click', () => {
      this.setAllCategories(true);
    });

    this.inspector.addEventListener('click', (event) => {
      const action = event.target.closest('[data-action]');
      if (!action) return;
      const nodeId = this.store.state.selection.nodeId;
      if (action.dataset.action === 'delete-node' && nodeId) {
        this.store.deleteNode(nodeId);
      } else if (action.dataset.action === 'duplicate-node' && nodeId) {
        this.store.duplicateNode(nodeId);
      } else if (action.dataset.action === 'delete-edge') {
        const edgeId = this.store.state.selection.edgeId;
        if (edgeId) this.store.deleteEdge(edgeId);
      } else if (action.dataset.action === 'copy-id' && nodeId) {
        navigator.clipboard?.writeText(nodeId).then(
          () => this.toast('节点 ID 已复制', 'success'),
          () => this.toast('复制失败', 'error'),
        );
      } else if (action.dataset.action === 'show-templates') {
        this.store.setLeftTab('templates');
      }
    });

    this.runPanel.addEventListener('click', (event) => {
      const cancel = event.target.closest('[data-cancel-run]');
      if (cancel) {
        this.options.onCancelRun?.(cancel.dataset.cancelRun);
        return;
      }
      const logButton = event.target.closest('[data-show-run-logs]');
      if (logButton) {
        this.store.setUi({ logRun: logButton.dataset.showRunLogs, logCollapsed: false, autoscroll: true });
        this.store.setRightTab('run');
        return;
      }
      const rerun = event.target.closest('[data-rerun]');
      if (rerun) {
        this.options.onRerun?.();
        return;
      }
      const refresh = event.target.closest('[data-refresh-runs]');
      if (refresh) {
        this.options.onRefreshRuns?.();
        return;
      }
      const card = event.target.closest('[data-run-id]');
      if (card) {
        this.store.setActiveRun(card.dataset.runId);
        this.store.setRightTab('run');
        this.options.onActivateRun?.(card.dataset.runId);
      }
    });
  }

  bindPanelControls() {
    document.getElementById('btn-collapse-left')?.addEventListener('click', () => this.setPanelCollapsed('left', true));
    document.getElementById('btn-collapse-right')?.addEventListener('click', () => this.setPanelCollapsed('right', true));
    document.getElementById('btn-expand-left')?.addEventListener('click', () => this.setPanelCollapsed('left', false));
    document.getElementById('btn-expand-right')?.addEventListener('click', () => this.setPanelCollapsed('right', false));
    this.jumpRoot?.addEventListener('click', (event) => {
      const chip = event.target.closest('[data-jump-category]');
      if (chip) this.jumpToCategory(chip.dataset.jumpCategory);
    });
  }

  setPanelCollapsed(side, collapsed) {
    this.panelState[side] = Boolean(collapsed);
    this.applyPanelState();
    this.writeJson('floworder.panels', this.panelState);
    setTimeout(() => this.options.onPanelResize?.(), 220);
  }

  applyPanelState() {
    const left = Boolean(this.panelState.left);
    const right = Boolean(this.panelState.right);
    this.leftPanel?.classList.toggle('collapsed', left);
    this.rightPanel?.classList.toggle('collapsed', right);
    this.workspace?.classList.toggle('left-collapsed', left);
    this.workspace?.classList.toggle('right-collapsed', right);
    for (const button of document.querySelectorAll('#btn-collapse-left, #btn-expand-left')) {
      button.setAttribute('aria-expanded', String(!left));
    }
    for (const button of document.querySelectorAll('#btn-collapse-right, #btn-expand-right')) {
      button.setAttribute('aria-expanded', String(!right));
    }
  }

  setAllCategories(collapsed) {
    if (this.searchTerm) {
      this.searchTerm = '';
      if (this.paletteSearch) this.paletteSearch.value = '';
    }
    const categories = CATEGORIES.filter((category) =>
      (this.store.state.manifests || []).some((manifest) => (manifest.category || '其他') === category),
    );
    this.collapsedCategories = collapsed ? new Set(categories) : new Set();
    this.writeJson('floworder.palette.collapsed.v3', [...this.collapsedCategories]);
    this.renderPalette();
  }

  jumpToCategory(category) {
    this.store.setLeftTab('nodes');
    if (this.panelState.left) {
      this.setPanelCollapsed('left', false);
    }
    if (this.searchTerm) {
      this.searchTerm = '';
      if (this.paletteSearch) this.paletteSearch.value = '';
    }
    this.collapsedCategories.delete(category);
    this.writeJson('floworder.palette.collapsed.v3', [...this.collapsedCategories]);
    this.renderPalette();
    requestAnimationFrame(() => {
      const card = this.palette?.querySelector(`[data-palette-category="${CSS.escape(category)}"]`);
      if (!card) return;
      card.scrollIntoView({ block: 'start', behavior: 'smooth' });
      card.classList.add('jump-target');
      const chip = this.jumpRoot?.querySelector(`[data-jump-category="${CSS.escape(category)}"]`);
      chip?.classList.add('active');
      setTimeout(() => {
        card.classList.remove('jump-target');
        chip?.classList.remove('active');
      }, 1400);
    });
  }

  toggleCategory(category) {
    if (this.collapsedCategories.has(category)) this.collapsedCategories.delete(category);
    else this.collapsedCategories.add(category);
    this.writeJson('floworder.palette.collapsed.v3', [...this.collapsedCategories]);
    this.renderPalette();
  }

  // ------------------------------------------------------------------
  renderAll() {
    this.renderPalette();
    this.renderTemplates();
    this.renderInspector();
    this.renderRunPanel();
    this.renderRunSelect();
    this.renderLogs();
    this.renderRunSummary();
    this.syncUi();
  }

  syncUi() {
    const ui = this.store.state.ui;
    document.querySelectorAll('[data-left-tab]').forEach((tab) => {
      tab.classList.toggle('active', tab.dataset.leftTab === ui.leftTab);
    });
    document.getElementById('left-nodes')?.classList.toggle('hidden', ui.leftTab !== 'nodes');
    document.getElementById('left-templates')?.classList.toggle('hidden', ui.leftTab !== 'templates');
    document.querySelectorAll('[data-right-tab]').forEach((tab) => {
      tab.classList.toggle('active', tab.dataset.rightTab === ui.rightTab);
    });
    this.inspector.classList.toggle('hidden', ui.rightTab !== 'inspect');
    this.runPanel.classList.toggle('hidden', ui.rightTab !== 'run');
    this.logbar.classList.toggle('collapsed', ui.logCollapsed);
    this.appShell.classList.toggle('log-collapsed', ui.logCollapsed);
    if (this.logLevel) this.logLevel.value = ui.logLevel;
    if (this.logAutoscroll) this.logAutoscroll.checked = ui.autoscroll;
    if (this.logRun && this.logRun.value !== ui.logRun) this.logRun.value = ui.logRun;
  }

  // ------------------------------------------------------------------
  // 节点库
  // ------------------------------------------------------------------
  renderPalette() {
    if (!this.palette) return;
    const manifests = this.store.state.manifests || [];
    const term = this.searchTerm;
    const filtered = manifests.filter((manifest) => {
      if (!term) return true;
      return [manifest.name, manifest.id, manifest.description, manifest.category]
        .join(' ')
        .toLowerCase()
        .includes(term);
    });
    const groups = new Map();
    for (const manifest of filtered) {
      const category = manifest.category || '其他';
      if (!groups.has(category)) groups.set(category, []);
      groups.get(category).push(manifest);
    }
    const order = [...CATEGORIES.filter((category) => category !== '其他'), '其他'];
    const allCategories = order.filter((category) =>
      manifests.some((manifest) => (manifest.category || '其他') === category),
    );
    const fragment = document.createDocumentFragment();
    for (const category of order) {
      const items = groups.get(category);
      if (!items?.length) continue;
      items.sort((a, b) => String(a.name).localeCompare(String(b.name), 'zh-CN'));
      const collapsed = !term && this.collapsedCategories.has(category);
      const card = el('section', `palette-card ${categoryClass(category)}${collapsed ? ' collapsed' : ''}`);
      card.dataset.paletteCategory = category;
      const head = el('button', 'palette-card-head');
      head.type = 'button';
      head.title = `${category}：点击${collapsed ? '展开' : '折叠'}`;
      head.setAttribute('aria-expanded', String(!collapsed));
      head.innerHTML = `
        <span class="cat-dot" aria-hidden="true"></span>
        <strong>${escapeHtml(category)}</strong>
        <span class="cat-count">${items.length}</span>
        <svg class="icon cat-chevron" aria-hidden="true"><use href="#i-chevron"></use></svg>
      `;
      head.addEventListener('click', () => this.toggleCategory(category));
      const body = el('div', 'palette-card-body');
      for (const manifest of items) {
        const item = el('div', `palette-item ${categoryClass(manifest.category)}`);
        item.draggable = true;
        item.dataset.type = manifest.id;
        item.title = `${manifest.name}\n${manifest.description || ''}`;
        item.innerHTML = `
          <div class="p-icon">${escapeHtml(manifest.icon || '◆')}</div>
          <div class="p-copy">
            <div class="p-name">${escapeHtml(manifest.name || manifest.id)}</div>
            <div class="p-desc">${escapeHtml(truncate(manifest.description || manifest.id, 66))}</div>
          </div>
        `;
        item.addEventListener('dragstart', (event) => {
          event.dataTransfer.setData('application/x-floworder-node', manifest.id);
          event.dataTransfer.setData('text/plain', manifest.id);
          event.dataTransfer.effectAllowed = 'copy';
        });
        item.addEventListener('click', () => this.options.onAddNode?.(manifest.id));
        body.appendChild(item);
      }
      card.append(head, body);
      fragment.appendChild(card);
    }
    const failures = (this.store.state.plugins || []).filter((item) => !item.loaded);
    if (failures.length) {
      const warning = el('div', 'warn-note');
      warning.textContent = `${failures.length} 个节点插件未能加载，详见设置。`;
      fragment.appendChild(warning);
    }
    if (!fragment.childNodes.length) {
      fragment.appendChild(el('div', 'palette-empty', '没有匹配的节点'));
    }
    this.palette.replaceChildren(fragment);
    this.visibleCategories = allCategories;
    this.renderJumpChips(allCategories);
    if (this.paletteCount) this.paletteCount.textContent = String(manifests.length);
  }

  renderJumpChips(categories) {
    if (!this.jumpRoot) return;
    const labels = {
      'AI 模型': 'AI',
      逻辑: '逻辑',
      数据: '数据',
      知识: '知识',
      触发: '触发',
      文件: '文件',
      基础: '基础',
      网络: '网络',
      工具: '工具',
      其他: '其他',
    };
    this.jumpRoot.replaceChildren(
      ...categories.map((category) => {
        const chip = el('button', 'jump-chip', labels[category] || category);
        chip.type = 'button';
        chip.dataset.jumpCategory = category;
        chip.title = `展开并跳转到「${category}」`;
        return chip;
      }),
    );
  }

  // ------------------------------------------------------------------
  // 模板库
  // ------------------------------------------------------------------
  renderTemplates() {
    if (!this.templateList) return;
    const { templates, template } = this.store.state;
    if (!templates.length) {
      this.templateList.replaceChildren(el('div', 'palette-empty', '还没有模板'));
      return;
    }
    const term = this.templateSearchTerm;
    const visible = term
      ? templates.filter((item) =>
          [item.name, item.id, item.description, item.source === 'user' ? '用户 我的' : '内置', ...(item.tags || [])]
            .join(' ')
            .toLowerCase()
            .includes(term),
        )
      : templates;
    if (!visible.length) {
      this.templateList.replaceChildren(el('div', 'palette-empty', '没有匹配的模板'));
      return;
    }
    const fragment = document.createDocumentFragment();
    for (const item of visible) {
      const card = el('div', 'template-card');
      card.dataset.templateId = item.id;
      if (template.id === item.id) card.classList.add('active');
      const title = el('h4', '', item.name || item.id);
      const desc = el('p', '', item.description || '无描述');
      const meta = el('div', 't-meta');
      const source = el('span', 't-source', item.source === 'user' ? '用户' : '内置');
      const counts = el('span', '', `${item.node_count} 个节点`);
      meta.append(source, counts);
      card.append(title, desc, meta);
      if (item.source === 'user') {
        const deleteButton = el('button', 'icon-btn danger', '×');
        deleteButton.type = 'button';
        deleteButton.dataset.deleteTemplate = item.id;
        deleteButton.title = '删除这个用户模板';
        deleteButton.style.position = 'absolute';
        deleteButton.style.right = '6px';
        deleteButton.style.top = '6px';
        card.style.position = 'relative';
        card.appendChild(deleteButton);
      }
      fragment.appendChild(card);
    }
    this.templateList.replaceChildren(fragment);
  }

  async deleteTemplate(id) {
    const ok = await this.confirm('删除模板', '只会删除用户模板，内置模板不受影响。确定继续？', {
      confirmText: '删除',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteTemplate(id);
      this.toast('模板已删除', 'success');
      this.options.onRefreshTemplates?.();
    } catch (error) {
      this.toast(error.message || '删除失败', 'error');
    }
  }

  // ------------------------------------------------------------------
  // 属性检查器
  // ------------------------------------------------------------------
  renderInspector() {
    if (!this.inspector) return;
    const { nodeId, edgeId } = this.store.state.selection;
    if (nodeId) {
      const node = this.store.nodeById(nodeId);
      if (node) {
        this.renderNodeInspector(node);
        return;
      }
      this.store.clearSelection();
    }
    if (edgeId) {
      const edge = this.store.edgeById(edgeId);
      if (edge) {
        this.renderEdgeInspector(edge);
        return;
      }
      this.store.clearSelection();
    }
    this.renderTemplateInspector();
  }

  buildNodeToggle(labelText, checked, hint, onChange) {
    const wrap = el('label', 'field-check');
    wrap.title = hint;
    const input = el('input');
    input.type = 'checkbox';
    input.checked = Boolean(checked);
    const text = el('span', '', labelText);
    input.addEventListener('change', () => onChange(input.checked));
    wrap.append(input, text);
    return wrap;
  }

  renderNodeInspector(node) {
    const manifest = this.store.manifestFor(node.type);
    const fragment = document.createDocumentFragment();

    const head = el('div', 'inspector-node-head');
    const icon = el('div', `node-icon ${categoryClass(manifest.category)}`, manifest.icon || '◆');
    icon.style.width = '34px';
    icon.style.height = '34px';
    icon.style.fontSize = '15px';
    const headCopy = el('div');
    headCopy.style.minWidth = '0';
    headCopy.style.flex = '1';
    headCopy.appendChild(el('h2', '', node.label || manifest.name || node.type));
    const type = el('div', 'node-type', node.type);
    headCopy.appendChild(type);
    head.append(icon, headCopy);
    const duplicate = el('button', 'icon-btn', '⧉');
    duplicate.type = 'button';
    duplicate.dataset.action = 'duplicate-node';
    duplicate.title = '复制节点';
    const remove = el('button', 'icon-btn danger', '×');
    remove.type = 'button';
    remove.dataset.action = 'delete-node';
    remove.title = '删除节点';
    head.append(duplicate, remove);
    fragment.appendChild(head);

    if (manifestMissing(manifest)) {
      fragment.appendChild(
        el('div', 'warn-note', `节点类型「${node.type}」尚未安装。参数会保留，安装对应插件后即可运行。`),
      );
    } else if (manifest.description) {
      fragment.appendChild(el('p', 'inspector-desc', manifest.description));
    }

    const idRow = el('div', 'node-id-row');
    idRow.appendChild(el('span', '', node.id));
    const copy = el('button', 'icon-btn', '复制');
    copy.type = 'button';
    copy.dataset.action = 'copy-id';
    copy.style.fontSize = '9px';
    copy.style.width = 'auto';
    copy.style.padding = '0 5px';
    copy.title = '复制节点 ID';
    idRow.appendChild(copy);
    fragment.appendChild(idRow);

    const nameSection = el('div', 'inspector-section');
    nameSection.appendChild(el('h3', '', '显示名称'));
    const nameField = el('div', 'field');
    const nameInput = el('input');
    nameInput.type = 'text';
    nameInput.value = node.label || '';
    nameInput.placeholder = manifest.name || node.type;
    nameInput.addEventListener('focus', () => this.store.beginEdit());
    nameInput.addEventListener('input', () => {
      node.label = nameInput.value;
      this.store.markDirty();
    });
    nameInput.addEventListener('change', () => {
      this.store.commitEdit();
      this.store.emit('graph');
    });
    nameField.appendChild(nameInput);
    nameSection.appendChild(nameField);
    fragment.appendChild(nameSection);

    const options = el('div', 'inspector-section');
    options.appendChild(el('h3', '', '执行选项'));
    options.appendChild(
      this.buildNodeToggle(
        '节点结果缓存',
        Boolean(node.cache),
        '仅纯节点（文本/条件/合并等）会命中缓存',
        (checked) => this.store.updateNode(node.id, { cache: checked }, { history: true }),
      ),
    );
    options.appendChild(
      this.buildNodeToggle(
        '静音（Mute）',
        Boolean(node.muted),
        '保留连线，但运行时跳过该节点',
        (checked) =>
          this.store.updateNode(
            node.id,
            { muted: checked, bypassed: checked ? false : node.bypassed },
            { history: true },
          ),
      ),
    );
    options.appendChild(
      this.buildNodeToggle(
        '旁路（Bypass）',
        Boolean(node.bypassed),
        '输入直接传给输出，适合 A/B 对比',
        (checked) =>
          this.store.updateNode(
            node.id,
            { bypassed: checked, muted: checked ? false : node.muted },
            { history: true },
          ),
      ),
    );
    if (this.options.onRunToNode) {
      options.appendChild(
        button('仅运行到此节点', 'btn small subtle', () =>
          this.options.onRunToNode(node.id),
        ),
      );
    }
    fragment.appendChild(options);

    const paramsSection = el('div', 'inspector-section');
    paramsSection.appendChild(el('h3', '', '参数'));
    const form = el('div');
    const skip = new Set();
    if (node.type === 'detector') skip.add('target');
    if (node.type === 'funnel') skip.add('entries');
    this.buildSchemaForm(form, node, manifest, skip);
    if (node.type === 'detector') {
      form.appendChild(this.buildDetectorTargetControl(node));
    }
    if (node.type === 'funnel') {
      form.appendChild(this.buildFunnelEntriesControl(node));
    }
    if (node.type === 'agent_model' || node.type === 'intent') {
      const keyRow = el('div', 'settings-actions');
      keyRow.appendChild(
        button('配置模型密钥', 'btn small subtle', () => this.options.onOpenSettings?.('providers')),
      );
      form.appendChild(keyRow);
    }
    if (node.type === 'agent_model') {
      form.appendChild(
        el(
          'div',
          'field-desc',
          '把文件节点的「文件引用」连到模型节点的「文件」端口：文本会内联进提示词，图片会按多模态图片发送。',
        ),
      );
    }
    if (node.type === 'file_upload') {
      form.appendChild(this.buildFileUploadControl(node));
    }
    if (node.type === 'file_output') {
      const outputRow = el('div', 'settings-actions');
      outputRow.appendChild(
        button('查看输出文件', 'btn small subtle', () => this.options.onOpenSettings?.('storage')),
      );
      form.appendChild(outputRow);
    }
    if (node.type === 'file_upload' || node.type === 'file_output') {
      try {
        const images = collectImagePreviews(this.store.activeRun()?.nodeOutputs?.[node.id]);
        if (images.length) {
          const gallery = el('div', 'image-gallery');
          for (const image of images) gallery.appendChild(imageThumbSrc(image.src, image.caption));
          form.appendChild(gallery);
        }
      } catch (error) {
        console.warn('图片预览失败', error);
      }
    }
    paramsSection.appendChild(form);
    fragment.appendChild(paramsSection);

    const runtimeSection = el('div', 'inspector-section');
    runtimeSection.dataset.role = 'node-runtime';
    this.renderNodeRuntime(runtimeSection, node);
    fragment.appendChild(runtimeSection);

    const deleteButton = el('button', 'danger-btn', '删除节点');
    deleteButton.type = 'button';
    deleteButton.dataset.action = 'delete-node';
    fragment.appendChild(deleteButton);

    this.inspector.replaceChildren(fragment);
  }

  buildSchemaForm(container, node, manifest, skip = new Set()) {
    const schema = manifest.params_schema || {};
    const properties = schema.properties && typeof schema.properties === 'object' ? schema.properties : {};
    const required = new Set(Array.isArray(schema.required) ? schema.required : []);
    const entries = Object.entries(properties).filter(([key]) => !skip.has(key));
    if (!entries.length) {
      container.appendChild(el('div', 'empty-note', '这个节点没有可配置的参数。'));
      return;
    }
    for (const [key, spec] of entries) {
      const field = el('div', 'field');
      const labelRow = el('label');
      const labelText = el('span', '', spec.title || key);
      if (required.has(key)) labelText.appendChild(el('span', 'req', '*'));
      labelRow.appendChild(labelText);
      const exposed = Array.isArray(node.param_ports) && node.param_ports.includes(key);
      const portToggle = el('button', 'param-port-toggle', exposed ? '⇤' : '⇥');
      portToggle.type = 'button';
      portToggle.title = exposed ? '取消参数输入端口' : '把该参数转为输入端口';
      portToggle.dataset.param = key;
      portToggle.addEventListener('click', (event) => {
        event.preventDefault();
        const current = new Set(Array.isArray(node.param_ports) ? node.param_ports : []);
        if (current.has(key)) current.delete(key);
        else current.add(key);
        this.store.updateNode(node.id, { param_ports: [...current] }, { history: true });
      });
      labelRow.appendChild(portToggle);
      field.appendChild(labelRow);

      const control = this.createControl(node, key, spec, required.has(key));
      field.appendChild(control.element);
      if (spec.description) field.appendChild(el('div', 'field-desc', spec.description));
      if (control.error) field.appendChild(control.error);
      container.appendChild(field);
    }
  }

  buildFunnelEntriesControl(node) {
    const wrap = el('div', 'funnel-editor');
    const entries = funnelEntries(node);
    const run = this.store.activeRun();
    const output = run?.nodeOutputs?.[node.id];
    const runData = Array.isArray(output?.data) ? output.data : [];

    const commit = ({ history = false } = {}) => {
      this.store.updateFunnelEntries(node.id, entries, { history });
    };

    const rebuild = () => {
      wrap.replaceChildren();
      if (node.legacy_ports) {
        wrap.appendChild(
          el(
            'div',
            'warn-note',
            '这个漏斗来自旧版共享端口：数据/字段仍从「旧版」端口进入，会按旧规则运行。重新连到各条目的数据/字段端口后即可使用新的逐条目规则。',
          ),
        );
      }
      wrap.appendChild(
        el(
          'div',
          'field-desc',
          '每个漏斗条目对应左侧一对外部端口：数据端口接收原始数据，字段端口接收上游字段。用户填写会覆盖上游同名字段；空值不会输出。',
        ),
      );

      entries.forEach((entry, index) => {
        const card = el('div', 'funnel-edit-entry');
        const head = el('div', 'funnel-edit-head');
        head.appendChild(el('span', 'funnel-edit-title', `条目 ${index + 1}`));

        const edge = this.store.state.edges.find(
          (item) => item.target === node.id && item.target_port === `entry${index + 1}_data`,
        );
        const source = edge ? this.store.nodeById(edge.source) : null;
        const latest = runData[index];
        const sourceText = source ? `上游：${source.label || source.id}` : '上游数据端口未连接';
        const latestText = latest !== undefined
          ? `最近：${truncate(typeof latest === 'string' ? latest : JSON.stringify(latest), 26)}`
          : '';
        head.appendChild(el('span', 'funnel-edit-source', [sourceText, latestText].filter(Boolean).join(' · ')));

        const removeEntry = el('button', 'icon-btn danger', '×');
        removeEntry.type = 'button';
        removeEntry.title = '删除这个漏斗条目';
        removeEntry.addEventListener('click', () => {
          entries.splice(index, 1);
          commit({ history: true });
          rebuild();
        });
        head.appendChild(removeEntry);
        card.appendChild(head);

        const fieldsBox = el('div', 'funnel-edit-fields');
        for (const [fieldKey, fieldValue] of Object.entries(entry.fields || {})) {
          const row = el('div', 'funnel-field-row');
          const keyInput = el('input');
          keyInput.type = 'text';
          keyInput.placeholder = '字段名';
          keyInput.value = fieldKey;
          let currentKey = fieldKey;

          const valueInput = el('input');
          valueInput.type = 'text';
          valueInput.placeholder = '值（数字/布尔/JSON 自动解析）';
          valueInput.value = funnelValueText(fieldValue);

          keyInput.addEventListener('change', () => {
            const nextKey = keyInput.value.trim();
            if (!nextKey) {
              keyInput.value = currentKey;
              return;
            }
            if (nextKey === currentKey) return;
            if (Object.prototype.hasOwnProperty.call(entry.fields, nextKey)) {
              keyInput.value = currentKey;
              this.toast(`字段「${nextKey}」已存在`, 'warning');
              return;
            }
            entry.fields[nextKey] = entry.fields[currentKey];
            delete entry.fields[currentKey];
            currentKey = nextKey;
            commit();
          });

          valueInput.addEventListener('change', () => {
            entry.fields[currentKey] = parseFunnelValue(valueInput.value);
            valueInput.value = funnelValueText(entry.fields[currentKey]);
            commit();
          });

          const removeField = el('button', 'icon-btn danger', '×');
          removeField.type = 'button';
          removeField.title = '删除字段';
          removeField.addEventListener('click', () => {
            delete entry.fields[currentKey];
            commit({ history: true });
            rebuild();
          });

          row.append(keyInput, valueInput, removeField);
          fieldsBox.appendChild(row);
        }

        const addField = button('＋ 添加字段', 'btn small subtle', () => {
          let number = 1;
          let name = '字段';
          while (Object.prototype.hasOwnProperty.call(entry.fields, name)) {
            number += 1;
            name = `字段${number}`;
          }
          entry.fields[name] = '';
          commit({ history: true });
          rebuild();
        });
        card.append(fieldsBox, addField);
        wrap.appendChild(card);
      });

      const addEntry = button('＋ 增加漏斗条目', 'btn small', () => {
        entries.push({ fields: {} });
        commit({ history: true });
        rebuild();
      });
      addEntry.disabled = entries.length >= FUNNEL_LIMIT;
      if (addEntry.disabled) addEntry.title = `最多 ${FUNNEL_LIMIT} 个条目`;
      wrap.appendChild(addEntry);
    };

    rebuild();
    return wrap;
  }

  buildDetectorTargetControl(node) {
    const field = el('div', 'field');
    field.appendChild(el('label', '', '侦测目标（一对一）'));
    const select = el('select');
    const auto = el('option', '', '直接上游节点');
    auto.value = '';
    select.appendChild(auto);
    for (const candidate of this.store.state.nodes || []) {
      if (candidate.id === node.id) continue;
      const option = el('option', '', `${candidate.label || candidate.id} · ${candidate.id}`);
      option.value = candidate.id;
      select.appendChild(option);
    }
    const current = String(node.params?.target || '');
    if (current && ![...select.options].some((option) => option.value === current)) {
      const stale = el('option', '', `已删除 / 未知节点 · ${current}`);
      stale.value = current;
      select.appendChild(stale);
    }
    select.value = current;
    select.addEventListener('change', () => {
      this.store.beginEdit();
      node.params = { ...(node.params || {}), target: select.value };
      this.store.setNodeParams(node.id, node.params);
      this.store.commitEdit();
      this.store.emit('graph');
    });
    field.appendChild(select);
    field.appendChild(
      el('div', 'field-desc', '每个侦测器只检查一个节点，输入端口只允许接一根线；留空时检查与它直接相连的上游节点。'),
    );
    return field;
  }

  buildFileUploadControl(node) {
    const wrap = el('div', 'settings-actions');
    const inputFile = el('input');
    inputFile.type = 'file';
    inputFile.hidden = true;
    const choose = button('选择文件并上传', 'btn small primary', () => inputFile.click());
    const note = el(
      'span',
      'settings-note',
      node.params?.path
        ? `当前：${node.params.path}。把「文件引用」连到模型「文件」端口即可随提示词发送。`
        : '文件会保存到数据目录 uploads/，并把相对路径写入节点参数；上传后可连到模型「文件」端口。',
    );
    inputFile.addEventListener('change', async () => {
      const file = inputFile.files?.[0];
      inputFile.value = '';
      if (!file) return;
      const maxMb = Number(this.store.state.config?.storage?.max_upload_mb) || 25;
      if (file.size > maxMb * 1024 * 1024) {
        this.toast(`文件 ${(file.size / 1024 / 1024).toFixed(1)} MB，超过上传上限 ${maxMb} MB`, 'error');
        return;
      }
      choose.disabled = true;
      choose.textContent = '上传中…';
      try {
        const buffer = new Uint8Array(await file.arrayBuffer());
        let binary = '';
        const chunk = 0x8000;
        for (let i = 0; i < buffer.length; i += chunk) {
          binary += String.fromCharCode(...buffer.subarray(i, i + chunk));
        }
        const response = await api.uploadFile(file.name, btoa(binary));
        const uploaded = response.file;
        node.params = { ...(node.params || {}), path: uploaded.path };
        this.store.setNodeParams(node.id, node.params);
        this.store.markDirty();
        this.store.emit('graph');
        this.toast(`已上传 ${uploaded.name}（${uploaded.size} 字节）`, 'success');
        this.renderInspector();
      } catch (error) {
        this.toast(error.message || '上传失败', 'error');
      } finally {
        choose.disabled = false;
        choose.textContent = '选择文件并上传';
      }
    });
    wrap.append(inputFile, choose, note);
    const path = String(node.params?.path || '');
    if (path) wrap.appendChild(this.buildFilePreview(path));
    return wrap;
  }

  /** 文件卡：先出骨架，再按文件大小/类型决定缩略图或默认应用图标。 */
  buildFilePreview(path) {
    const box = el('div', 'image-preview-box');
    const card = el('div', 'file-card loading');
    const thumb = el('div', 'file-card-thumb');
    const badge = el('span', 'file-card-ext', 'FILE');
    const icon = el('img', 'file-card-icon');
    icon.hidden = true;
    icon.alt = '';
    icon.draggable = false;
    thumb.append(badge, icon);
    const copy = el('div', 'file-card-copy');
    const name = el('div', 'file-card-name', path.split(/[\\/]/).pop() || path);
    const meta = el('div', 'file-card-meta', '读取文件信息…');
    copy.append(name, meta);
    const actions = el('div', 'file-card-actions');
    card.append(thumb, copy, actions);
    box.appendChild(card);

    const open = button('打开', 'btn small subtle', async (event) => {
      event.stopPropagation();
      await openFile();
    });
    open.title = '用系统默认程序打开';

    const openFile = async () => {
      open.disabled = true;
      try {
        await api.openFile(path);
        this.toast('已交给系统默认程序打开', 'success');
      } catch (error) {
        this.toast(error.message || '打开文件失败', 'error');
      } finally {
        open.disabled = false;
      }
    };
    card.title = '点击用系统默认程序打开';
    card.addEventListener('click', (event) => {
      if (event.target.closest('button, a')) return;
      if (card.classList.contains('missing') || card.classList.contains('loading')) return;
      openFile();
    });

    api.fileInfo(path).then((info) => {
      card.classList.remove('loading');
      badge.textContent = (info.suffix || '.file').replace('.', '').slice(0, 5).toUpperCase() || 'FILE';
      const appName = String(info.default_app || '').trim();
      meta.textContent = `${formatBytes(info.size)} · ${info.mime || '未知类型'}${appName ? ` · ${appName}` : ' · 未关联默认应用'}`;
      name.textContent = info.name || name.textContent;
      const limit = Number(info.preview_limit) || 50 * 1024 * 1024;
      const canThumb = info.is_image && info.is_previewable && info.size <= limit;
      if (canThumb) {
        card.classList.add('has-thumb');
        thumb.replaceChildren(imageThumb(info.relative_path || path, info.name || name.textContent, { tiny: true }));
      } else if (info.icon_url) {
        // 普通文件显示默认应用图标；读取失败时保留扩展名徽标。
        icon.src = info.icon_url;
        icon.alt = appName || '默认应用图标';
        icon.hidden = false;
        badge.hidden = true;
        icon.addEventListener('error', () => {
          icon.hidden = true;
          badge.hidden = false;
        }, { once: true });
      }
      if (appName) open.title = `用 ${appName} 打开`;
      actions.appendChild(open);
    }).catch((error) => {
      card.classList.remove('loading');
      card.classList.add('missing');
      badge.textContent = '?';
      meta.textContent = error.message || '文件不存在或无法读取';
      actions.appendChild(open);
    });
    return box;
  }

  createControl(node, key, spec, isRequired) {
    const type = spec.type || 'string';
    const value = node.params?.[key] ?? spec.default ?? '';
    const error = el('div', 'field-error');
    error.classList.add('hidden');
    const setValue = (next, { commit = false } = {}) => {
      node.params = { ...(node.params || {}), [key]: next };
      this.store.setNodeParams(node.id, node.params);
      this.store.markDirty();
      if (commit) this.store.commitEdit();
    };

    if (type === 'boolean') {
      const wrap = el('label', 'field-check');
      const input = el('input');
      input.type = 'checkbox';
      input.checked = Boolean(value);
      const text = el('span', '', value ? '开启' : '关闭');
      input.addEventListener('focus', () => this.store.beginEdit());
      input.addEventListener('change', () => {
        if (!this.store.editingSnapshot) this.store.beginEdit();
        text.textContent = input.checked ? '开启' : '关闭';
        setValue(input.checked, { commit: true });
        this.store.emit('graph');
      });
      wrap.append(input, text);
      return { element: wrap };
    }

    if (Array.isArray(spec.enum) && spec.enum.length) {
      const select = el('select');
      for (const option of spec.enum) {
        const nodeOption = el('option', '', String(option));
        nodeOption.value = String(option);
        select.appendChild(nodeOption);
      }
      if (value !== undefined && value !== null) {
        select.value = String(value);
      }
      select.addEventListener('change', () => {
        this.store.beginEdit();
        setValue(select.value, { commit: true });
        this.store.emit('graph');
      });
      return { element: select };
    }

    const isJson = type === 'object' || type === 'array';
    const isLongText =
      type === 'string' &&
      (spec.format === 'textarea' ||
        ['body', 'headers', 'payload', 'message', 'json', 'description', 'expression'].includes(key));
    if (isLongText) {
      const textarea = el('textarea');
      textarea.rows = key === 'headers' || key === 'body' ? 4 : 3;
      textarea.value = String(value ?? '');
      textarea.spellcheck = false;
      textarea.addEventListener('focus', () => this.store.beginEdit());
      textarea.addEventListener('input', () => setValue(textarea.value));
      textarea.addEventListener('change', () => {
        this.store.commitEdit();
        this.store.emit('graph');
      });
      return { element: textarea };
    }
    if (isJson) {
      const textarea = el('textarea');
      textarea.rows = 4;
      textarea.spellcheck = false;
      textarea.value = JSON.stringify(value ?? (type === 'array' ? [] : {}), null, 2);
      textarea.addEventListener('focus', () => this.store.beginEdit());
      textarea.addEventListener('input', () => {
        const result = parseJSON(textarea.value);
        if (result.ok) {
          textarea.classList.remove('invalid');
          error.classList.add('hidden');
          setValue(result.value);
        } else {
          textarea.classList.add('invalid');
          error.textContent = `JSON 不合法：${result.error}`;
          error.classList.remove('hidden');
        }
      });
      textarea.addEventListener('change', () => {
        if (!textarea.classList.contains('invalid')) {
          this.store.commitEdit();
          this.store.emit('graph');
        }
      });
      return { element: textarea, error };
    }
    if (type === 'integer' || type === 'number') {
      const input = el('input');
      input.type = 'number';
      const minimum = spec.minimum !== undefined ? Number(spec.minimum) : null;
      const maximum = spec.maximum !== undefined ? Number(spec.maximum) : null;
      if (minimum !== null) input.min = String(minimum);
      if (maximum !== null) input.max = String(maximum);
      input.step = type === 'integer' ? '1' : 'any';
      input.value = value === null || value === undefined ? '' : String(value);
      input.addEventListener('focus', () => this.store.beginEdit());
      input.addEventListener('input', () => {
        const next = input.value === '' ? null : type === 'integer' ? parseInt(input.value, 10) : parseFloat(input.value);
        if (next === null || Number.isFinite(next)) setValue(next);
      });
      input.addEventListener('change', () => {
        let next = input.value === '' ? null : type === 'integer' ? parseInt(input.value, 10) : parseFloat(input.value);
        if (next !== null && Number.isFinite(next)) {
          if (minimum !== null && next < minimum) next = minimum;
          if (maximum !== null && next > maximum) next = maximum;
          if (type === 'integer') next = Math.round(next);
          input.value = String(next);
          setValue(next);
        } else if (next !== null) {
          // “-”/“1e”等非有限输入不写回参数，恢复当前有效值。
          input.value = value === null || value === undefined ? '' : String(value);
        }
        this.store.commitEdit();
        this.store.emit('graph');
      });
      return { element: input };
    }
    const input = el('input');
    input.type = 'text';
    input.value = String(value ?? '');
    if (isRequired) input.required = true;
    input.addEventListener('focus', () => this.store.beginEdit());
    input.addEventListener('input', () => setValue(input.value));
    input.addEventListener('change', () => {
      this.store.commitEdit();
      this.store.emit('graph');
    });
    return { element: input };
  }

  renderNodeRuntime(container, node) {
    container.replaceChildren();
    container.appendChild(el('h3', '', '本次运行'));
    const run = this.store.activeRun();
    if (!run) {
      container.appendChild(el('div', 'empty-note', '还没有运行。点击顶部“运行”即可。'));
      return;
    }
    const status = run.nodeStates?.[node.id] || 'idle';
    const row = el('div', 'panel-subhead');
    row.appendChild(el('span', '', '状态'));
    row.appendChild(statusPill(status));
    container.appendChild(row);
    if (run.nodeDurations?.[node.id] !== undefined) {
      const duration = el('div', 'node-id-row', `耗时 ${formatDuration(run.nodeDurations[node.id])}`);
      container.appendChild(duration);
    }
    if (run.nodeErrors?.[node.id]) {
      container.appendChild(el('div', 'run-error', run.nodeErrors[node.id]));
    }
    const output = run.nodeOutputs?.[node.id];
    if (output !== undefined) {
      const pre = el('pre', 'output-box');
      pre.textContent = JSON.stringify(output, null, 2)?.slice(0, 6000) || 'null';
      container.appendChild(pre);
      try {
        const images = collectImagePreviews(output);
        if (images.length) {
          const gallery = el('div', 'image-gallery');
          for (const image of images) {
            gallery.appendChild(imageThumbSrc(image.src, image.caption));
          }
          container.appendChild(gallery);
        }
      } catch (error) {
        console.warn('图片预览失败', error);
      }
    } else {
      container.appendChild(el('div', 'empty-note', '节点完成后在这里显示输出。'));
    }
  }

  updateNodeRuntime() {
    const nodeId = this.store.state.selection.nodeId;
    if (!nodeId) return;
    const container = this.inspector.querySelector('[data-role="node-runtime"]');
    const node = this.store.nodeById(nodeId);
    if (container && node) this.renderNodeRuntime(container, node);
  }

  renderEdgeInspector(edge) {
    const source = this.store.nodeById(edge.source);
    const target = this.store.nodeById(edge.target);
    const fragment = document.createDocumentFragment();
    fragment.appendChild(el('h2', 'inspector-node-head', '连线'));
    fragment.appendChild(
      el('p', 'inspector-desc', `${source?.label || edge.source} → ${target?.label || edge.target}`),
    );
    const info = el('div', 'kv');
    info.append(
      el('span', '', '起点端口'),
      el('span', '', edge.source_port || '默认输出'),
      el('span', '', '终点端口'),
      el('span', '', edge.target_port || '默认输入'),
      el('span', '', '连线 ID'),
      el('span', '', edge.id),
    );
    fragment.appendChild(info);
    const remove = el('button', 'danger-btn', '删除连线');
    remove.type = 'button';
    remove.dataset.action = 'delete-edge';
    remove.style.marginTop = '16px';
    fragment.appendChild(remove);
    this.inspector.replaceChildren(fragment);
  }

  renderTemplateInspector() {
    const { template, nodes, edges } = this.store.state;
    const fragment = document.createDocumentFragment();
    const head = el('div', 'inspector-node-head');
    const mark = el('div', 'node-icon', '▦');
    mark.style.width = '34px';
    mark.style.height = '34px';
    mark.style.fontSize = '15px';
    const headCopy = el('div');
    headCopy.appendChild(el('h2', '', '流程设置'));
    headCopy.appendChild(el('div', 'node-type', template.id || '尚未保存'));
    head.append(mark, headCopy);
    fragment.appendChild(head);
    fragment.appendChild(
      el('p', 'inspector-desc', '选中节点或连线后，这里会变成对应的属性面板。'),
    );

    const stats = el('div', 'kv');
    stats.append(
      el('span', '', '节点'),
      el('span', '', String(nodes.length)),
      el('span', '', '连线'),
      el('span', '', String(edges.length)),
      el('span', '', '来源'),
      el('span', '', template.id ? '已保存模板' : '新流程'),
    );
    fragment.appendChild(stats);

    const nameSection = el('div', 'inspector-section');
    nameSection.style.marginTop = '18px';
    nameSection.appendChild(el('h3', '', '名称'));
    const nameField = el('div', 'field');
    const nameInput = el('input');
    nameInput.type = 'text';
    nameInput.value = template.name || '';
    nameInput.addEventListener('focus', () => this.store.beginEdit());
    nameInput.addEventListener('input', () => this.store.setName(nameInput.value));
    nameInput.addEventListener('change', () => this.store.commitEdit());
    nameField.appendChild(nameInput);
    nameSection.appendChild(nameField);

    const descField = el('div', 'field');
    descField.appendChild(el('label', '', '描述'));
    const desc = el('textarea');
    desc.rows = 3;
    desc.value = template.description || '';
    desc.placeholder = '这个流程是做什么的？';
    desc.addEventListener('focus', () => this.store.beginEdit());
    desc.addEventListener('input', () => this.store.setDescription(desc.value));
    desc.addEventListener('change', () => this.store.commitEdit());
    descField.appendChild(desc);
    nameSection.appendChild(descField);

    const varsField = el('div', 'field');
    varsField.appendChild(el('label', '', '流程变量（JSON）'));
    const vars = el('textarea');
    vars.rows = 4;
    vars.spellcheck = false;
    vars.value = JSON.stringify(template.variables || {}, null, 2);
    vars.style.fontFamily = 'var(--mono)';
    const error = el('div', 'field-error hidden');
    vars.addEventListener('input', () => {
      const result = parseJSON(vars.value || '{}');
      if (result.ok && result.value && typeof result.value === 'object' && !Array.isArray(result.value)) {
        vars.classList.remove('invalid');
        error.classList.add('hidden');
        this.store.setVariables(result.value);
      } else {
        vars.classList.add('invalid');
        error.textContent = result.ok ? '流程变量必须是 JSON 对象' : `JSON 不合法：${result.error}`;
        error.classList.remove('hidden');
      }
    });
    varsField.append(vars, error);
    nameSection.appendChild(varsField);
    nameSection.appendChild(
      el('div', 'field-desc', '变量可在节点参数里用 {{变量名}} 引用；{{env.NAME}} 读取系统环境变量。'),
    );
    fragment.appendChild(nameSection);

    const actions = el('div', 'inspector-section');
    const show = el('button', 'btn subtle', '打开模板库');
    show.type = 'button';
    show.dataset.action = 'show-templates';
    show.style.width = '100%';
    actions.appendChild(show);
    fragment.appendChild(actions);
    this.inspector.replaceChildren(fragment);
  }

  // ------------------------------------------------------------------
  // 运行面板
  // ------------------------------------------------------------------
  renderRunPanel() {
    if (!this.runPanel) return;
    const runs = [...this.store.state.runs.values()].reverse();
    const active = this.store.activeRun();
    const fragment = document.createDocumentFragment();

    const head = el('div', 'panel-subhead');
    head.appendChild(el('h3', '', '运行历史'));
    const refresh = el('button', 'icon-btn', '↻');
    refresh.type = 'button';
    refresh.dataset.refreshRuns = '1';
    refresh.title = '刷新运行列表';
    head.appendChild(refresh);
    fragment.appendChild(head);

    if (!runs.length) {
      fragment.appendChild(el('div', 'empty-note', '还没有运行记录。'));
    } else {
      const list = el('div', 'run-list');
      for (const run of runs) {
        const card = el('div', 'run-card');
        card.dataset.runId = run.run_id;
        if (active?.run_id === run.run_id) card.classList.add('active');
        const row = el('div', 'run-card-head');
        row.appendChild(el('strong', '', run.template_name || '未命名流程'));
        row.appendChild(statusPill(run.status));
        card.appendChild(row);
        const meta = el('div', 'run-card-meta');
        meta.appendChild(el('span', '', formatDateTime(run.started_at || run.created_at)));
        meta.appendChild(el('span', '', formatDuration(run.duration_ms)));
        card.appendChild(meta);
        list.appendChild(card);
      }
      fragment.appendChild(list);
    }

    if (active) {
      const detail = el('div', 'run-detail');
      detail.appendChild(el('h3', '', '当前运行'));
      const kv = el('div', 'kv');
      kv.append(
        el('span', '', 'ID'),
        el('span', '', active.run_id),
        el('span', '', '状态'),
        statusPill(active.status),
        el('span', '', '开始'),
        el('span', '', active.started_at ? formatDateTime(active.started_at) : '—'),
        el('span', '', '耗时'),
        el('span', '', formatDuration(active.duration_ms)),
      );
      detail.appendChild(kv);
      if (active.error) detail.appendChild(el('div', 'run-error', active.error));

      const nodeStates = Object.entries(active.nodeStates || {});
      if (nodeStates.length) {
        const list = el('div', 'node-state-list');
        for (const [nodeId, status] of nodeStates) {
          const row = el('div', 'node-state-row');
          const node = this.store.nodeById(nodeId);
          row.appendChild(el('span', '', node?.label || this.store.manifestFor(node?.type || nodeId).name || nodeId));
          row.appendChild(statusPill(status));
          list.appendChild(row);
        }
        detail.appendChild(list);
      }

      const actions = el('div', 'run-actions');
      if (['queued', 'running', 'cancelling'].includes(active.status)) {
        const cancel = button('取消运行', 'btn danger', () => this.options.onCancelRun?.(active.run_id));
        actions.appendChild(cancel);
      }
      const logs = button('查看日志', 'btn subtle', () => {
        this.store.setUi({ logRun: active.run_id, logCollapsed: false, autoscroll: true });
      });
      actions.appendChild(logs);
      const rerun = button('再运行一次', 'btn subtle', () => this.options.onRerun?.());
      actions.appendChild(rerun);
      detail.appendChild(actions);
      fragment.appendChild(detail);
    }
    this.runPanel.replaceChildren(fragment);
  }

  // ------------------------------------------------------------------
  // 日志
  // ------------------------------------------------------------------
  scheduleLogs() {
    if (this.logTimer) return;
    this.logTimer = setTimeout(() => {
      this.logTimer = null;
      this.renderLogs();
    }, 80);
  }

  currentLogTarget() {
    const ui = this.store.state.ui;
    return ui.logRun || this.store.state.activeRunId || '';
  }

  renderLogs() {
    if (!this.logList) return;
    const ui = this.store.state.ui;
    const target = this.currentLogTarget();
    const logs = this.store.logsFor(target);
    const filtered = logs.filter((item) => ui.logLevel === 'all' || item.level === ui.logLevel);
    const fragment = document.createDocumentFragment();
    const start = Math.max(0, filtered.length - 700);
    for (let index = start; index < filtered.length; index += 1) {
      fragment.appendChild(this.logRow(filtered[index]));
    }
    if (!filtered.length) {
      fragment.appendChild(el('div', 'log-empty', target ? '这次运行还没有日志' : '等待运行日志…'));
    }
    this.logList.replaceChildren(fragment);
    if (this.logCount) this.logCount.textContent = String(filtered.length);
    if (ui.autoscroll) this.logList.scrollTop = this.logList.scrollHeight;
    this.renderRunSelect();
    this.renderRunSummary();
  }

  logRow(item) {
    const row = el('div', `log-row level-${item.level || 'info'}`);
    row.appendChild(el('span', 'l-time', formatTime(item.ts)));
    row.appendChild(el('span', 'l-level', LEVEL_TEXT[item.level] || String(item.level || 'INFO').toUpperCase()));
    const node = item.node_id ? this.store.nodeById(item.node_id) : null;
    const nodeLabel = item.node_id
      ? node?.label || this.store.manifestFor(node?.type || item.node_id).name || item.node_id
      : '流程';
    const nodeCell = el('span', 'l-node', nodeLabel);
    nodeCell.title = item.node_id || '';
    row.appendChild(nodeCell);
    row.appendChild(el('span', 'l-msg', item.message || ''));
    return row;
  }

  renderRunSelect() {
    if (!this.logRun) return;
    const runs = [...this.store.state.runs.values()].reverse();
    const key = runs.map((run) => `${run.run_id}:${run.template_name}`).join('|');
    if (key !== this.runSelectKey) {
      this.runSelectKey = key;
      const current = this.store.state.ui.logRun;
      const fragment = document.createDocumentFragment();
      const all = el('option', '', '当前运行');
      all.value = '';
      fragment.appendChild(all);
      for (const run of runs) {
        const option = el('option', '', `${run.template_name || '流程'} · ${run.run_id.slice(-6)}`);
        option.value = run.run_id;
        fragment.appendChild(option);
      }
      this.logRun.replaceChildren(fragment);
      this.logRun.value = current;
    }
    if (this.logRun.value !== this.store.state.ui.logRun) {
      this.logRun.value = this.store.state.ui.logRun;
    }
  }

  renderRunSummary() {
    if (!this.runSummary) return;
    const run = this.store.activeRun();
    if (!run) {
      this.runSummary.textContent = this.store.state.connection === 'online' ? '' : '后端未连接';
      return;
    }
    const status = STATUS_TEXT[run.status] || run.status;
    this.runSummary.textContent = `${run.template_name || '运行'} · ${status}${run.duration_ms ? ` · ${formatDuration(run.duration_ms)}` : ''}`;
  }

  // ------------------------------------------------------------------
  // 设置与弹窗
  // ------------------------------------------------------------------
  async openSettings(section = 'providers') {
    if (this.options.onOpenSettings) {
      this.options.onOpenSettings(section);
      return;
    }
    let configResponse = null;
    let meta = this.store.state.meta;
    let storage = null;
    try {
      [configResponse, meta] = await Promise.all([api.config(), api.meta()]);
      this.store.setMeta(meta);
      this.store.setConfig(configResponse.config);
    } catch (error) {
      this.toast(error.message || '无法读取配置', 'error');
      return;
    }
    try {
      storage = await api.storage();
    } catch {
      storage = null;
    }
    const config = configResponse.config;
    const storageConfig = {
      auto_cleanup: true,
      retention_days: 7,
      max_log_mb: 10,
      ...(config.storage || {}),
    };
    const form = el('form', 'settings-grid');
    const field = (labelText, control, hint, full = false) => {
      const wrap = el('div', `field${full ? ' settings-full' : ''}`);
      const label = el('label', '', labelText);
      wrap.appendChild(label);
      wrap.appendChild(control);
      if (hint) wrap.appendChild(el('div', 'field-desc', hint));
      return wrap;
    };
    const port = el('input');
    port.type = 'number';
    port.min = '0';
    port.max = '65535';
    port.value = String(config.server.port);
    const portMode = el('select');
    for (const [value, label] of [['fixed', '固定端口（冲突报错）'], ['auto', '自动递增寻找']]) {
      const option = el('option', '', label);
      option.value = value;
      portMode.appendChild(option);
    }
    portMode.value = config.server.port_mode;
    const width = el('input');
    width.type = 'number';
    width.value = String(config.ui.width);
    const height = el('input');
    height.type = 'number';
    height.value = String(config.ui.height);
    const workers = el('input');
    workers.type = 'number';
    workers.min = '1';
    workers.max = '16';
    workers.value = String(config.executor.node_workers);
    const timeout = el('input');
    timeout.type = 'number';
    timeout.min = '1';
    timeout.value = String(config.executor.node_timeout);
    const onError = el('select');
    for (const [value, label] of [['abort', '任一节点失败就中止'], ['continue', '失败节点跳过，其他分支继续']]) {
      const option = el('option', '', label);
      option.value = value;
      onError.appendChild(option);
    }
    onError.value = config.executor.on_error;
    const devMode = el('input');
    devMode.type = 'checkbox';
    devMode.checked = Boolean(config.dev_mode);
    const devWrap = el('label', 'field-check');
    devWrap.append(devMode, el('span', '', '开发模式（监听插件目录并热重载）'));

    form.append(
      field('服务端口', port, '保存后需要重启应用才会生效；0 表示由系统分配。'),
      field('端口模式', portMode),
      field('窗口宽度', width),
      field('窗口高度', height),
      field('节点并发数', workers, '单次运行内部最多同时执行的节点数。'),
      field('节点超时（秒）', timeout),
      field('失败策略', onError),
      field('开发模式', devWrap, '生产使用建议关闭。', true),
    );

    // ---- 数据目录与清理 ------------------------------------------------
    const storageBox = el('div', 'settings-block settings-full');
    storageBox.appendChild(el('h4', '', '数据目录与清理'));
    const dirRow = el('div', 'path-row');
    const pathInput = el('input');
    pathInput.type = 'text';
    pathInput.spellcheck = false;
    pathInput.value = storage?.root || meta?.data_dir || '';
    pathInput.title = pathInput.value;
    const browse = el('button', 'btn subtle', '选择…');
    browse.type = 'button';
    const openDir = el('button', 'btn ghost', '打开');
    openDir.type = 'button';
    dirRow.append(pathInput, browse, openDir);
    storageBox.appendChild(dirRow);
    storageBox.appendChild(
      el(
        'div',
        'field-desc',
        '迁移采用“复制”，旧目录会保留；切换后需要重启应用。模板与节点插件不会被自动清理。',
      ),
    );

    const migrate = el('button', 'btn subtle', '迁移并切换数据目录');
    migrate.type = 'button';
    const migrateNote = el('span', 'storage-note', storage?.custom ? '当前使用自定义目录' : '当前使用默认目录');
    const migrateRow = el('div', 'storage-actions');
    migrateRow.append(migrate, migrateNote);
    storageBox.appendChild(migrateRow);

    const statsHost = el('div', 'storage-stats');
    const renderStats = (data) => {
      if (!data) {
        statsHost.replaceChildren(el('div', 'empty-note', '无法读取存储统计'));
        return;
      }
      const items = [
        ['总计', data.total_bytes],
        ['日志', data.sections?.logs?.bytes],
        ['运行', data.sections?.runs?.bytes],
        ['模板', data.sections?.templates?.bytes],
        ['节点', data.sections?.nodes?.bytes],
        ['磁盘可用', data.disk?.free],
      ];
      statsHost.replaceChildren(
        ...items.map(([label, value]) => {
          const item = el('div', 'stat-item');
          item.appendChild(el('span', 'stat-label', label));
          item.appendChild(el('span', 'stat-value', formatBytes(value)));
          return item;
        }),
      );
    };
    renderStats(storage);
    storageBox.appendChild(statsHost);

    const cleanupOptions = el('div', 'settings-grid');
    const autoCleanup = el('input');
    autoCleanup.type = 'checkbox';
    autoCleanup.checked = Boolean(storageConfig.auto_cleanup);
    const autoWrap = el('label', 'field-check');
    autoWrap.append(autoCleanup, el('span', '', '启用自动清理（启动时与后台定时）'));
    const retention = el('input');
    retention.type = 'number';
    retention.min = '1';
    retention.max = '365';
    retention.value = String(storageConfig.retention_days);
    const maxLogMb = el('input');
    maxLogMb.type = 'number';
    maxLogMb.min = '1';
    maxLogMb.max = '500';
    maxLogMb.value = String(storageConfig.max_log_mb);
    cleanupOptions.append(
      field('自动清理', autoWrap, '', true),
      field('保留天数', retention, '超过天数的运行产物、轮转日志与临时文件会被删除。'),
      field('单个日志上限（MB）', maxLogMb, 'crash.log 超过上限时在启动阶段轮转。'),
    );
    storageBox.appendChild(cleanupOptions);

    const cleanupRow = el('div', 'storage-actions');
    const cleanupButton = el('button', 'btn subtle', '立即清理');
    cleanupButton.type = 'button';
    const cleanupNote = el('span', 'storage-note', '只清理日志/运行产物/临时文件');
    cleanupRow.append(cleanupButton, cleanupNote);
    storageBox.appendChild(cleanupRow);

    cleanupButton.addEventListener('click', async () => {
      cleanupButton.disabled = true;
      cleanupButton.textContent = '清理中…';
      try {
        const response = await api.cleanupStorage(false);
        renderStats(response.storage);
        const result = response.result || {};
        cleanupNote.textContent = `已清理 ${result.removed_files || 0} 个文件，释放 ${formatBytes(result.removed_bytes || 0)}`;
        this.toast('清理完成', 'success');
      } catch (error) {
        cleanupNote.textContent = error.message || '清理失败';
        this.toast(error.message || '清理失败', 'error');
      } finally {
        cleanupButton.disabled = false;
        cleanupButton.textContent = '立即清理';
      }
    });

    browse.addEventListener('click', async () => {
      const bridge = window.pywebview?.api;
      if (!bridge?.choose_directory) {
        this.toast('当前环境不支持目录选择，请直接输入路径', 'warning');
        return;
      }
      try {
        const selected = await bridge.choose_directory();
        if (selected) pathInput.value = selected;
      } catch (error) {
        this.toast(error.message || '选择目录失败', 'error');
      }
    });
    openDir.addEventListener('click', async () => {
      const bridge = window.pywebview?.api;
      if (!bridge?.open_data_dir) {
        this.toast('当前环境不支持直接打开目录', 'warning');
        return;
      }
      try {
        await bridge.open_data_dir();
      } catch (error) {
        this.toast(error.message || '打开目录失败', 'error');
      }
    });
    let migrateArmed = false;
    let armTimer = null;
    migrate.addEventListener('click', async () => {
      const target = pathInput.value.trim();
      if (!target) {
        this.toast('请先填写目标目录', 'warning');
        return;
      }
      if (!migrateArmed) {
        migrateArmed = true;
        migrate.textContent = '再次点击确认迁移';
        migrate.classList.add('btn', 'danger');
        migrate.classList.remove('btn', 'subtle');
        migrateNote.textContent = '旧目录会保留，不会自动删除';
        armTimer = setTimeout(() => {
          migrateArmed = false;
          migrate.textContent = '迁移并切换数据目录';
          migrate.classList.add('btn', 'subtle');
          migrate.classList.remove('btn', 'danger');
        }, 5000);
        return;
      }
      clearTimeout(armTimer);
      migrate.disabled = true;
      migrate.textContent = '迁移中…';
      try {
        const result = await api.migrateStorage(target, true);
        migrateNote.textContent = `已复制 ${result.copied_files || 0} 个文件，重启后生效`;
        this.toast('数据目录已迁移，请重启应用', 'success');
        migrate.textContent = '已迁移，等待重启';
      } catch (error) {
        migrate.disabled = false;
        migrate.textContent = '迁移并切换数据目录';
        migrateNote.textContent = error.message || '迁移失败';
        this.toast(error.message || '迁移失败', 'error');
      }
    });

    form.appendChild(storageBox);

    const info = el('div', 'settings-block settings-full');
    info.style.marginTop = '14px';
    info.appendChild(el('h4', '', '运行信息'));
    const about = el('div', 'about-list');
    const wsLabel = this.store.state.connection === 'online' ? '已连接' : '未连接';
    about.append(
      el('span', '', '版本'),
      el('span', '', `${meta?.title || '流序 FlowOrder'} ${meta?.version || ''}`),
      el('span', '', 'Python'),
      el('span', '', meta?.python || '—'),
      el('span', '', '节点类型'),
      el('span', '', String(meta?.node_count ?? this.store.state.manifests.length)),
      el('span', '', '数据目录'),
      el('span', 'mono', storage?.root || meta?.data_dir || '—'),
      el('span', '', '配置文件'),
      el('span', 'mono', storage?.config_path || configResponse?.config_path || '—'),
      el('span', '', 'WebSocket'),
      el('span', '', wsLabel),
    );
    info.appendChild(about);
    form.appendChild(info);

    const footer = [];
    const reload = button('重载插件', 'btn subtle', () => this.options.onReloadPlugins?.());
    const cancel = button('关闭', 'btn', () => modal.close());
    const save = button('保存设置', 'btn primary', async () => {
      const candidate = JSON.parse(JSON.stringify(config));
      candidate.server.port = Number(port.value) || 0;
      candidate.server.port_mode = portMode.value;
      candidate.ui.width = Number(width.value) || 1440;
      candidate.ui.height = Number(height.value) || 900;
      candidate.executor.node_workers = Number(workers.value) || 2;
      candidate.executor.node_timeout = Number(timeout.value) || 120;
      candidate.executor.on_error = onError.value;
      candidate.dev_mode = devMode.checked;
      candidate.storage = {
        auto_cleanup: autoCleanup.checked,
        retention_days: Number(retention.value) || 7,
        max_log_mb: Number(maxLogMb.value) || 10,
      };
      try {
        const result = await api.saveConfig(candidate);
        this.store.setConfig(result.config);
        this.toast('配置已保存；存储清理策略已生效，其余设置重启后生效', 'success');
        modal.close();
      } catch (error) {
        this.toast(error.message || '保存失败', 'error');
      }
    });
    footer.push(reload, cancel, save);
    const modal = this.showModal({
      title: '设置',
      body: form,
      footer,
      width: 680,
    });
  }

  showNodeGuide(manifest) {
    const body = el('div', 'node-guide');
    const meta = el('div', 'node-guide-meta');
    meta.append(
      el('span', 'node-guide-badge', manifest.category || '其他'),
      el('span', 'node-guide-badge', `v${manifest.version || '1.0.0'}`),
      el('span', 'node-guide-badge', manifest.source === 'user' ? '用户插件' : '内置节点'),
    );
    body.appendChild(meta);
    body.appendChild(el('p', 'node-guide-desc', manifest.description || '这个节点还没有填写描述。'));
    if (manifest.guide && String(manifest.guide).trim()) {
      const guideSection = el('section', 'node-guide-section');
      guideSection.appendChild(el('h3', '', '详细指南'));
      const markdown = el('div', 'guide-markdown');
      markdown.innerHTML = renderMarkdown(String(manifest.guide));
      guideSection.appendChild(markdown);
      body.appendChild(guideSection);
    }
    if (manifestMissing(manifest) || manifest.error) {
      body.appendChild(el('div', 'warn-note', `插件状态：${manifestMissing(manifest) ? '依赖缺失' : '加载失败'}${manifest.error ? `（${manifest.error}）` : ''}`));
    }

    const section = (title) => {
      const block = el('section', 'node-guide-section');
      block.appendChild(el('h3', '', title));
      body.appendChild(block);
      return block;
    };

    const inputs = Array.isArray(manifest.input_ports) ? manifest.input_ports : [];
    const outputs = Array.isArray(manifest.output_ports) ? manifest.output_ports : [];
    const schema = manifest.params_schema || {};
    const properties = schema.properties && typeof schema.properties === 'object' ? schema.properties : {};
    const required = new Set(Array.isArray(schema.required) ? schema.required : []);
    const portLabel = (port) => port.label || port.name || '端口';

    const steps = section('使用步骤');
    const list = el('ol', 'node-guide-steps');
    list.appendChild(el('li', '', inputs.length
      ? `连接上游：把数据接到 ${inputs.map(portLabel).join('、')}。`
      : '这个节点没有输入端口，可以独立运行。'));
    list.appendChild(el('li', '', required.size
      ? `在右侧检查器填写必填参数：${[...required].map((key) => properties[key]?.title || key).join('、')}。`
      : '参数都有默认值，按需在右侧检查器调整。'));
    list.appendChild(el('li', '', outputs.length
      ? `把 ${outputs.map(portLabel).join('、')} 接到下游节点，或直接运行查看结果。`
      : '这个节点没有输出端口，适合作为流程终点。'));
    steps.appendChild(list);

    if (inputs.length || outputs.length) {
      const portsBlock = section('端口');
      const grid = el('div', 'node-guide-ports');
      const column = (title, ports) => {
        const col = el('div', 'node-guide-port-column');
        col.appendChild(el('h4', '', title));
        if (!ports.length) {
          col.appendChild(el('div', 'node-guide-empty', '无'));
          return col;
        }
        for (const port of ports) {
          const row = el('div', 'node-guide-port');
          const name = el('span', 'node-guide-port-name', portLabel(port));
          const type = el('span', 'node-guide-port-type', String(port.type || 'any'));
          const multi = el('span', 'node-guide-port-multi', port.multiple === false ? '单线' : '可多连');
          row.append(name, type, multi);
          if (port.name && port.name !== portLabel(port)) {
            row.title = `${port.label || port.name} · ${port.name}`;
          }
          col.appendChild(row);
        }
        return col;
      };
      grid.append(column('输入', inputs), column('输出', outputs));
      portsBlock.appendChild(grid);
    }

    const entries = Object.entries(properties);
    if (entries.length) {
      const paramsBlock = section('参数');
      const table = el('div', 'node-guide-params');
      for (const [key, spec] of entries) {
        const row = el('div', 'node-guide-param');
        const head = el('div', 'node-guide-param-head');
        head.append(
          el('strong', '', spec.title || key),
          el('code', '', key),
          required.has(key) ? el('span', 'node-guide-required', '必填') : el('span', 'node-guide-optional', '可选'),
        );
        const metaLine = el('div', 'node-guide-param-meta');
        const parts = [String(spec.type || 'any')];
        if (spec.default !== undefined) {
          let value = '';
          try {
            value = typeof spec.default === 'object' ? JSON.stringify(spec.default) : String(spec.default);
          } catch {
            value = String(spec.default);
          }
          parts.push(`默认 ${value === '' ? '空' : truncate(value, 32)}`);
        }
        if (Array.isArray(spec.enum) && spec.enum.length) parts.push(`可选：${spec.enum.join(' / ')}`);
        if (spec.minimum !== undefined || spec.maximum !== undefined) {
          parts.push(`范围 ${spec.minimum ?? '−∞'}–${spec.maximum ?? '∞'}`);
        }
        metaLine.textContent = parts.join(' · ');
        row.append(head, metaLine);
        if (spec.description) row.appendChild(el('div', 'node-guide-param-desc', spec.description));
        table.appendChild(row);
      }
      paramsBlock.appendChild(table);
    }

    body.addEventListener('click', (event) => {
      const link = event.target instanceof Element ? event.target.closest('a[href]') : null;
      if (!link) return;
      const href = link.getAttribute('href') || '';
      if (href.startsWith('#')) {
        event.preventDefault();
        body.querySelector(href)?.scrollIntoView({ block: 'start', behavior: 'smooth' });
        return;
      }
      if (/^https?:\/\//i.test(href)) {
        event.preventDefault();
        api.openUrl(href).catch((error) => this.toast(error.message || '打开链接失败', 'error'));
        return;
      }
      if (href.startsWith('mailto:')) {
        event.preventDefault();
        window.location.href = href;
        return;
      }
      event.preventDefault();
      this.toast('指南里的相对链接无法直接打开，请使用 http(s) 链接。', 'warning');
    });

    const close = button('关闭', 'btn', () => modal.close());
    const modal = this.showModal({
      title: `${manifest.name || manifest.id} · 使用指南`,
      body,
      footer: [close],
      width: 660,
    });
  }

  showModal({ title, body, footer = [], width = 540, onClose } = {}) {
    this.closeModal();
    const backdrop = el('div', 'modal-backdrop');
    const modal = el('div', 'modal');
    modal.style.width = `min(${width}px, 100%)`;
    const head = el('div', 'modal-head');
    head.appendChild(el('h2', '', title));
    const closeButton = el('button', 'icon-btn', '×');
    closeButton.type = 'button';
    closeButton.addEventListener('click', () => close());
    head.appendChild(closeButton);
    const bodyElement = el('div', 'modal-body');
    if (body instanceof Node) bodyElement.appendChild(body);
    else bodyElement.textContent = String(body || '');
    const footElement = el('div', 'modal-foot');
    for (const item of footer) footElement.appendChild(item);
    modal.append(head, bodyElement, footElement);
    backdrop.appendChild(modal);
    this.modalRoot.appendChild(backdrop);

    const onKey = (event) => {
      if (event.key === 'Escape') close();
    };
    const close = () => {
      document.removeEventListener('keydown', onKey);
      if (backdrop.parentNode) backdrop.remove();
      onClose?.();
    };
    backdrop.addEventListener('click', (event) => {
      if (event.target === backdrop) close();
    });
    document.addEventListener('keydown', onKey);
    requestAnimationFrame(() => {
      const focusable = modal.querySelector('input, textarea, select, button');
      focusable?.focus({ preventScroll: true });
    });
    return { close, element: modal, body: bodyElement, footer: footElement };
  }

  closeModal() {
    this.modalRoot.replaceChildren();
  }

  confirm(title, message, { confirmText = '确定', cancelText = '取消', danger = false } = {}) {
    return new Promise((resolve) => {
      let settled = false;
      const finish = (value) => {
        if (settled) return;
        settled = true;
        modal.close();
        resolve(value);
      };
      const cancel = button(cancelText, 'btn', () => finish(false));
      const ok = button(confirmText, danger ? 'btn danger' : 'btn primary', () => finish(true));
      const modal = this.showModal({
        title,
        body: el('p', 'modal-note', message),
        footer: [cancel, ok],
        width: 420,
        onClose: () => {
          if (!settled) {
            settled = true;
            resolve(false);
          }
        },
      });
    });
  }

  toast(message, type = 'info', timeout = 3200) {
    if (!this.toastContainer) return;
    const node = el('div', `toast ${type}`, message);
    this.toastContainer.appendChild(node);
    while (this.toastContainer.children.length > 4) {
      this.toastContainer.firstElementChild?.remove();
    }
    setTimeout(() => {
      node.style.opacity = '0';
      node.style.transition = 'opacity .18s';
      setTimeout(() => node.remove(), 220);
    }, timeout);
  }
}
