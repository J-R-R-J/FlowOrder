/* 画布：节点渲染、拖动、连线、缩放平移、小地图与自动布局。 */

import { clearCardCache, hasCustomCard, mountNodeCard } from './nodecard.js';
import {
  FUNNEL_LIMIT,
  manifestMissing,
  NODE_H,
  NODE_W,
  cardFields,
  catColor,
  categoryClass,
  edgePath,
  funnelEntries,
  nodeHeight,
  nodeSummary,
  portList,
  portPosition,
  truncate,
} from './model.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const SNAP = 8;
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 2.0;
const GRID = 24;

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

export class Canvas {
  constructor(store, { notify } = {}) {
    this.store = store;
    this.notify = notify || (() => {});
    this.wrap = document.getElementById('canvas-wrap');
    this.canvas = document.getElementById('canvas');
    this.world = document.getElementById('world');
    this.grid = document.getElementById('grid');
    this.edgesSvg = document.getElementById('edges');
    this.edgeLayer = document.getElementById('edge-layer');
    this.preview = document.getElementById('connection-preview');
    this.nodesLayer = document.getElementById('nodes-layer');
    this.emptyHint = document.getElementById('empty-hint');
    this.status = document.getElementById('canvas-status');
    this.zoomLabel = document.getElementById('zoom-label');
    this.minimap = document.getElementById('minimap');
    this.minimapCanvas = document.getElementById('minimap-canvas');
    this.nodeEls = new Map();
    this.edgeEls = new Map();
    this.groupEls = new Map();
    this.drag = null;
    this.pan = null;
    this.connection = null;
    this.spacePressed = false;
    this.pendingFit = false;
    this.mini = null;

    this.edgesSvg.setAttribute('width', '20000');
    this.edgesSvg.setAttribute('height', '20000');
    this.bindEvents();
    this.bindToolbar();
    this.store.on('graph', () => {
      this.renderGraph();
      if (this.pendingFit) {
        this.pendingFit = false;
        requestAnimationFrame(() => this.fitView());
      }
    });
    this.store.on('template', () => {
      this.pendingFit = true;
    });
    this.store.on('manifests', () => {
      // 插件热重载后卡片资源可能变化，清缓存并重新挂载。
      clearCardCache();
      this.renderGraph();
    });
    this.store.on('view', () => this.renderView());
    this.store.on('selection', () => this.renderSelection());
    this.store.on('run', () => this.renderRun());
    this.store.on('history', () => this.updateHistoryButtons());
    this.renderGraph();
    this.renderView();
  }

  // ------------------------------------------------------------------
  // 渲染
  // ------------------------------------------------------------------
  renderGraph() {
    const { nodes, edges, groups } = this.store.state;
    this.nodeEls.clear();
    this.edgeEls.clear();
    this.groupEls.clear();
    const nodeFragment = document.createDocumentFragment();
    for (const group of groups || []) {
      const element = this.createGroupElement(group);
      if (!element) continue;
      this.groupEls.set(group.id, element);
      nodeFragment.appendChild(element);
    }
    for (const node of nodes) {
      const element = this.createNodeElement(node);
      this.nodeEls.set(node.id, element);
      nodeFragment.appendChild(element);
    }
    this.nodesLayer.replaceChildren(nodeFragment);

    const edgeFragment = document.createDocumentFragment();
    for (const edge of edges) {
      const element = this.createEdgeElement(edge);
      this.edgeEls.set(edge.id, element);
      edgeFragment.appendChild(element);
    }
    this.edgeLayer.replaceChildren(edgeFragment);

    this.emptyHint.classList.toggle('hidden', nodes.length > 0);
    this.renderSelection();
    this.renderRun();
    this.updateStatus();
    this.drawMinimap();
  }

  // ------------------------------------------------------------------
  // 分组容器
  // ------------------------------------------------------------------
  groupLayout(group) {
    const members = group.node_ids
      .map((id) => this.store.nodeById(id))
      .filter(Boolean);
    if (!members.length) return null;
    const pad = 26;
    const head = 30;
    const minX = Math.min(...members.map((node) => node.x)) - pad;
    const minY = Math.min(...members.map((node) => node.y)) - pad - head;
    const maxX = Math.max(
      ...members.map((node) => node.x + NODE_W + pad),
    );
    const maxY = Math.max(
      ...members.map(
        (node) => node.y + nodeHeight(this.store.manifestFor(node.type), node) + pad,
      ),
    );
    return {
      left: minX,
      top: minY,
      width: Math.max(180, maxX - minX),
      height: Math.max(90, maxY - minY),
      members,
    };
  }

  createGroupElement(group) {
    const layout = this.groupLayout(group);
    if (!layout) return null;
    const element = makeElement('div', 'node-group');
    element.dataset.id = group.id;
    this.positionGroupElement(element, group);
    const head = makeElement('div', 'group-head');
    const title = makeElement('div', 'group-title', group.title || '分组');
    const count = makeElement('span', 'group-count', `${layout.members.length}`);
    const remove = makeElement('button', 'group-remove', '×');
    remove.type = 'button';
    remove.title = '删除分组（保留节点）';
    remove.setAttribute('aria-label', remove.title);
    remove.addEventListener('pointerdown', (event) => event.stopPropagation());
    remove.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      this.store.deleteGroup(group.id);
    });
    head.append(title, count, remove);
    title.addEventListener('dblclick', (event) => {
      event.stopPropagation();
      this.renameGroupInline(title, group);
    });
    element.appendChild(head);
    return element;
  }

  positionGroupElement(element, group) {
    const layout = this.groupLayout(group);
    if (!layout) return;
    element.style.left = `${layout.left}px`;
    element.style.top = `${layout.top}px`;
    element.style.width = `${layout.width}px`;
    element.style.height = `${layout.height}px`;
  }

  onGroupPointerDown(event, group, element) {
    if (event.button !== 0) return;
    if (event.target.closest('.group-remove')) return;
    event.preventDefault();
    event.stopPropagation();
    this.store.selectGroup(group.id);
    const nodes = group.node_ids
      .map((id) => this.store.nodeById(id))
      .filter(Boolean)
      .map((node) => ({ id: node.id, x: node.x, y: node.y }));
    if (!nodes.length) return;
    this.drag = {
      groupId: group.id,
      groupElement: element,
      nodes,
      startClientX: event.clientX,
      startClientY: event.clientY,
      moved: false,
      history: false,
    };
  }

  renameGroupInline(title, group) {
    const input = document.createElement('input');
    input.className = 'group-title-input';
    input.value = group.title || '';
    input.setAttribute('aria-label', '分组名称');
    title.replaceWith(input);
    input.focus();
    input.select();
    let done = false;
    const finish = (commit) => {
      if (done) return;
      done = true;
      const value = input.value.trim();
      input.replaceWith(title);
      if (commit && value) {
        title.textContent = value;
        this.store.renameGroup(group.id, value);
      } else {
        title.textContent = group.title || '分组';
      }
    };
    input.addEventListener('pointerdown', (event) => event.stopPropagation());
    input.addEventListener('keydown', (event) => {
      event.stopPropagation();
      if (event.key === 'Enter') {
        event.preventDefault();
        finish(true);
      } else if (event.key === 'Escape') {
        event.preventDefault();
        finish(false);
      }
    });
    input.addEventListener('blur', () => finish(true));
  }

  createGroupFromSelection() {
    const group = this.store.createGroup();
    if (!group) {
      this.notify('先在画布上选中节点，再创建分组', 'warning');
      return;
    }
    this.notify(`已创建分组「${group.title}」`, 'success');
  }

  createNodeElement(node) {
    const manifest = this.store.manifestFor(node.type);
    const height = nodeHeight(manifest, node);
    const element = makeElement('div', `node ${categoryClass(manifest.category)}`);
    if (manifestMissing(manifest)) element.classList.add('missing');
    if (node.muted) element.classList.add('muted');
    if (node.bypassed) element.classList.add('bypassed');
    if (node.collapsed) element.classList.add('collapsed');
    element.dataset.id = node.id;
    element.dataset.nodeType = node.type;
    element.style.left = `${node.x}px`;
    element.style.top = `${node.y}px`;
    element.style.height = `${height}px`;

    element.appendChild(makeElement('div', 'node-accent'));

    const head = makeElement('div', 'node-head');
    const icon = makeElement('div', 'node-icon', manifest.icon || '◆');
    const copy = makeElement('div', 'node-head-copy');
    const title = makeElement('div', 'node-title', node.label || manifest.name || node.type);
    title.title = node.label || manifest.name || node.type;
    const type = makeElement('div', 'node-type', node.type);
    copy.append(title, type);
    const dot = makeElement('span', 'node-status-dot');
    head.append(icon, copy, dot);
    const flag = node.muted ? 'MUTE' : node.bypassed ? 'BYPASS' : '';
    if (flag) head.append(makeElement('span', `node-flag ${flag.toLowerCase()}`, flag));
    if (node.cache) head.append(makeElement('span', 'node-flag cache', 'CACHE'));
    const collapse = makeElement('button', 'node-collapse', node.collapsed ? '▸' : '▾');
    collapse.type = 'button';
    collapse.title = node.collapsed ? '展开节点' : '折叠节点';
    collapse.setAttribute('aria-label', collapse.title);
    collapse.addEventListener('pointerdown', (event) => event.stopPropagation());
    collapse.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      const current = this.store.nodeById(node.id);
      if (!current) return;
      this.store.updateNode(current.id, { collapsed: !current.collapsed }, { history: true });
    });
    head.append(collapse);
    element.appendChild(head);

    if (hasCustomCard(manifest)) {
      const cardHost = makeElement('div', 'node-custom-card');
      element.appendChild(cardHost);
      mountNodeCard(cardHost, {
        node,
        manifest,
        store: this.store,
        canvas: this,
        notify: this.notify,
      });
    } else {
      const desc = makeElement('div', 'node-desc', truncate(manifest.description || '尚无描述', 72));
      element.appendChild(desc);

      if (manifest.id === 'funnel') {
        element.appendChild(this.buildFunnelBody(node));
      } else {
        const fields = cardFields(manifest, node);
        if (fields.length) {
          const fieldList = makeElement('div', 'node-fields');
          for (const field of fields) {
            const row = makeElement('div', 'node-field');
            const label = makeElement('span', 'node-field-label', field.label);
            const value = makeElement('span', 'node-field-value', field.value);
            value.title = `${field.label}：${field.value}`;
            row.append(label, value);
            fieldList.appendChild(row);
          }
          element.appendChild(fieldList);
        } else {
          const meta = makeElement('div', 'node-meta');
          const chip = makeElement('span', 'node-chip', nodeSummary(manifest, node));
          chip.title = chip.textContent;
          meta.appendChild(chip);
          element.appendChild(meta);
        }
      }
    }

    if (manifestMissing(manifest)) {
      const badge = makeElement('span', 'node-badge', '未安装');
      element.appendChild(badge);
    }

    const inputs = portList(manifest, 'in', node);
    inputs.forEach((port, index) => {
      element.appendChild(this.createPort(node, manifest, port, 'in', index, inputs.length, height));
    });
    const outputs = portList(manifest, 'out', node);
    outputs.forEach((port, index) => {
      element.appendChild(this.createPort(node, manifest, port, 'out', index, outputs.length, height));
    });
    return element;
  }

  buildFunnelBody(node) {
    const entries = funnelEntries(node);
    const body = makeElement('div', 'funnel-body');
    const run = this.store.activeRun();
    const output = run?.nodeOutputs?.[node.id];
    const runData = Array.isArray(output?.data) ? output.data : [];
    const fieldsByEntry = Array.isArray(output?.fields) ? output.fields : [];

    entries.forEach((entry, index) => {
      const edge = this.store.state.edges.find(
        (item) => item.target === node.id && item.target_port === `entry${index + 1}_data`,
      );
      const source = edge ? this.store.nodeById(edge.source) : null;
      const row = makeElement('div', 'funnel-entry');
      const rowHead = makeElement('div', 'funnel-entry-head');
      rowHead.append(
        makeElement('span', 'funnel-entry-index', String(index + 1).padStart(2, '0')),
        makeElement('span', 'funnel-entry-source', source ? source.label || source.id : '未接入数据'),
      );
      row.appendChild(rowHead);

      const boxes = makeElement('div', 'funnel-entry-boxes');
      const dataBox = makeElement('div', 'funnel-box');
      dataBox.appendChild(makeElement('span', 'funnel-box-label', '原始数据'));
      const latest = runData[index];
      const dataText = latest !== undefined
        ? truncate(typeof latest === 'string' ? latest : JSON.stringify(latest), 22)
        : source
          ? '等待运行'
          : '—';
      dataBox.appendChild(makeElement('span', 'funnel-box-value', dataText));

      const fieldBox = makeElement('div', 'funnel-box');
      fieldBox.appendChild(makeElement('span', 'funnel-box-label', '字段'));
      const latestFields = fieldsByEntry[index];
      const keys = latestFields && typeof latestFields === 'object'
        ? Object.keys(latestFields)
        : Object.keys(entry.fields || {});
      fieldBox.appendChild(
        makeElement('span', 'funnel-box-value', keys.length ? keys.join(' · ') : '继承上游'),
      );
      boxes.append(dataBox, fieldBox);
      row.appendChild(boxes);
      body.appendChild(row);
    });

    const add = makeElement('button', 'funnel-add', '＋ 增加条目');
    add.type = 'button';
    add.dataset.funnelAdd = '1';
    add.disabled = entries.length >= FUNNEL_LIMIT;
    if (add.disabled) add.title = `最多 ${FUNNEL_LIMIT} 个条目`;
    body.appendChild(add);
    return body;
  }

  createPort(node, manifest, port, direction, index, count, height = NODE_H) {
    const element = makeElement(
      'div',
      `port port-${direction}`,
    );
    element.dataset.node = node.id;
    element.dataset.port = port.name;
    element.dataset.direction = direction;
    element.dataset.type = port.type;
    element.style.top = `${portPosition(manifest, node, direction, index, count, height) - 6}px`;
    element.title = `${port.label || port.name} · ${port.type}`;
    const label = makeElement('span', 'port-label', port.label || port.name);
    element.appendChild(label);
    return element;
  }

  createEdgeElement(edge) {
    const group = document.createElementNS(SVG_NS, 'g');
    group.classList.add('edge');
    group.dataset.id = edge.id;
    const hit = document.createElementNS(SVG_NS, 'path');
    hit.classList.add('edge-hit');
    const path = document.createElementNS(SVG_NS, 'path');
    path.classList.add('edge-path');
    path.setAttribute('marker-end', 'url(#arrow)');
    const title = document.createElementNS(SVG_NS, 'title');
    const source = this.store.nodeById(edge.source);
    const target = this.store.nodeById(edge.target);
    title.textContent = `${source?.label || edge.source} → ${target?.label || edge.target}`;
    group.append(title, hit, path);
    this.updateEdgeElement(group, edge);
    return group;
  }

  updateEdgeElement(group, edge) {
    const path = this.getEdgePathData(edge);
    group.querySelector('.edge-path').setAttribute('d', path);
    group.querySelector('.edge-hit').setAttribute('d', path);
    group.classList.toggle('selected', this.store.state.selection.edgeId === edge.id);
  }

  getEdgePathData(edge) {
    const source = this.store.nodeById(edge.source);
    const target = this.store.nodeById(edge.target);
    if (!source || !target) return '';
    const sourceManifest = this.store.manifestFor(source.type);
    const targetManifest = this.store.manifestFor(target.type);
    const outputs = portList(sourceManifest, 'out', source);
    const inputs = portList(targetManifest, 'in', target);
    const outIndex = Math.max(0, outputs.findIndex((port) => port.name === edge.source_port));
    const inIndex = Math.max(0, inputs.findIndex((port) => port.name === edge.target_port));
    const x1 = source.x + NODE_W;
    const y1 = source.y + portPosition(
      sourceManifest,
      source,
      'out',
      outIndex,
      Math.max(outputs.length, 1),
      nodeHeight(sourceManifest, source),
    );
    const x2 = target.x;
    const y2 = target.y + portPosition(
      targetManifest,
      target,
      'in',
      inIndex,
      Math.max(inputs.length, 1),
      nodeHeight(targetManifest, target),
    );
    return edgePath(x1, y1, x2, y2);
  }

  renderView() {
    const { x, y, zoom } = this.store.state.view;
    this.world.style.transform = `translate(${x}px, ${y}px) scale(${zoom})`;
    this.grid.style.backgroundSize = `${GRID * zoom}px ${GRID * zoom}px`;
    this.grid.style.backgroundPosition = `${x}px ${y}px`;
    this.zoomLabel.textContent = `${Math.round(zoom * 100)}%`;
    this.drawMinimap();
  }

  renderSelection() {
    const { nodeId, edgeId, nodeIds, groupId } = this.store.state.selection;
    const selected = new Set(Array.isArray(nodeIds) && nodeIds.length ? nodeIds : nodeId ? [nodeId] : []);
    for (const [id, element] of this.nodeEls) {
      element.classList.toggle('selected', selected.has(id));
    }
    for (const [id, element] of this.edgeEls) {
      element.classList.toggle('selected', id === edgeId);
    }
    for (const [id, element] of this.groupEls) {
      element.classList.toggle('selected', id === groupId);
    }
  }

  renderRun() {
    const run = this.store.activeRun();
    for (const [id, element] of this.nodeEls) {
      for (const name of ['queued', 'running', 'success', 'failed', 'skipped', 'cancelled']) {
        element.classList.remove(`status-${name}`);
      }
      const status = run?.nodeStates?.[id];
      if (status) element.classList.add(`status-${status}`);
      const error = run?.nodeErrors?.[id];
      if (error) element.title = error;
    }
    this.updateStatus();
    this.drawMinimap();
  }

  updateStatus() {
    const { nodes, edges, activeRunId } = this.store.state;
    const run = this.store.activeRun();
    if (!nodes.length) {
      this.status.textContent = '就绪';
    } else if (run && run.status && !['success', 'failed', 'cancelled'].includes(run.status)) {
      this.status.textContent = `${nodes.length} 个节点 · 运行${run.status === 'running' ? '中' : '排队'}`;
    } else {
      this.status.textContent = `${nodes.length} 个节点 · ${edges.length} 条连线`;
    }
    this.status.title = activeRunId ? `运行 ${activeRunId}` : '';
  }

  updateHistoryButtons() {
    const undo = document.getElementById('btn-undo');
    const redo = document.getElementById('btn-redo');
    if (undo) undo.disabled = !this.store.canUndo();
    if (redo) redo.disabled = !this.store.canRedo();
  }

  // ------------------------------------------------------------------
  // 交互
  // ------------------------------------------------------------------
  bindEvents() {
    this.nodesLayer.addEventListener('pointerdown', (event) => this.onNodePointerDown(event));
    this.nodesLayer.addEventListener('dblclick', (event) => this.onNodeDoubleClick(event));
    this.edgeLayer.addEventListener('pointerdown', (event) => this.onEdgePointerDown(event));
    this.canvas.addEventListener('pointerdown', (event) => this.onCanvasPointerDown(event));
    this.canvas.addEventListener('dblclick', (event) => this.openPalette(event));
    this.canvas.addEventListener('contextmenu', (event) => event.preventDefault());
    this.canvas.addEventListener(
      'wheel',
      (event) => {
        event.preventDefault();
        this.zoomAt(event.deltaY < 0 ? 1.1 : 1 / 1.1, event.clientX, event.clientY);
      },
      { passive: false },
    );
    window.addEventListener('pointermove', (event) => this.onPointerMove(event));
    window.addEventListener('pointerup', (event) => this.onPointerUp(event));
    window.addEventListener('keydown', (event) => {
      if (event.code === 'Space' && !event.target.closest('input, textarea, select')) {
        this.spacePressed = true;
        this.canvas.style.cursor = 'grab';
        if (event.target === document.body) event.preventDefault();
      }
    });
    window.addEventListener('keyup', (event) => {
      if (event.code === 'Space') {
        this.spacePressed = false;
        this.canvas.style.cursor = '';
      }
      if (event.key === 'Escape') this.cancelConnection();
    });
    this.minimap.addEventListener('pointerdown', (event) => this.onMinimapPointerDown(event));
    const observer = new ResizeObserver(() => this.drawMinimap());
    observer.observe(this.wrap);
  }

  bindToolbar() {
    document.getElementById('btn-export-image')?.addEventListener('click', () => this.exportImage());
    document.getElementById('btn-fit')?.addEventListener('click', () => this.fitView());
    document.getElementById('btn-zoom-in')?.addEventListener('click', () => this.zoomAt(1.15));
    document.getElementById('btn-zoom-out')?.addEventListener('click', () => this.zoomAt(1 / 1.15));
    document.getElementById('zoom-label')?.addEventListener('click', () => {
      const rect = this.wrap.getBoundingClientRect();
      this.zoomAt(1 / this.store.state.view.zoom, rect.left + rect.width / 2, rect.top + rect.height / 2);
    });
    document.getElementById('btn-auto-layout')?.addEventListener('click', () => {
      this.store.autoLayout();
      requestAnimationFrame(() => this.fitView());
    });
    document.getElementById('btn-group')?.addEventListener('click', () =>
      this.createGroupFromSelection(),
    );
    document.getElementById('btn-undo')?.addEventListener('click', () => this.store.undo());
    document.getElementById('btn-redo')?.addEventListener('click', () => this.store.redo());
    this.updateHistoryButtons();
  }

  onNodePointerDown(event) {
    if (event.button !== 0) return;
    const groupElement = event.target.closest('.node-group');
    if (groupElement) {
      const group = this.store.groupById(groupElement.dataset.id);
      if (group) this.onGroupPointerDown(event, group, groupElement);
      return;
    }
    const port = event.target.closest('.port');
    const nodeElement = event.target.closest('.node');
    if (!nodeElement) return;
    event.preventDefault();
    event.stopPropagation();
    const nodeId = nodeElement.dataset.id;
    const node = this.store.nodeById(nodeId);
    if (!node) return;
    const funnelAdd = event.target.closest('[data-funnel-add]');
    if (funnelAdd) {
      event.preventDefault();
      event.stopPropagation();
      this.addFunnelEntry(node);
      return;
    }
    if (port && port.dataset.direction === 'out') {
      this.startConnection(node, port.dataset.port, port);
      return;
    }
    if (port) return;
    if (event.shiftKey || event.ctrlKey || event.metaKey) {
      this.store.selectNode(nodeId, { additive: true });
      return;
    }
    const selectedIds = Array.isArray(this.store.state.selection.nodeIds)
      ? this.store.state.selection.nodeIds
      : [];
    if (!selectedIds.includes(nodeId)) this.store.selectNode(nodeId);
    const ids = selectedIds.includes(nodeId) && selectedIds.length ? selectedIds : [nodeId];
    const nodes = ids
      .map((id) => this.store.nodeById(id))
      .filter(Boolean)
      .map((item) => ({ id: item.id, x: item.x, y: item.y }));
    this.drag = {
      nodeId,
      nodes,
      startClientX: event.clientX,
      startClientY: event.clientY,
      startX: node.x,
      startY: node.y,
      moved: false,
      history: false,
    };
  }

  onNodeDoubleClick(event) {
    const title = event.target.closest('.node-title');
    if (!title) return;
    const element = title.closest('.node');
    const node = element ? this.store.nodeById(element.dataset.id) : null;
    if (!node) return;
    event.preventDefault();
    event.stopPropagation();
    const manifest = this.store.manifestFor(node.type);
    const input = document.createElement('input');
    input.className = 'node-title-input';
    input.value = node.label || '';
    input.placeholder = manifest.name || node.type;
    input.setAttribute('aria-label', '节点名称');
    title.replaceWith(input);
    input.focus();
    input.select();
    let done = false;
    const finish = (commit) => {
      if (done) return;
      done = true;
      const value = input.value.trim();
      input.replaceWith(title);
      const label = commit ? value : node.label || '';
      title.textContent = label || manifest.name || node.type;
      title.title = title.textContent;
      if (commit && value !== (node.label || '')) {
        this.store.updateNode(node.id, { label: value }, { history: true });
      }
    };
    input.addEventListener('pointerdown', (event) => event.stopPropagation());
    input.addEventListener('keydown', (event) => {
      event.stopPropagation();
      if (event.key === 'Enter') {
        event.preventDefault();
        finish(true);
      } else if (event.key === 'Escape') {
        event.preventDefault();
        finish(false);
      }
    });
    input.addEventListener('blur', () => finish(true));
  }

  addFunnelEntry(node) {
    const entries = funnelEntries(node);
    if (entries.length >= FUNNEL_LIMIT) {
      this.notify(`漏斗最多 ${FUNNEL_LIMIT} 个条目`, 'warning');
      return;
    }
    entries.push({ fields: {} });
    this.store.updateFunnelEntries(node.id, entries, { history: true });
    this.store.selectNode(node.id);
  }

  startMarquee(event) {
    const rect = this.canvas.getBoundingClientRect();
    const box = document.createElement('div');
    box.className = 'marquee-box';
    this.canvas.appendChild(box);
    this.marquee = {
      startClientX: event.clientX,
      startClientY: event.clientY,
      offsetX: rect.left,
      offsetY: rect.top,
      box,
    };
    this.updateMarquee(event.clientX, event.clientY);
    this.canvas.style.cursor = 'crosshair';
  }

  updateMarquee(clientX, clientY) {
    if (!this.marquee) return;
    const { startClientX, startClientY, offsetX, offsetY, box } = this.marquee;
    box.style.left = `${Math.min(startClientX, clientX) - offsetX}px`;
    box.style.top = `${Math.min(startClientY, clientY) - offsetY}px`;
    box.style.width = `${Math.abs(clientX - startClientX)}px`;
    box.style.height = `${Math.abs(clientY - startClientY)}px`;
  }

  finishMarquee() {
    if (!this.marquee) return;
    const { startClientX, startClientY, box } = this.marquee;
    box.remove();
    this.canvas.style.cursor = '';
    this.marquee = null;
    const start = this.clientToWorld(startClientX, startClientY);
    const end = this.clientToWorld(this.lastPointerEvent?.clientX ?? startClientX, this.lastPointerEvent?.clientY ?? startClientY);
    const left = Math.min(start.x, end.x);
    const top = Math.min(start.y, end.y);
    const right = Math.max(start.x, end.x);
    const bottom = Math.max(start.y, end.y);
    if (right - left < 4 || bottom - top < 4) {
      this.store.clearSelection();
      return;
    }
    const ids = this.store.state.nodes
      .filter((node) => {
        const height = nodeHeight(this.store.manifestFor(node.type), node);
        return node.x < right && node.x + NODE_W > left && node.y < bottom && node.y + height > top;
      })
      .map((node) => node.id);
    if (ids.length) this.store.selectNodes(ids);
    else this.store.clearSelection();
  }

  onEdgePointerDown(event) {
    const group = event.target.closest('.edge');
    if (!group) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.ctrlKey || event.metaKey) {
      this.store.deleteEdge(group.dataset.id);
      this.notify('已删除连线', 'info');
      return;
    }
    this.store.selectEdge(group.dataset.id);
  }

  onCanvasPointerDown(event) {
    if (event.button !== 0 && event.button !== 1) return;
    if (event.target.closest('.node') || event.target.closest('.edge')) return;
    if (event.target.closest('.node-group')) return;
    if (event.target.closest('.empty-hint, button, a')) return;
    event.preventDefault();
    this.canvas.focus({ preventScroll: true });
    if (event.button === 0 && event.shiftKey) {
      this.startMarquee(event);
      return;
    }
    this.pan = {
      startClientX: event.clientX,
      startClientY: event.clientY,
      startViewX: this.store.state.view.x,
      startViewY: this.store.state.view.y,
      moved: false,
    };
    this.canvas.style.cursor = 'grabbing';
  }

  startConnection(node, sourcePort, portElement) {
    const manifest = this.store.manifestFor(node.type);
    const outputs = portList(manifest, 'out', node);
    const index = Math.max(0, outputs.findIndex((port) => port.name === sourcePort));
    const startX = node.x + NODE_W;
    const startY = node.y + portPosition(
      manifest,
      node,
      'out',
      index,
      Math.max(outputs.length, 1),
      nodeHeight(manifest, node),
    );
    this.connection = {
      source: node.id,
      sourcePort,
      startX,
      startY,
      targetElement: null,
    };
    portElement.classList.add('hover-target');
    this.preview.setAttribute('d', `M ${startX} ${startY} L ${startX} ${startY}`);
  }

  cancelConnection() {
    if (!this.connection) return;
    const target = this.connection.targetElement;
    if (target) target.classList.remove('hover-target');
    this.connection = null;
    this.preview.setAttribute('d', '');
  }

  onPointerMove(event) {
    this.lastPointerEvent = event;
    if (this.marquee) {
      this.updateMarquee(event.clientX, event.clientY);
      return;
    }
    if (this.drag) {
      const dx = (event.clientX - this.drag.startClientX) / this.store.state.view.zoom;
      const dy = (event.clientY - this.drag.startClientY) / this.store.state.view.zoom;
      if (!this.drag.moved && Math.hypot(dx, dy) < 3) return;
      if (!this.drag.history) {
        this.store.pushHistory();
        this.drag.history = true;
      }
      this.drag.moved = true;
      const moving = this.drag.nodes || [];
      const touched = new Set();
      for (const item of moving) {
        const node = this.store.nodeById(item.id);
        if (!node) continue;
        const x = Math.round((item.x + dx) / SNAP) * SNAP;
        const y = Math.round((item.y + dy) / SNAP) * SNAP;
        this.store.setNodePosition(node.id, x, y);
        touched.add(node.id);
        const element = this.nodeEls.get(node.id);
        if (element) {
          element.style.left = `${node.x}px`;
          element.style.top = `${node.y}px`;
          element.classList.add('dragging');
        }
      }
      if (!touched.size) return;
      for (const edge of this.store.state.edges) {
        if (!touched.has(edge.source) && !touched.has(edge.target)) continue;
        const group = this.edgeEls.get(edge.id);
        if (group) this.updateEdgeElement(group, edge);
      }
      if (this.drag.groupId) {
        const group = this.store.groupById(this.drag.groupId);
        const element = this.groupEls.get(this.drag.groupId);
        if (group && element) {
          this.positionGroupElement(element, group);
          element.classList.add('dragging');
        }
      }
      this.drawMinimap();
      return;
    }
    if (this.pan) {
      const dx = event.clientX - this.pan.startClientX;
      const dy = event.clientY - this.pan.startClientY;
      if (!this.pan.moved && Math.hypot(dx, dy) < 3) return;
      this.pan.moved = true;
      this.store.setView({ x: this.pan.startViewX + dx, y: this.pan.startViewY + dy });
      return;
    }
    if (this.connection) {
      const point = this.clientToWorld(event.clientX, event.clientY);
      const hit = document.elementFromPoint(event.clientX, event.clientY);
      const port = hit?.closest?.('.port.port-in');
      const nodeElement = hit?.closest?.('.node');
      let target = null;
      if (port && port.dataset.node !== this.connection.source) {
        target = { port, nodeId: port.dataset.node, portName: port.dataset.port };
      } else if (nodeElement && nodeElement.dataset.id !== this.connection.source) {
        const node = this.store.nodeById(nodeElement.dataset.id);
        if (node) {
          const manifest = this.store.manifestFor(node.type);
          const inputs = portList(manifest, 'in', node);
          if (inputs.length) {
            const targetPort = this.findPortElement(node.id, inputs[0].name, 'in');
            if (targetPort) target = { port: targetPort, nodeId: node.id, portName: inputs[0].name };
          }
        }
      }
      if (this.connection.targetElement && (!target || this.connection.targetElement !== target.port)) {
        this.connection.targetElement.classList.remove('hover-target');
      }
      this.connection.targetElement = target?.port || null;
      if (target) target.port.classList.add('hover-target');

      let endX = point.x;
      let endY = point.y;
      if (target) {
        const targetNode = this.store.nodeById(target.nodeId);
        const manifest = this.store.manifestFor(targetNode.type);
        const inputs = portList(manifest, 'in', targetNode);
        const index = Math.max(0, inputs.findIndex((portItem) => portItem.name === target.portName));
        endX = targetNode.x;
        endY = targetNode.y + portPosition(
          manifest,
          targetNode,
          'in',
          index,
          Math.max(inputs.length, 1),
          nodeHeight(manifest, targetNode),
        );
      }
      const dx = Math.max(30, Math.abs(endX - this.connection.startX) * 0.42);
      this.preview.setAttribute(
        'd',
        `M ${this.connection.startX} ${this.connection.startY} C ${this.connection.startX + dx} ${this.connection.startY}, ${endX - dx} ${endY}, ${endX} ${endY}`,
      );
    }
  }

  onPointerUp(event) {
    if (this.marquee) {
      if (event) this.lastPointerEvent = event;
      this.finishMarquee();
      return;
    }
    if (this.drag) {
      const element = this.nodeEls.get(this.drag.nodeId);
      element?.classList.remove('dragging');
      if (this.drag.groupId) {
        this.groupEls.get(this.drag.groupId)?.classList.remove('dragging');
      }
      if (this.drag.moved) {
        this.store.emit('graph');
        this.store.emit('selection');
      }
      this.drag = null;
    }
    if (this.pan) {
      if (!this.pan.moved) this.store.clearSelection();
      this.pan = null;
      this.canvas.style.cursor = '';
    }
    if (this.connection) {
      const target = this.connection.targetElement;
      const source = this.connection.source;
      const sourcePort = this.connection.sourcePort;
      const targetNodeId = target?.dataset.node;
      const targetPort = target?.dataset.port;
      this.cancelConnection();
      if (target && targetNodeId && targetPort) {
        const result = this.store.addEdge(source, targetNodeId, sourcePort, targetPort);
        if (!result.ok) this.notify(result.error, 'warning');
      }
    }
  }

  findPortElement(nodeId, portName, direction) {
    const node = this.nodeEls.get(nodeId);
    if (!node) return null;
    return node.querySelector(`.port-${direction}[data-port="${CSS.escape(portName)}"]`);
  }

  // ------------------------------------------------------------------
  // 视图操作
  // ------------------------------------------------------------------
  exportImage() {
    const { nodes, edges } = this.store.state;
    if (!nodes.length) {
      this.notify('画布为空，无法导出图片', 'warning');
      return;
    }
    const padding = 48;
    const minX = Math.min(...nodes.map((node) => node.x));
    const minY = Math.min(...nodes.map((node) => node.y));
    const maxX = Math.max(...nodes.map((node) => node.x + NODE_W));
    const maxY = Math.max(
      ...nodes.map((node) => node.y + nodeHeight(this.store.manifestFor(node.type), node)),
    );
    const width = Math.min(4096, Math.max(640, maxX - minX + padding * 2));
    const height = Math.min(4096, Math.max(420, maxY - minY + padding * 2));
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.fillStyle = '#0d1117';
    ctx.fillRect(0, 0, width, height);
    const offsetX = padding - minX;
    const offsetY = padding - minY;
    const portPoint = (node, direction, name) => {
      const manifest = this.store.manifestFor(node.type);
      const ports = portList(manifest, direction === 'out' ? 'out' : 'in', node);
      const index = Math.max(0, ports.findIndex((port) => port.name === name));
      const heightOfNode = nodeHeight(manifest, node);
      const y = node.y + portPosition(
        manifest,
        node,
        direction,
        index,
        Math.max(ports.length, 1),
        heightOfNode,
      );
      return {
        x: direction === 'out' ? node.x + NODE_W : node.x,
        y,
      };
    };
    ctx.lineWidth = 1.5;
    for (const edge of edges) {
      const source = this.store.nodeById(edge.source);
      const target = this.store.nodeById(edge.target);
      if (!source || !target) continue;
      const from = portPoint(source, 'out', edge.source_port);
      const to = portPoint(target, 'in', edge.target_port);
      ctx.strokeStyle = '#3b4350';
      ctx.beginPath();
      ctx.moveTo(from.x + offsetX, from.y + offsetY);
      ctx.bezierCurveTo(
        from.x + offsetX + 70,
        from.y + offsetY,
        to.x + offsetX - 70,
        to.y + offsetY,
        to.x + offsetX,
        to.y + offsetY,
      );
      ctx.stroke();
    }
    for (const node of nodes) {
      const manifest = this.store.manifestFor(node.type);
      const heightOfNode = nodeHeight(manifest, node);
      const x = node.x + offsetX;
      const y = node.y + offsetY;
      ctx.fillStyle = '#161b22';
      ctx.strokeStyle = catColor(manifest.category) || '#30363d';
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.roundRect(x, y, NODE_W, heightOfNode, 10);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = '#e6edf3';
      ctx.font = '600 13px "Segoe UI", "Microsoft YaHei", sans-serif';
      ctx.fillText(truncate(node.label || manifest.name || node.type, 22), x + 14, y + 24);
      ctx.fillStyle = '#8b949e';
      ctx.font = '10px "Cascadia Code", Consolas, monospace';
      ctx.fillText(node.type, x + 14, y + 40);
    }
    const link = document.createElement('a');
    link.download = `floworder-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.png`;
    link.href = canvas.toDataURL('image/png');
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();
    this.notify('已导出画布 PNG', 'success');
  }

  recentNodeIds() {
    try {
      const data = JSON.parse(localStorage.getItem('floworder.recentNodes') || '[]');
      return Array.isArray(data) ? data.filter((item) => typeof item === 'string') : [];
    } catch {
      return [];
    }
  }

  rememberNode(nodeId) {
    const recent = [nodeId, ...this.recentNodeIds().filter((item) => item !== nodeId)].slice(0, 8);
    try {
      localStorage.setItem('floworder.recentNodes', JSON.stringify(recent));
    } catch {
      /* storage may be unavailable */
    }
  }

  openPalette(event) {
    if (event.target.closest('.node, .edge, .port')) return;
    event.preventDefault();
    event.stopPropagation();
    const point = this.clientToWorld(event.clientX, event.clientY);
    this.palettePoint = point;
    if (!this.palette) this.buildPalette();
    this.palette.classList.remove('hidden');
    const width = 360;
    const height = 420;
    this.palette.style.left = `${Math.max(12, Math.min(event.clientX, window.innerWidth - width - 12))}px`;
    this.palette.style.top = `${Math.max(12, Math.min(event.clientY, window.innerHeight - height - 12))}px`;
    this.paletteInput.value = '';
    this.paletteActive = 0;
    this.renderPalette();
    requestAnimationFrame(() => this.paletteInput.focus());
  }

  buildPalette() {
    const palette = document.createElement('div');
    palette.className = 'node-palette';
    palette.addEventListener('pointerdown', (event) => event.stopPropagation());
    const input = document.createElement('input');
    input.className = 'node-palette-input';
    input.type = 'search';
    input.placeholder = '搜索节点，输入名称或 ID…';
    input.setAttribute('aria-label', '搜索节点');
    const list = document.createElement('div');
    list.className = 'node-palette-list';
    list.setAttribute('role', 'listbox');
    const hint = document.createElement('div');
    hint.className = 'node-palette-hint';
    hint.textContent = '↑↓ 选择 · Enter 加入 · Esc 关闭';
    palette.append(input, list, hint);
    document.body.appendChild(palette);
    this.palette = palette;
    this.paletteInput = input;
    this.paletteList = list;
    input.addEventListener('input', () => {
      this.paletteActive = 0;
      this.renderPalette();
    });
    input.addEventListener('keydown', (event) => this.onPaletteKey(event));
    document.addEventListener('pointerdown', (event) => {
      if (!this.palette || this.palette.classList.contains('hidden')) return;
      if (!this.palette.contains(event.target)) this.closePalette();
    });
  }

  closePalette() {
    this.palette?.classList.add('hidden');
  }

  paletteCandidates(term) {
    const normalized = String(term || '').trim().toLowerCase();
    const manifests = (this.store.state.manifests || []).filter(
      (item) => item.loaded !== false && !(Array.isArray(item.missing) && item.missing.length),
    );
    const recent = this.recentNodeIds();
    const rank = new Map(recent.map((id, index) => [id, index]));
    const matched = manifests.filter((item) => {
      if (!normalized) return true;
      return `${item.name} ${item.description || ''} ${item.id} ${item.category || ''}`
        .toLowerCase()
        .includes(normalized);
    });
    matched.sort((a, b) => {
      const ra = rank.has(a.id) ? rank.get(a.id) : 999;
      const rb = rank.has(b.id) ? rank.get(b.id) : 999;
      if (ra !== rb) return ra - rb;
      return String(a.name).localeCompare(String(b.name), 'zh-CN');
    });
    return matched.slice(0, 20);
  }

  renderPalette() {
    if (!this.palette) return;
    const items = this.paletteCandidates(this.paletteInput.value);
    this.paletteItems = items;
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'node-palette-empty';
      empty.textContent = '没有匹配的节点';
      this.paletteList.replaceChildren(empty);
      return;
    }
    this.paletteActive = Math.min(this.paletteActive, items.length - 1);
    const rows = items.map((item, index) => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = `node-palette-item${index === this.paletteActive ? ' active' : ''}`;
      row.dataset.nodeType = item.id;
      const icon = document.createElement('span');
      icon.className = 'node-palette-icon';
      icon.textContent = item.icon || '◆';
      const text = document.createElement('span');
      text.className = 'node-palette-text';
      const name = document.createElement('strong');
      name.textContent = item.name || item.id;
      const meta = document.createElement('small');
      meta.textContent = `${item.category || '其他'} · ${item.id}`;
      text.append(name, meta);
      row.append(icon, text);
      row.addEventListener('click', () => this.addFromPalette(item.id));
      return row;
    });
    this.paletteList.replaceChildren(...rows);
  }

  onPaletteKey(event) {
    if (event.key === 'Escape') {
      event.preventDefault();
      this.closePalette();
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const total = this.paletteItems?.length || 0;
      if (!total) return;
      this.paletteActive =
        (this.paletteActive + (event.key === 'ArrowDown' ? 1 : -1) + total) % total;
      this.renderPalette();
      return;
    }
    if (event.key === 'Enter') {
      event.preventDefault();
      const item = this.paletteItems?.[this.paletteActive];
      if (item) this.addFromPalette(item.id);
    }
  }

  addFromPalette(nodeId) {
    const point = this.palettePoint || this.clientToWorld(
      this.canvas.getBoundingClientRect().left + 200,
      this.canvas.getBoundingClientRect().top + 200,
    );
    this.store.addNode(nodeId, point.x - 118, point.y - 50);
    this.rememberNode(nodeId);
    this.closePalette();
  }

  clientToWorld(clientX, clientY) {    const rect = this.canvas.getBoundingClientRect();
    const { x, y, zoom } = this.store.state.view;
    return {
      x: (clientX - rect.left - x) / zoom,
      y: (clientY - rect.top - y) / zoom,
    };
  }

  zoomAt(factor, clientX, clientY) {
    const rect = this.canvas.getBoundingClientRect();
    const { x, y, zoom } = this.store.state.view;
    const nextZoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom * factor));
    if (Math.abs(nextZoom - zoom) < 0.0001) return;
    const px = (clientX ?? rect.left + rect.width / 2) - rect.left;
    const py = (clientY ?? rect.top + rect.height / 2) - rect.top;
    const worldX = (px - x) / zoom;
    const worldY = (py - y) / zoom;
    this.store.setView({
      zoom: nextZoom,
      x: px - worldX * nextZoom,
      y: py - worldY * nextZoom,
    });
  }

  fitView() {
    const nodes = this.store.state.nodes;
    const rect = this.wrap.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    if (!nodes.length) {
      this.store.setView({ x: Math.max(60, rect.width / 2 - 600), y: 60, zoom: 1 });
      return;
    }
    const padding = 24;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const node of nodes) {
      const height = nodeHeight(this.store.manifestFor(node.type), node);
      minX = Math.min(minX, node.x);
      minY = Math.min(minY, node.y);
      maxX = Math.max(maxX, node.x + NODE_W);
      maxY = Math.max(maxY, node.y + height);
    }
    const width = Math.max(1, maxX - minX);
    const height = Math.max(1, maxY - minY);
    const zoom = Math.min(1, Math.max(MIN_ZOOM, Math.min(
      (rect.width - padding * 2) / width,
      (rect.height - padding * 2) / height,
    )));
    this.store.setView({
      zoom,
      x: (rect.width - width * zoom) / 2 - minX * zoom,
      y: (rect.height - height * zoom) / 2 - minY * zoom,
    });
  }

  centerOn(worldX, worldY) {
    const rect = this.wrap.getBoundingClientRect();
    const { zoom } = this.store.state.view;
    this.store.setView({
      x: rect.width / 2 - worldX * zoom,
      y: rect.height / 2 - worldY * zoom,
    });
  }

  // ------------------------------------------------------------------
  // 小地图
  // ------------------------------------------------------------------
  drawMinimap() {
    if (!this.minimapCanvas) return;
    const ctx = this.minimapCanvas.getContext('2d');
    const width = this.minimapCanvas.width;
    const height = this.minimapCanvas.height;
    const light = document.documentElement.dataset.theme === 'light';
    ctx.clearRect(0, 0, width, height);
    const nodes = this.store.state.nodes;
    if (!nodes.length) {
      ctx.fillStyle = light ? 'rgba(8,8,10,.35)' : 'rgba(252,253,255,.32)';
      ctx.font = '10px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = 'center';
      ctx.fillText('暂无节点', width / 2, height / 2);
      return;
    }
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const node of nodes) {
      const height = nodeHeight(this.store.manifestFor(node.type), node);
      minX = Math.min(minX, node.x);
      minY = Math.min(minY, node.y);
      maxX = Math.max(maxX, node.x + NODE_W);
      maxY = Math.max(maxY, node.y + height);
    }
    const pad = 10;
    const scale = Math.min((width - pad * 2) / Math.max(1, maxX - minX), (height - pad * 2) / Math.max(1, maxY - minY));
    const offsetX = pad + (width - pad * 2 - (maxX - minX) * scale) / 2;
    const offsetY = pad + (height - pad * 2 - (maxY - minY) * scale) / 2;
    this.mini = { minX, minY, scale, offsetX, offsetY };
    const run = this.store.activeRun();
    for (const node of nodes) {
      const x = offsetX + (node.x - minX) * scale;
      const y = offsetY + (node.y - minY) * scale;
      const w = Math.max(3, NODE_W * scale);
      const h = Math.max(2, nodeHeight(this.store.manifestFor(node.type), node) * scale);
      const manifest = this.store.manifestFor(node.type);
      ctx.fillStyle = catColor(manifest.category, light);
      ctx.globalAlpha = 0.75;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(x, y, w, h, 2);
      else ctx.rect(x, y, w, h);
      ctx.fill();
      const status = run?.nodeStates?.[node.id];
      if (status === 'running' || status === 'success' || status === 'failed') {
        ctx.globalAlpha = 1;
        ctx.strokeStyle = status === 'success' ? '#11ff99' : status === 'failed' ? '#ff2047' : '#3b9eff';
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }
    const rect = this.wrap.getBoundingClientRect();
    const { x, y, zoom } = this.store.state.view;
    const viewX = -x / zoom;
    const viewY = -y / zoom;
    const viewW = rect.width / zoom;
    const viewH = rect.height / zoom;
    ctx.strokeStyle = light ? 'rgba(8,8,10,.55)' : 'rgba(255,255,255,.55)';
    ctx.lineWidth = 1.2;
    ctx.strokeRect(
      offsetX + (viewX - minX) * scale,
      offsetY + (viewY - minY) * scale,
      viewW * scale,
      viewH * scale,
    );
    ctx.fillStyle = light ? 'rgba(8,8,10,.05)' : 'rgba(255,255,255,.05)';
    ctx.fillRect(
      offsetX + (viewX - minX) * scale,
      offsetY + (viewY - minY) * scale,
      viewW * scale,
      viewH * scale,
    );
  }

  onMinimapPointerDown(event) {
    if (!this.mini) return;
    event.preventDefault();
    event.stopPropagation();
    const rect = this.minimapCanvas.getBoundingClientRect();
    const mx = ((event.clientX - rect.left) / rect.width) * this.minimapCanvas.width;
    const my = ((event.clientY - rect.top) / rect.height) * this.minimapCanvas.height;
    const worldX = this.mini.minX + (mx - this.mini.offsetX) / this.mini.scale;
    const worldY = this.mini.minY + (my - this.mini.offsetY) / this.mini.scale;
    this.centerOn(worldX, worldY);
  }
}
