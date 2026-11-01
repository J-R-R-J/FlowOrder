/* 独立页面：模板库与运行记录。 */

import { formatDateTime, formatDuration, truncate } from './model.js';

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
