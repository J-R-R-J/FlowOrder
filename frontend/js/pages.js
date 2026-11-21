/* 独立页面：节点库、模板库与运行记录。 */

import { CATEGORIES, categoryClass, formatDateTime, formatDuration, manifestMissing, truncate } from './model.js';
import { VirtualNodeGrid } from './virtual.js';

const STATUS_TEXT = {
  queued: '排队',
  running: '运行中',
  cancelling: '取消中',
  success: '成功',
  failed: '失败',
  cancelled: '已取消',
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, className, onClick) {
  const node = el('button', className, text);
  node.type = 'button';
  if (onClick) node.addEventListener('click', (event) => {
    event.stopPropagation();
    onClick(event);
  });
  return node;
}

export class NodeLibraryPage {
  constructor(store, { onAdd, onGuide, onRefresh, notify } = {}) {
    this.store = store;
    this.onAdd = onAdd;
    this.onGuide = onGuide;
    this.onRefresh = onRefresh;
    this.notify = notify || (() => {});
    this.root = document.getElementById('node-library-grid');
    this.search = document.getElementById('node-search');
    this.filterRoot = document.getElementById('node-category-filter');
    this.term = '';
    this.category = '全部';
    this.lastFilterKey = '';
    this.grid = null;
    this.runtimeEl = document.getElementById('node-runtime');
    this.bind();
    this.store.on('manifests', () => this.render());
    this.store.on('runtime', () => this.renderRuntime());
    this.store.on('plugins', () => this.renderRuntime());
    this.renderRuntime();
    this.render();
  }

  renderRuntime() {
    if (!this.runtimeEl) return;
    const runtime = this.store.state.runtime || {};
    const failures = (this.store.state.plugins || []).filter((item) => item.loaded === false);
    const parts = [];
    if (runtime.python) {
      parts.push(`Python ${runtime.python}`);
      parts.push(runtime.frozen ? '打包版' : '源码版');
    }
    if (runtime.abi) parts.push(runtime.abi);
    if (runtime.plugin_libs) parts.push(`依赖目录 ${runtime.plugin_libs}`);
    if (failures.length) parts.push(`${failures.length} 个插件未加载`);
    this.runtimeEl.textContent = parts.join(' · ');
    this.runtimeEl.title = failures.length
      ? failures.map((item) => `${item.id}：${item.error || '加载失败'}`).join('\n')
      : '插件运行时信息';
    this.runtimeEl.classList.toggle('warn', failures.length > 0);
  }

  bind() {
    this.search?.addEventListener('input', () => {
      this.term = this.search.value.trim().toLowerCase();
      this.render();
    });
    this.filterRoot?.addEventListener('click', (event) => {
      const chip = event.target.closest('[data-category]');
      if (!chip) return;
      this.category = chip.dataset.category;
      this.render();
    });
    document.getElementById('btn-refresh-node-library')?.addEventListener('click', () => this.onRefresh?.());
  }

  categories() {
    const manifests = this.store.state.manifests || [];
    const present = new Set(manifests.map((item) => item.category || '其他'));
    return ['全部', ...CATEGORIES.filter((category) => present.has(category))];
  }

  renderFilters(manifests) {
    if (!this.filterRoot) return;
    const categories = this.categories();
    if (this.category !== '全部' && !categories.includes(this.category)) this.category = '全部';
    const chips = categories.map((category) => {
      const count = category === '全部'
        ? manifests.length
        : manifests.filter((item) => (item.category || '其他') === category).length;
      const chip = el('button', `chip${category === this.category ? ' active' : ''}`, `${category} ${count}`);
      chip.type = 'button';
      chip.dataset.category = category;
      return chip;
    });
    this.filterRoot.replaceChildren(...chips);
  }

  render() {
    if (!this.root) return;
    const manifests = this.store.state.manifests || [];
    this.renderFilters(manifests);
    const term = this.term;
    const visible = manifests.filter((item) => {
      const category = item.category || '其他';
      if (this.category !== '全部' && category !== this.category) return false;
      if (!term) return true;
      return `${item.name} ${item.description} ${item.id} ${category}`.toLowerCase().includes(term);
    });
    if (!visible.length) {
      this.grid?.destroy();
      this.grid = null;
      this.root.replaceChildren(el('div', 'empty-state', term ? '没有匹配的节点。' : '还没有可用节点。检查插件目录后重新扫描。'));
      return;
    }
    const order = [...CATEGORIES.filter((category) => category !== '其他'), '其他'];
    const sections = [];
    for (const category of order) {
      const items = visible
        .filter((item) => (item.category || '其他') === category)
        .sort((a, b) => String(a.name).localeCompare(String(b.name), 'zh-CN'));
      if (items.length) sections.push({ category, nodes: items });
    }
    if (!this.grid) {
      this.grid = new VirtualNodeGrid({
        container: this.root,
        scroller: document.getElementById('view-nodes'),
        renderBlock: (item) => this.block(item),
      });
    }
    const filterKey = `${this.category}\\u0000${term}`;
    const resetScroll = filterKey !== this.lastFilterKey;
    this.lastFilterKey = filterKey;
    this.grid.setSections(sections, { resetScroll });
  }

  block(item) {
    if (item.kind === 'header') {
      const head = el('div', 'library-group-head');
      head.append(el('h2', '', item.category), el('span', '', `${item.count} 个节点`));
      const group = el('div', `library-group ${categoryClass(item.category)}`);
      head.style.paddingTop = item.first ? '0px' : '26px';
      group.append(head);
      return group;
    }
    const row = el('div', 'library-row');
    row.style.setProperty('--library-cols', String(item.columns));
    for (const manifest of item.nodes) row.append(this.card(manifest, item.category));
    return row;
  }

  card(manifest, category) {
    const card = el('article', 'library-node');
    card.dataset.nodeType = manifest.id;
    card.tabIndex = 0;
    const head = el('div', 'library-node-head');
    const icon = el('span', 'library-node-icon', manifest.icon || '◆');
    const tag = el('span', 'library-node-cat', category);
    head.append(icon, tag);
    card.appendChild(head);
    card.appendChild(el('h3', '', manifest.name || manifest.id));
    card.appendChild(el('p', '', manifest.description || '尚无描述'));
    const foot = el('div', 'library-node-foot');
    foot.appendChild(el('code', 'library-node-code', manifest.id));
    const actions = el('div', 'library-node-actions');
    const guide = button('使用指南', 'btn small ghost', (event) => {
      event.stopPropagation();
      this.onGuide?.(manifest);
    });
    guide.title = `${manifest.name || manifest.id} 的使用指南`;
    actions.appendChild(guide);
    const missing = manifestMissing(manifest);
    const add = button(missing ? '未安装' : '加入画布', 'btn small subtle', (event) => {
      event.stopPropagation();
      if (missing) return;
      this.onAdd?.(manifest.id);
    });
    add.disabled = missing;
    actions.appendChild(add);
    foot.appendChild(actions);
    card.appendChild(foot);
    if (!missing) {
      card.addEventListener('click', () => this.onAdd?.(manifest.id));
      card.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') this.onAdd?.(manifest.id);
      });
      card.draggable = true;
      card.addEventListener('dragstart', (event) => {
        event.dataTransfer?.setData('text/plain', manifest.id);
        if (event.dataTransfer) event.dataTransfer.effectAllowed = 'copy';
      });
    }
    return card;
  }
}

export class TemplatesPage {
  constructor(store, { onOpen, onDelete, onNew, notify } = {}) {
    this.store = store;
    this.onOpen = onOpen;
    this.onDelete = onDelete;
    this.onNew = onNew;
    this.notify = notify || (() => {});
    this.root = document.getElementById('templates-grid');
    this.search = document.getElementById('template-search');
    this.filterRoot = document.getElementById('template-filter');
    this.filter = 'all';
    this.term = '';
    this.bind();
    this.store.on('templates', () => this.render());
    this.store.on('template', () => this.render());
  }

  bind() {
    this.search?.addEventListener('input', () => {
      this.term = this.search.value.trim().toLowerCase();
      this.render();
    });
    this.filterRoot?.addEventListener('click', (event) => {
      const item = event.target.closest('[data-filter]');
      if (!item) return;
      this.filter = item.dataset.filter;
      for (const node of this.filterRoot.querySelectorAll('[data-filter]')) {
        node.classList.toggle('active', node.dataset.filter === this.filter);
      }
      this.render();
    });
  }

  render() {
    if (!this.root) return;
    const templates = this.store.state.templates.filter((item) => {
      if (this.filter !== 'all' && item.source !== this.filter) return false;
      if (!this.term) return true;
      return `${item.name} ${item.description} ${item.id}`.toLowerCase().includes(this.term);
    });
    const current = this.store.state.template.id;
    if (!templates.length) {
      const empty = el('div', 'empty-state');
      empty.append(
        el('p', '', this.term ? '没有匹配的模板。' : '还没有模板。新建一条 Agent 流程，保存后会出现在这里。'),
        button('新建流程', 'btn primary', () => this.onNew?.()),
      );
      this.root.replaceChildren(empty);
      return;
    }
    this.root.replaceChildren(...templates.map((item) => {
      const tile = el('article', `template-tile${item.id === current ? ' active' : ''}`);
      tile.dataset.templateId = item.id;
      const top = el('div', 'tile-top');
      const icon = el('div', 'tile-icon');
      icon.innerHTML = '<svg class="icon"><use href="#i-template"></use></svg>';
      top.append(icon, el('span', `tile-source ${item.source}`, item.source === 'user' ? '我的模板' : '内置'));
      tile.append(top);
      tile.appendChild(el('h3', '', item.name || item.id));
      tile.appendChild(el('p', '', item.description || '未填写描述'));
      const meta = el('div', 'tile-meta');
      meta.append(
        el('span', '', `${item.node_count ?? 0} 节点`),
        el('span', '', `${item.edge_count ?? 0} 连线`),
        el('span', '', truncate(item.id, 26)),
      );
      tile.appendChild(meta);
      if (item.source === 'user') {
        const actions = el('div', 'tile-actions');
        actions.appendChild(button('删除', 'icon-btn danger', () => this.onDelete?.(item.id)));
        actions.appendChild(button('打开', 'icon-btn', () => this.onOpen?.(item.id)));
        tile.appendChild(actions);
      }
      tile.addEventListener('click', () => this.onOpen?.(item.id));
      return tile;
    }));
  }
}

export class RunsPage {
  constructor(store, { onOpen, onCancel, onRefresh, notify } = {}) {
    this.store = store;
    this.onOpen = onOpen;
    this.onCancel = onCancel;
    this.onRefresh = onRefresh;
    this.notify = notify || (() => {});
    this.root = document.getElementById('runs-table');
    document.getElementById('btn-refresh-runs')?.addEventListener('click', () => this.onRefresh?.());
    this.store.on('run-history', () => this.render());
    this.store.on('run', () => this.render());
  }

  render() {
    if (!this.root) return;
    const runs = [...this.store.state.runs.values()].sort((a, b) => {
      const left = a.started_at || a.created_at || '';
      const right = b.started_at || b.created_at || '';
      return right.localeCompare(left);
    });
    if (!runs.length) {
      this.root.replaceChildren(el('div', 'empty-state', '还没有运行记录。回到工作流，点击右上角「运行」开始第一次执行。'));
      return;
    }
    const table = el('div', 'runs-table');
    const head = el('div', 'run-row run-head');
    head.append(
      el('span', '', 'RUN ID'),
      el('span', '', '流程'),
      el('span', '', '状态'),
      el('span', '', '开始时间'),
      el('span', '', '耗时'),
      el('span', '', '操作'),
    );
    table.appendChild(head);
    for (const run of runs) {
      const row = el('div', 'run-row');
      row.append(
        el('span', 'run-id', run.run_id),
        el('span', 'run-name', run.template_name || '未命名流程'),
        (() => {
          const wrap = el('span');
          wrap.appendChild(el('span', `status-pill ${run.status}`, STATUS_TEXT[run.status] || run.status));
          return wrap;
        })(),
        el('span', 'run-time', formatDateTime(run.started_at || run.created_at)),
        el('span', 'run-duration', formatDuration(run.duration_ms)),
        (() => {
          const actions = el('span', 'run-actions');
          if (['queued', 'running', 'cancelling'].includes(run.status)) {
            actions.appendChild(button('停止', 'link-btn', () => this.onCancel?.(run.run_id)));
          }
          actions.appendChild(button('查看', 'link-btn', () => this.onOpen?.(run.run_id)));
          return actions;
        })(),
      );
      row.addEventListener('click', () => this.onOpen?.(run.run_id));
      table.appendChild(row);
    }
    this.root.replaceChildren(table);
  }
}
