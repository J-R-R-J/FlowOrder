/* 前端状态中心：模板、画布图、选择、撤销/重做、运行与日志。 */

import {
  autoLayout,
  clampNumericParams,
  clone,
  defaultParams,
  funnelEntriesJson,
  normalizeTemplate,
  portList,
  portTypeCompatible,
  uid,
  wouldCreateCycle,
} from './model.js';

const HISTORY_LIMIT = 50;
const LOG_LIMIT = 1000;
const RUN_LIMIT = 30;

export class Store {
  constructor() {
    this.state = {
      meta: null,
      config: null,
      connection: 'connecting',
      manifests: [],
      manifestById: new Map(),
      plugins: [],
      runtime: null,
      templates: [],
      template: { id: null, name: '未命名流程', description: '', variables: {} },
      nodes: [],
      edges: [],
      groups: [],
      selection: { nodeId: null, edgeId: null, nodeIds: [], groupId: null },
      view: { x: 80, y: 60, zoom: 1 },
      dirty: false,
      runs: new Map(),
      runLogs: new Map(),
      activeRunId: null,
      logs: [],
      ui: {
        leftTab: 'nodes',
        rightTab: 'inspect',
        logLevel: 'all',
        logRun: '',
        autoscroll: true,
        logCollapsed: false,
      },
    };
    this.listeners = new Map();
    this.undoStack = [];
    this.redoStack = [];
    this.editingSnapshot = null;
  }

  on(event, callback) {
    if (!this.listeners.has(event)) this.listeners.set(event, new Set());
    this.listeners.get(event).add(callback);
    return () => this.listeners.get(event)?.delete(callback);
  }

  emit(event, payload) {
    const callbacks = this.listeners.get(event);
    if (!callbacks) return;
    for (const callback of [...callbacks]) {
      try {
        callback(payload);
      } catch (error) {
        console.error(`[store:${event}]`, error);
      }
    }
  }

  // ---------------------------------------------------------------
  // 元数据
  // ---------------------------------------------------------------
  setMeta(meta) {
    this.state.meta = meta;
    this.emit('meta', meta);
  }

  setConfig(config) {
    this.state.config = config;
    this.emit('config', config);
  }

  setConnection(status, detail = '') {
    this.state.connection = status;
    this.emit('connection', { status, detail });
  }

  setManifests(manifests) {
    this.state.manifests = Array.isArray(manifests) ? manifests : [];
    const byId = new Map();
    for (const item of this.state.manifests) {
      if (!item) continue;
      if (item.id) byId.set(item.id, item);
      if (item.type && item.type !== item.id) byId.set(item.type, item);
    }
    this.state.manifestById = byId;
    this.emit('manifests', this.state.manifests);
  }

  setPlugins(plugins) {
    this.state.plugins = Array.isArray(plugins) ? plugins : [];
    this.emit('plugins', this.state.plugins);
  }

  setRuntime(runtime) {
    this.state.runtime = runtime && typeof runtime === 'object' ? runtime : null;
    this.emit('runtime', this.state.runtime);
  }

  setTemplates(templates) {
    this.state.templates = Array.isArray(templates) ? templates : [];
    this.emit('templates', this.state.templates);
  }

  manifestFor(type) {
    return (
      this.state.manifestById.get(type) || {
        id: type,
        name: type,
        description: '这个节点类型尚未安装，参数会被完整保留。',
        category: '其他',
        icon: '?',
        input_ports: [{ name: 'input', type: 'any', label: '输入' }],
        output_ports: [{ name: 'output', type: 'any', label: '输出' }],
        params_schema: { type: 'object', properties: {} },
        missing: true,
      }
    );
  }

  // ---------------------------------------------------------------
  // 模板与图
  // ---------------------------------------------------------------
  loadTemplate(raw, { dirty = false } = {}) {
    const template = normalizeTemplate(raw);
    const legacyFunnels = new Set(
      template.edges
        .filter((edge) => edge.target_port === 'data' || edge.target_port === 'fields')
        .map((edge) => edge.target),
    );
    for (const node of template.nodes) {
      if (node.type === 'funnel' && legacyFunnels.has(node.id)) node.legacy_ports = true;
    }
    this.state.template = {
      id: template.id,
      name: template.name,
      description: template.description,
      variables: template.variables,
    };
    for (const node of template.nodes) {
      node.params = clampNumericParams(this.manifestFor(node.type), node.params);
    }
    this.state.nodes = template.nodes;
    this.state.edges = template.edges;
    this.state.groups = template.groups.map((group) => clone(group));
    this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: null };
    this.state.dirty = Boolean(dirty);
    this.state.view = { x: 80, y: 60, zoom: 1 };
    this.undoStack = [];
    this.redoStack = [];
    this.editingSnapshot = null;
    this.emit('template', this.state.template);
    this.emit('graph');
    this.emit('selection');
    this.emit('view');
    this.emit('dirty', this.state.dirty);
    this.emit('history');
    this.emit('run');
  }

  newTemplate() {
    this.loadTemplate(
      {
        schemaVersion: '1.0.0',
        id: null,
        name: '未命名流程',
        description: '',
        variables: {},
        nodes: [],
        edges: [],
      },
      { dirty: false },
    );
  }

  toTemplate() {
    const state = this.state;
    const nodes = state.nodes.map((node) => {
      const item = {
        id: node.id,
        type: node.type,
        params: clone(node.params || {}),
        x: Math.round(node.x),
        y: Math.round(node.y),
      };
      if (node.label) item.label = node.label;
      if (node.muted === true) item.muted = true;
      if (node.bypassed === true) item.bypassed = true;
      if (node.collapsed === true) item.collapsed = true;
      if (node.cache === true) item.cache = true;
      if (Array.isArray(node.param_ports) && node.param_ports.length) {
        item.param_ports = [...node.param_ports];
      }
      return item;
    });
    const edges = state.edges.map((edge) => ({
      id: edge.id,
      source: edge.source,
      target: edge.target,
      source_port: edge.source_port || '',
      target_port: edge.target_port || '',
    }));
    return {
      schemaVersion: '1.0.0',
      id: state.template.id || undefined,
      name: state.template.name || '未命名流程',
      description: state.template.description || '',
      variables: clone(state.template.variables || {}),
      nodes,
      edges,
      groups: state.groups.map((group) => ({
        id: group.id,
        title: group.title,
        node_ids: [...group.node_ids],
      })),
    };
  }

  setName(name) {
    this.state.template.name = String(name || '未命名流程');
    this.markDirty();
    this.emit('template', this.state.template);
  }

  setDescription(description) {
    this.state.template.description = String(description || '');
    this.markDirty();
    this.emit('template', this.state.template);
  }

  setVariables(variables) {
    this.state.template.variables = variables && typeof variables === 'object' ? variables : {};
    this.markDirty();
    this.emit('template', this.state.template);
  }

  markSaved(meta) {
    if (meta?.id) this.state.template.id = meta.id;
    this.state.dirty = false;
    this.emit('template', this.state.template);
    this.emit('dirty', false);
  }

  markDirty() {
    if (this.state.dirty) return;
    this.state.dirty = true;
    this.emit('dirty', true);
  }

  nodeById(id) {
    return this.state.nodes.find((node) => node.id === id) || null;
  }

  edgeById(id) {
    return this.state.edges.find((edge) => edge.id === id) || null;
  }

  groupById(id) {
    return this.state.groups.find((group) => group.id === id) || null;
  }

  createGroup(title = '分组') {
    const ids = [
      ...new Set(
        (this.state.selection.nodeIds || []).filter((id) => this.nodeById(id)),
      ),
    ];
    if (!ids.length) return null;
    this.pushHistory();
    const members = new Set(ids);
    this.state.groups = this.state.groups
      .map((group) => ({
        ...group,
        node_ids: group.node_ids.filter((id) => !members.has(id)),
      }))
      .filter((group) => group.node_ids.length);
    const group = {
      id: uid('g'),
      title: String(title || '分组').slice(0, 80) || '分组',
      node_ids: ids,
    };
    this.state.groups.push(group);
    this.state.selection = {
      nodeId: null,
      edgeId: null,
      nodeIds: [],
      groupId: group.id,
    };
    this.markDirty();
    this.emit('graph');
    this.emit('selection');
    return group;
  }

  renameGroup(id, title) {
    const group = this.groupById(id);
    if (!group) return;
    const next = String(title || '').trim().slice(0, 80) || '分组';
    if (group.title === next) return;
    this.pushHistory();
    group.title = next;
    this.markDirty();
    this.emit('graph');
  }

  deleteGroup(id) {
    const group = this.groupById(id);
    if (!group) return;
    this.pushHistory();
    this.state.groups = this.state.groups.filter((item) => item.id !== id);
    if (this.state.selection.groupId === id) {
      this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: null };
    }
    this.markDirty();
    this.emit('graph');
    this.emit('selection');
  }

  selectGroup(id) {
    if (!this.groupById(id)) return;
    this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: id };
    this.emit('selection');
  }

  addNode(type, x, y) {
    const manifest = this.manifestFor(type);
    this.pushHistory();
    const node = {
      id: uid('n'),
      type,
      label: manifest.name || type,
      params: defaultParams(manifest),
      x: Math.round(x),
      y: Math.round(y),
    };
    this.state.nodes.push(node);
    this.state.selection = { nodeId: node.id, edgeId: null, nodeIds: [node.id], groupId: null };
    this.markDirty();
    this.emit('graph');
    this.emit('selection');
    return node;
  }

  duplicateNode(id) {
    const source = this.nodeById(id);
    if (!source) return null;
    this.pushHistory();
    const copy = clone(source);
    copy.id = uid('n');
    copy.x = source.x + 36;
    copy.y = source.y + 36;
    copy.label = `${source.label || this.manifestFor(source.type).name} 副本`;
    this.state.nodes.push(copy);
    this.state.selection = { nodeId: copy.id, edgeId: null, nodeIds: [copy.id], groupId: null };
    this.markDirty();
    this.emit('graph');
    this.emit('selection');
    return copy;
  }

  updateNode(id, patch, { history = false } = {}) {
    const node = this.nodeById(id);
    if (!node) return;
    if (history) this.pushHistory();
    Object.assign(node, patch);
    this.markDirty();
    this.emit('graph');
  }

  setNodeParams(id, params) {
    const node = this.nodeById(id);
    if (!node) return;
    node.params = clampNumericParams(this.manifestFor(node.type), params);
    this.markDirty();
  }

  /** 写入漏斗条目，并移除因条目减少而失效的端口连线。 */
  updateFunnelEntries(id, entries, { history = false } = {}) {
    const node = this.nodeById(id);
    if (!node) return;
    if (history) this.pushHistory();
    node.params = { ...(node.params || {}), entries: funnelEntriesJson(entries) };
    const ports = new Set(portList(this.manifestFor(node.type), 'in', node).map((port) => port.name));
    this.state.edges = this.state.edges.filter(
      (edge) => !(edge.target === id && edge.target_port && !ports.has(edge.target_port)),
    );
    this.markDirty();
    this.emit('graph');
  }

  setNodePosition(id, x, y) {
    const node = this.nodeById(id);
    if (!node) return;
    node.x = Math.round(x);
    node.y = Math.round(y);
    this.markDirty();
  }

  deleteSelectedNodes() {
    const ids = Array.isArray(this.state.selection.nodeIds) && this.state.selection.nodeIds.length
      ? [...this.state.selection.nodeIds]
      : this.state.selection.nodeId
        ? [this.state.selection.nodeId]
        : [];
    if (!ids.length) return;
    const removing = new Set(ids);
    this.pushHistory();
    this.state.nodes = this.state.nodes.filter((node) => !removing.has(node.id));
    this.state.edges = this.state.edges.filter(
      (edge) => !removing.has(edge.source) && !removing.has(edge.target),
    );
    this.state.groups = this.state.groups
      .map((group) => ({
        ...group,
        node_ids: group.node_ids.filter((id) => !removing.has(id)),
      }))
      .filter((group) => group.node_ids.length);
    this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: null };
    this.markDirty();
    this.emit('graph');
    this.emit('selection');
  }

  deleteNode(id) {
    if (!this.nodeById(id)) return;
    this.pushHistory();
    this.state.nodes = this.state.nodes.filter((node) => node.id !== id);
    this.state.edges = this.state.edges.filter((edge) => edge.source !== id && edge.target !== id);
    this.state.groups = this.state.groups
      .map((group) => ({
        ...group,
        node_ids: group.node_ids.filter((item) => item !== id),
      }))
      .filter((group) => group.node_ids.length);
    if (this.state.selection.nodeId === id) this.state.selection.nodeId = null;
    this.state.selection.nodeIds = (this.state.selection.nodeIds || []).filter((item) => item !== id);
    this.markDirty();
    this.emit('graph');
    this.emit('selection');
  }

  deleteEdge(id) {
    if (!this.edgeById(id)) return;
    this.pushHistory();
    this.state.edges = this.state.edges.filter((edge) => edge.id !== id);
    if (this.state.selection.edgeId === id) this.state.selection.edgeId = null;
    this.markDirty();
    this.emit('graph');
    this.emit('selection');
  }

  addEdge(source, target, sourcePort = '', targetPort = '') {
    if (!source || !target) return { ok: false, error: '连线的起点或终点无效' };
    if (source === target) return { ok: false, error: '节点不能连接到自身' };
    if (!this.nodeById(source) || !this.nodeById(target)) {
      return { ok: false, error: '节点不存在' };
    }
    const targetNode = this.nodeById(target);
    const targetPorts = portList(this.manifestFor(targetNode.type), 'in', targetNode);
    const portSpec = targetPorts.find((port) => port.name === targetPort);
    if (portSpec && sourcePort) {
      const sourceNode = this.nodeById(source);
      const sourcePorts = portList(this.manifestFor(sourceNode.type), 'out', sourceNode);
      const sourceSpec = sourcePorts.find((port) => port.name === sourcePort);
      if (sourceSpec && !portTypeCompatible(sourceSpec.type, portSpec.type)) {
        return {
          ok: false,
          error: `端口类型不兼容：${sourceSpec.label || sourceSpec.name}（${sourceSpec.type}）→ ${portSpec.label || portSpec.name}（${portSpec.type}）`,
        };
      }
    }
    if (portSpec && portSpec.multiple === false) {
      const occupied = this.state.edges.some(
        (edge) => edge.target === target && (edge.target_port || '') === portSpec.name,
      );
      if (occupied) {
        return { ok: false, error: `「${portSpec.label}」只能连接一根线` };
      }
    }
    const duplicate = this.state.edges.some(
      (edge) =>
        edge.source === source &&
        edge.target === target &&
        (edge.source_port || '') === (sourcePort || '') &&
        (edge.target_port || '') === (targetPort || ''),
    );
    if (duplicate) return { ok: false, error: '这条连线已存在' };
    if (wouldCreateCycle(this.state.edges, source, target)) {
      return { ok: false, error: '会形成环，已阻止' };
    }
    this.pushHistory();
    const edge = {
      id: uid('e'),
      source,
      target,
      source_port: sourcePort || '',
      target_port: targetPort || '',
    };
    this.state.edges.push(edge);
    this.state.selection = { nodeId: null, edgeId: edge.id, nodeIds: [], groupId: null };
    this.markDirty();
    this.emit('graph');
    this.emit('selection');
    return { ok: true, edge };
  }

  autoLayout() {
    if (!this.state.nodes.length) return;
    this.pushHistory();
    const positions = autoLayout(this.state.nodes, this.state.edges);
    for (const node of this.state.nodes) {
      const position = positions.get(node.id);
      if (position) {
        node.x = position.x;
        node.y = position.y;
      }
    }
    this.markDirty();
    this.emit('graph');
  }

  selectNode(id, { additive = false } = {}) {
    const current = new Set(
      Array.isArray(this.state.selection.nodeIds) ? this.state.selection.nodeIds : [],
    );
    if (additive) {
      if (current.has(id)) current.delete(id);
      else current.add(id);
    } else {
      current.clear();
      current.add(id);
    }
    if (!current.size) {
      this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: null };
      this.emit('selection');
      return;
    }
    const nodeId = current.has(id) ? id : [...current][0];
    this.state.selection = {
      nodeId,
      edgeId: null,
      nodeIds: [...current],
      groupId: null,
    };
    this.emit('selection');
  }

  selectNodes(ids) {
    const valid = [...new Set((ids || []).filter((id) => this.nodeById(id)))];
    this.state.selection = {
      nodeId: valid.length ? valid[valid.length - 1] : null,
      edgeId: null,
      nodeIds: valid,
      groupId: null,
    };
    this.emit('selection');
  }

  selectEdge(id) {
    if (this.state.selection.edgeId === id && !this.state.selection.nodeId) return;
    this.state.selection = { nodeId: null, edgeId: id, nodeIds: [], groupId: null };
    this.emit('selection');
  }

  clearSelection() {
    if (
      !this.state.selection.nodeId &&
      !this.state.selection.edgeId &&
      !this.state.selection.groupId
    ) return;
    this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: null };
    this.emit('selection');
  }

  setView(view) {
    this.state.view = { ...this.state.view, ...view };
    this.emit('view');
  }

  // ---------------------------------------------------------------
  // 撤销 / 重做
  // ---------------------------------------------------------------
  snapshot() {
    return {
      nodes: clone(this.state.nodes),
      edges: clone(this.state.edges),
      groups: clone(this.state.groups),
      template: clone(this.state.template),
    };
  }

  pushHistory() {
    this.undoStack.push(this.snapshot());
    if (this.undoStack.length > HISTORY_LIMIT) this.undoStack.shift();
    this.redoStack = [];
    this.emit('history');
  }

  beginEdit() {
    this.editingSnapshot = this.snapshot();
  }

  commitEdit() {
    if (!this.editingSnapshot) {
      this.markDirty();
      return;
    }
    this.undoStack.push(this.editingSnapshot);
    if (this.undoStack.length > HISTORY_LIMIT) this.undoStack.shift();
    this.redoStack = [];
    this.editingSnapshot = null;
    this.markDirty();
    this.emit('history');
  }

  applySnapshot(snapshot) {
    this.state.nodes = clone(snapshot.nodes);
    this.state.edges = clone(snapshot.edges);
    this.state.groups = clone(snapshot.groups || []);
    this.state.template = clone(snapshot.template);
    if (this.state.selection.nodeId && !this.nodeById(this.state.selection.nodeId)) {
      this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: null };
    }
    if (this.state.selection.edgeId && !this.edgeById(this.state.selection.edgeId)) {
      this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: null };
    }
    if (this.state.selection.groupId && !this.groupById(this.state.selection.groupId)) {
      this.state.selection = { nodeId: null, edgeId: null, nodeIds: [], groupId: null };
    }
    this.state.dirty = true;
    this.emit('template', this.state.template);
    this.emit('graph');
    this.emit('selection');
    this.emit('dirty', true);
  }

  undo() {
    if (!this.undoStack.length) return;
    const previous = this.undoStack.pop();
    this.redoStack.push(this.snapshot());
    this.applySnapshot(previous);
    this.emit('history');
  }

  redo() {
    if (!this.redoStack.length) return;
    const next = this.redoStack.pop();
    this.undoStack.push(this.snapshot());
    this.applySnapshot(next);
    this.emit('history');
  }

  canUndo() {
    return this.undoStack.length > 0;
  }

  canRedo() {
    return this.redoStack.length > 0;
  }

  // ---------------------------------------------------------------
  // 运行与日志
  // ---------------------------------------------------------------
  ensureRun(runId, patch = {}) {
    let run = this.state.runs.get(runId);
    if (!run) {
      run = {
        run_id: runId,
        template_name: patch.template_name || '未命名流程',
        status: patch.status || 'queued',
        created_at: patch.created_at || new Date().toISOString(),
        nodeStates: {},
        nodeOutputs: {},
        error: null,
        started_at: null,
        finished_at: null,
        duration_ms: null,
        logs: [],
      };
      this.state.runs.set(runId, run);
    }
    Object.assign(run, patch);
    if (patch.node_states) run.nodeStates = { ...run.nodeStates, ...patch.node_states };
    if (this.state.runs.size > RUN_LIMIT) {
      const oldest = [...this.state.runs.keys()].find((id) => id !== this.state.activeRunId);
      if (oldest) {
        this.state.runs.delete(oldest);
        this.state.runLogs.delete(oldest);
      }
    }
    return run;
  }

  startRun(payload) {
    const runId = payload.run_id || payload.run?.run_id;
    const run = this.ensureRun(runId, {
      ...(payload.run || {}),
      status: payload.run?.status || 'queued',
    });
    if (payload.run?.node_states) run.nodeStates = { ...payload.run.node_states };
    else {
      for (const node of this.state.nodes) run.nodeStates[node.id] = 'queued';
    }
    this.state.activeRunId = runId;
    this.state.ui.logRun = '';
    this.addLog({
      run_id: runId,
      node_id: '',
      level: 'info',
      message: `已发起运行：${run.template_name || this.state.template.name}`,
      ts: new Date().toISOString(),
      local: true,
    });
    this.emit('run');
    this.emit('run-history');
    return run;
  }

  applyRunStatus(message) {
    const run = this.ensureRun(message.run_id, {
      status: message.status,
      error: message.error ?? null,
      started_at: message.started_at ?? null,
      finished_at: message.finished_at ?? null,
      duration_ms: message.duration_ms ?? null,
    });
    if (message.node_states) run.nodeStates = { ...run.nodeStates, ...message.node_states };
    this.emit('run');
    this.emit('run-history');
    return run;
  }

  applyNodeStatus(message) {
    const run = this.ensureRun(message.run_id);
    run.nodeStates[message.node_id] = message.status;
    if (message.output !== undefined && message.output !== null) {
      run.nodeOutputs[message.node_id] = message.output;
    }
    if (message.error) run.nodeErrors = { ...(run.nodeErrors || {}), [message.node_id]: message.error };
    run.nodeDurations = { ...(run.nodeDurations || {}), [message.node_id]: message.duration_ms };
    this.emit('run');
    return run;
  }

  mergeRunDetail(detail) {
    if (!detail) return null;
    const run = this.ensureRun(detail.run_id, {
      template_name: detail.template_name,
      status: detail.status,
      error: detail.error,
      started_at: detail.started_at,
      finished_at: detail.finished_at,
      duration_ms: detail.duration_ms,
    });
    run.nodeStates = { ...run.nodeStates, ...(detail.node_states || {}) };
    run.nodeOutputs = { ...run.nodeOutputs, ...(detail.node_outputs || {}) };
    run.result = detail.result;
    if (Array.isArray(detail.logs)) {
      this.state.runLogs.set(detail.run_id, detail.logs.slice(-LOG_LIMIT));
    }
    this.emit('run');
    return run;
  }

  setRuns(list) {
    if (!Array.isArray(list)) return;
    for (const item of list) {
      const run = this.ensureRun(item.run_id, {
        template_name: item.template_name,
        status: item.status,
        error: item.error,
        started_at: item.started_at,
        finished_at: item.finished_at,
        duration_ms: item.duration_ms,
      });
      if (item.node_states) run.nodeStates = { ...run.nodeStates, ...item.node_states };
    }
    this.emit('run-history');
  }

  activeRun() {
    return this.state.activeRunId ? this.state.runs.get(this.state.activeRunId) || null : null;
  }

  setActiveRun(runId) {
    if (!runId) {
      this.state.activeRunId = null;
    } else if (this.state.runs.has(runId)) {
      this.state.activeRunId = runId;
    }
    this.emit('run');
  }

  addLog(entry) {
    const item = {
      run_id: entry.run_id || '',
      node_id: entry.node_id || '',
      level: entry.level || 'info',
      message: String(entry.message ?? ''),
      ts: entry.ts || new Date().toISOString(),
      local: Boolean(entry.local),
    };
    this.state.logs.push(item);
    if (this.state.logs.length > LOG_LIMIT) this.state.logs.splice(0, this.state.logs.length - LOG_LIMIT);
    if (item.run_id) {
      if (!this.state.runLogs.has(item.run_id)) this.state.runLogs.set(item.run_id, []);
      const list = this.state.runLogs.get(item.run_id);
      list.push(item);
      if (list.length > LOG_LIMIT) list.splice(0, list.length - LOG_LIMIT);
    }
    this.emit('log', item);
  }

  logsFor(runId = '') {
    if (runId) return this.state.runLogs.get(runId) || [];
    return this.state.logs;
  }

  clearLogs(runId = '') {
    if (runId) {
      this.state.runLogs.set(runId, []);
      this.state.logs = this.state.logs.filter((item) => item.run_id !== runId);
    } else {
      this.state.logs = [];
      this.state.runLogs.clear();
    }
    this.emit('logs-clear');
  }

  setUi(patch) {
    Object.assign(this.state.ui, patch);
    this.emit('ui', this.state.ui);
  }

  setLeftTab(tab) {
    this.setUi({ leftTab: tab });
  }

  setRightTab(tab) {
    this.setUi({ rightTab: tab });
  }
}
