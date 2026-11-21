/* 数据模型与纯函数：节点尺寸、模板规范化、DAG 工具、格式化。 */

export const NODE_W = 248;
export const NODE_H = 168;
export const HEADER_H = 48;
export const CATEGORIES = ['AI 模型', '基础', '逻辑', '文件', '网络', '触发', '数据', '知识', '工具', '其他'];

const CATEGORY_SAFE = new Set(CATEGORIES);

export function categoryClass(category) {
  const safe = CATEGORY_SAFE.has(category) ? category : '其他';
  return `cat-${safe}`;
}

const PORT_ALIASES = {
  text: 'string',
  str: 'string',
  float: 'number',
  int: 'integer',
  bool: 'boolean',
  object: 'dict',
  list: 'array',
  obj: 'dict',
};

/** 端口类型兼容性，与后端 backend/port_types.py 保持一致。 */
export function normalizePortType(type) {
  const text = String(type || 'any').trim().toLowerCase();
  return PORT_ALIASES[text] || text;
}

export function portTypeCompatible(source, target) {
  const src = normalizePortType(source);
  const dst = normalizePortType(target);
  if (src === 'any' || dst === 'any' || src === 'json' || dst === 'json') return true;
  if (src === dst) return true;
  if ((src === 'integer' && dst === 'number') || (src === 'number' && dst === 'integer')) return true;
  if ((src === 'file' && dst === 'document') || (src === 'document' && dst === 'file')) return true;
  return false;
}

const CAT_COLORS = {
  'AI 模型': '#fcfdff',
  基础: '#9aa3ad',
  网络: '#3b9eff',
  逻辑: '#ffc53d',
  文件: '#22d3ee',
  触发: '#ff801f',
  数据: '#a78bfa',
  知识: '#d946ef',
  工具: '#11ff99',
  其他: '#888e90',
};

const CAT_COLORS_LIGHT = {
  'AI 模型': '#5b6478',
  基础: '#6b7280',
  网络: '#1d6fd6',
  逻辑: '#a16207',
  文件: '#0e7490',
  触发: '#c2410c',
  数据: '#7c3aed',
  知识: '#a21caf',
  工具: '#047857',
  其他: '#6b7280',
};

export function catColor(category, light = false) {
  const palette = light ? CAT_COLORS_LIGHT : CAT_COLORS;
  return palette[category] || palette['其他'];
}

export function uid(prefix = 'n') {
  const random = (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, '') : Math.random().toString(16).slice(2)).slice(0, 10);
  return `${prefix}_${random}`;
}

export function clone(value) {
  if (typeof structuredClone === 'function') return structuredClone(value);
  return JSON.parse(JSON.stringify(value));
}

export function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function formatTime(value) {
  if (!value) return '—';
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleTimeString('zh-CN', { hour12: false });
}

export function formatDateTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 * 1024 * 1024) return `${(value / 1024 / 1024).toFixed(2)} MB`;
  return `${(value / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

export function formatDuration(ms) {
  if (ms === null || ms === undefined) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(2)} s`;
  return `${Math.floor(ms / 60000)}m ${Math.round((ms % 60000) / 1000)}s`;
}

export function truncate(text, limit = 120) {
  const value = String(text ?? '');
  return value.length > limit ? `${value.slice(0, limit - 1)}…` : value;
}

export function clampNumericParams(manifest, params) {
  const properties = manifest?.params_schema?.properties;
  if (!properties || typeof properties !== 'object') return { ...(params || {}) };
  const next = { ...(params || {}) };
  for (const [key, spec] of Object.entries(properties)) {
    if (!spec || (spec.type !== 'integer' && spec.type !== 'number')) continue;
    if (next[key] === '' || next[key] === null || next[key] === undefined) continue;
    let value = Number(next[key]);
    if (!Number.isFinite(value)) continue;
    if (spec.minimum !== undefined) value = Math.max(Number(spec.minimum), value);
    if (spec.maximum !== undefined) value = Math.min(Number(spec.maximum), value);
    if (spec.type === 'integer') value = Math.round(value);
    next[key] = value;
  }
  return next;
}

export function defaultParams(manifest) {
  const schema = manifest?.params_schema;
  const params = {};
  if (!schema || typeof schema !== 'object') return params;
  const properties = schema.properties;
  if (!properties || typeof properties !== 'object') return params;
  for (const [key, spec] of Object.entries(properties)) {
    if (spec && typeof spec === 'object' && 'default' in spec) {
      params[key] = clone(spec.default);
    }
  }
  return params;
}

export const FUNNEL_LIMIT = 8;

function funnelRawEntries(node) {
  const raw = node?.params?.entries;
  if (typeof raw !== 'string') return raw;
  try {
    return JSON.parse(raw || '[]');
  } catch {
    return [];
  }
}

export function normalizeFunnelEntry(entry, index = 0) {
  const source = entry && typeof entry === 'object' && !Array.isArray(entry) ? entry : {};
  let fields = source.fields && typeof source.fields === 'object' && !Array.isArray(source.fields)
    ? { ...source.fields }
    : null;
  if (!fields) {
    const fieldName = source.field || source.name || source.key;
    if (fieldName) {
      fields = { [String(fieldName)]: source.value };
    } else {
      fields = {};
      for (const [key, value] of Object.entries(source)) {
        if (!['id', 'label', 'data', 'fields', 'inherit'].includes(key)) fields[key] = value;
      }
    }
  }
  return {
    id: String(source.id || `entry_${index + 1}`),
    fields,
  };
}

/** 读取漏斗条目；兼容旧版 JSON 字符串、对象和 {field,value} 写法。 */
export function funnelEntries(node) {
  let list = funnelRawEntries(node);
  if (list && !Array.isArray(list) && typeof list === 'object') list = [list];
  if (!Array.isArray(list)) return [];
  return list.slice(0, FUNNEL_LIMIT).map((entry, index) => normalizeFunnelEntry(entry, index));
}

export function funnelEntriesJson(entries) {
  return JSON.stringify(
    (entries || []).slice(0, FUNNEL_LIMIT).map((entry, index) => ({
      id: entry.id || `entry_${index + 1}`,
      fields: entry.fields && typeof entry.fields === 'object' ? entry.fields : {},
    })),
  );
}

/** 每个漏斗条目在左侧生成“数据 / 字段”一对端口。 */
export function funnelPorts(node) {
  const ports = [{ name: 'trigger', type: 'any', label: '触发', multiple: false }];
  funnelEntries(node).forEach((entry, index) => {
    const number = index + 1;
    ports.push({
      name: `entry${number}_data`,
      type: 'any',
      label: `条目 ${number} · 数据`,
      multiple: false,
    });
    ports.push({
      name: `entry${number}_fields`,
      type: 'dict',
      label: `条目 ${number} · 字段`,
      multiple: false,
    });
  });
  // 旧模板用共享的 data / fields 端口；保留它们，避免升级后连线对不上。
  if (node?.legacy_ports) {
    ports.push(
      { name: 'data', type: 'any', label: '旧版 · 上游数据', multiple: false },
      { name: 'fields', type: 'dict', label: '旧版 · 上游字段', multiple: false },
    );
  }
  return ports;
}

const FUNNEL_OUTPUTS = [
  { name: 'data', type: 'array', label: '数据', multiple: true },
  { name: 'fields', type: 'array', label: '字段', multiple: true },
  { name: 'count', type: 'integer', label: '数量', multiple: true },
];

export function portList(manifest, direction, node = null) {
  if (manifest?.id === 'funnel') {
    return direction === 'in' ? funnelPorts(node) : FUNNEL_OUTPUTS.map((port) => ({ ...port }));
  }
  const key = direction === 'in' ? 'input_ports' : 'output_ports';
  const raw = manifest?.[key];
  const ports = Array.isArray(raw) && raw.length
    ? raw.map((port, index) => ({
        name: String(port?.name || `port${index + 1}`),
        type: String(port?.type || 'any'),
        label: String(port?.label || port?.name || `端口${index + 1}`),
        multiple: port?.multiple !== false,
      }))
    : [];
  if (direction === 'in' && node && Array.isArray(node.param_ports)) {
    const existing = new Set(ports.map((port) => port.name));
    for (const name of node.param_ports) {
      const clean = String(name || '');
      if (!clean || existing.has(`param:${clean}`)) continue;
      ports.push({
        name: `param:${clean}`,
        type: 'any',
        label: `参数 · ${clean}`,
        multiple: true,
      });
    }
  }
  if (ports.length) return ports;
  if (!manifest) {
    return [{ name: direction === 'in' ? 'input' : 'output', type: 'any', label: direction === 'in' ? '输入' : '输出', multiple: true }];
  }
  return [];
}

export function nodeHeight(manifest, node) {
  if (node?.collapsed) return 96;
  if (manifest?.card && typeof manifest.card === 'object') {
    const height = Number(manifest.card.height);
    return Math.max(140, Math.min(1200, Number.isFinite(height) && height > 0 ? height : 220));
  }
  if (manifest?.id === 'funnel') {
    return Math.max(NODE_H, 118 + funnelEntries(node).length * 55);
  }
  return NODE_H;
}

export function portY(index, count, height = NODE_H) {
  const top = HEADER_H + 14;
  const bottom = height - 34;
  if (count <= 1) return (top + bottom) / 2;
  return top + (index * (bottom - top)) / (count - 1);
}

/** 漏斗左侧端口对齐到卡片里的条目行；其余节点均分高度。 */
export function portPosition(manifest, node, direction, index, count, height = NODE_H) {
  if (manifest?.id === 'funnel') {
    if (direction === 'out') {
      // 与设计图一致：数据和字段从右下角汇总输出。
      return height - 74 + index * 24;
    }
    const name = funnelPorts(node)[index]?.name || '';
    if (name === 'trigger') return HEADER_H + 8;
    const match = /^entry(\d+)_(data|fields)$/.exec(name);
    if (match) {
      const row = Number(match[1]) - 1;
      return 80 + row * 51 + (match[2] === 'data' ? 13 : 31);
    }
  }
  return portY(index, count, height);
}

const CARD_PRIORITY = {
  agent_model: ['model', 'temperature', 'max_tokens'],
  agent_memory: ['session', 'mode', 'max_messages'],
  prompt_template: ['role', 'template'],
  intent: ['model', 'categories', 'temperature'],
  detector: ['target', 'wait', 'timeout'],
  broadcast_send: ['name', 'duration', 'split'],
  broadcast_receive: ['name', 'mode', 'timeout'],
  funnel: ['mode', 'entries', 'inherit_fields'],
  file_upload: ['path', 'mode', 'max_mb'],
  file_output: ['path', 'append'],
  code: ['language', 'timeout'],
  http_request: ['method', 'url'],
  sqlite: ['database', 'operation'],
  knowledge_search: ['collection', 'top_k'],
  knowledge_write: ['collection', 'title'],
  text: ['operation', 'pattern'],
  switch: ['field', 'cases'],
  if_else: ['field', 'operator', 'value'],
  loop: ['mode', 'max_items'],
  flow_state: ['mode', 'key'],
  delay: ['seconds'],
  log: ['level', 'message'],
  reply: ['format', 'message'],
  start: ['payload'],
  end: ['keep_input', 'outputs'],
  schedule_trigger: ['mode', 'time'],
  process_trigger: ['process_name', 'mode'],
  window_trigger: ['title_contains'],
  network_check: ['host'],
  merge: ['mode', 'include_source_key'],
  json_extract: ['path'],
  filter: ['field', 'operator'],
};

const SECRET_KEY = /api[_-]?key|secret|password|passwd|authorization|access[_-]?token|auth[_-]?token/i;

function isSecretKey(key) {
  const text = String(key || '');
  if (/max[_-]?(output[_-]?)?tokens?/i.test(text)) return false;
  return SECRET_KEY.test(text);
}
const CARD_SKIP = new Set([
  'provider',
  'system_prompt',
  'prompt',
  'content',
  'body',
  'headers',
  'metadata',
  'outputs',
  'variables',
]);

function safeJson(text, fallback) {
  try {
    return JSON.parse(text);
  } catch {
    return fallback;
  }
}

function compactValue(value, key) {
  if (value === undefined || value === null || value === '') return '—';
  if (isSecretKey(key)) return '已保存';
  if (typeof value === 'boolean') return value ? '开' : '关';
  if (typeof value === 'number') return String(value);
  if (Array.isArray(value)) return `${value.length} 项`;
  if (typeof value === 'object') return `${Object.keys(value).length} 字段`;
  const text = String(value).replace(/\s+/g, ' ').trim();
  if (/^\[[\s\S]*\]$/.test(text)) {
    const parsed = safeJson(text, null);
    if (Array.isArray(parsed)) return `${parsed.length} 项`;
  }
  return truncate(text, 26);
}

export function cardFields(manifest, node) {
  if (!manifest || manifestMissing(manifest)) return [];
  const properties = manifest.params_schema?.properties;
  if (!properties || typeof properties !== 'object') return [];
  const params = node?.params || {};
  const priority = Array.isArray(manifest.card_fields)
    ? manifest.card_fields
    : CARD_PRIORITY[manifest.id] || [];
  const keys = [];
  for (const key of priority) {
    if (properties[key] && !keys.includes(key)) keys.push(key);
  }
  for (const key of Object.keys(properties)) {
    if (keys.length >= 3) break;
    if (keys.includes(key) || CARD_SKIP.has(key) || isSecretKey(key)) continue;
    keys.push(key);
  }
  return keys.slice(0, 3).map((key) => {
    const spec = properties[key] || {};
    const raw = params[key] !== undefined ? params[key] : spec.default;
    return {
      key,
      label: spec.title || key,
      value: compactValue(raw, key),
    };
  });
}

export function nodeSummary(manifest, node) {
  const params = node?.params || {};
  if (!manifest || manifestMissing(manifest)) return '待安装插件';
  switch (manifest.id) {
    case 'agent_model':
      return `${params.provider || 'deepseek'} · ${params.model || '默认模型'}${params.reasoning_effort && params.reasoning_effort !== 'auto' ? ` · ${params.reasoning_effort}` : ''}`;
    case 'detector':
      return `侦测 · ${params.target || '直接上游'}`;
    case 'broadcast_send':
      return `${params.name || 'main'} · ${params.duration || 0}s`;
    case 'broadcast_receive':
      return `监听 · ${params.name || 'main'}`;
    case 'funnel':
      return `${params.mode === 'sequential' ? '顺序' : '并发'} · ${funnelEntries(node).length} 条`;
    case 'schedule_trigger':
      return params.mode === 'interval'
        ? `每 ${params.interval_minutes || 30} 分钟`
        : `${params.mode === 'weekly' ? `周 ${params.weekdays || '1-5'} ` : '每天 '}${params.time || '09:00'}`;
    case 'process_trigger':
      return `${params.process_name || '未设置进程'} · ${params.mode || 'started'}`;
    case 'window_trigger':
      return params.title_contains || '未设置窗口标题';
    case 'switch':
      return params.field ? `按 ${params.field} 分支` : '按整个输入分支';
    case 'loop':
      return `${params.mode || 'collect'} · 最多 ${params.max_items || 100} 项`;
    case 'file_upload':
    case 'file_output':
      return params.path || '未选择文件';
    case 'http_request':
      return `${params.method || 'GET'} ${truncate(params.url || '未填写地址', 36)}`;
    case 'if_else':
      return `${params.field || '整个输入'} · ${params.logic === 'any' ? '任一' : '全部'}`;
    case 'intent':
      return '意图分类 · 4 分支';
    case 'text':
      return `文本 · ${params.operation || 'trim'}`;
    case 'code':
      return `${params.language || 'python'} · ${params.timeout || 30}s`;
    case 'flow_state':
      return `${params.mode || 'set'} · ${params.key || 'result'}`;
    case 'knowledge_search':
      return `检索 · ${params.collection || '全部'}`;
    case 'knowledge_write':
      return `写入 · ${params.collection || 'default'}`;
    case 'sqlite':
      return `${params.operation || 'query'} · ${params.database || 'floworder.db'}`;
    case 'reply':
      return `直接回复 · ${params.format || 'text'}`;
    default:
      return manifest.category || '';
  }
}

export function edgePath(x1, y1, x2, y2) {
  const dx = Math.max(46, Math.abs(x2 - x1) * 0.42);
  return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
}


export function manifestMissing(manifest) {
  const value = manifest?.missing;
  return Array.isArray(value) ? value.length > 0 : Boolean(value);
}

export function wouldCreateCycle(edges, source, target) {
  if (source === target) return true;
  const adjacency = new Map();
  for (const edge of edges) {
    if (!adjacency.has(edge.source)) adjacency.set(edge.source, []);
    adjacency.get(edge.source).push(edge.target);
  }
  const stack = [target];
  const seen = new Set();
  while (stack.length) {
    const current = stack.pop();
    if (current === source) return true;
    if (seen.has(current)) continue;
    seen.add(current);
    for (const next of adjacency.get(current) || []) stack.push(next);
  }
  return false;
}

export function topologicalLayers(nodes, edges) {
  const ids = nodes.map((node) => node.id);
  const indegree = new Map(ids.map((id) => [id, 0]));
  const outgoing = new Map(ids.map((id) => [id, []]));
  for (const edge of edges) {
    if (!indegree.has(edge.source) || !indegree.has(edge.target)) continue;
    indegree.set(edge.target, indegree.get(edge.target) + 1);
    outgoing.get(edge.source).push(edge.target);
  }
  let current = ids.filter((id) => indegree.get(id) === 0).sort();
  const layers = [];
  const seen = new Set();
  while (current.length) {
    layers.push(current);
    for (const id of current) seen.add(id);
    const next = [];
    for (const id of current) {
      for (const child of outgoing.get(id) || []) {
        indegree.set(child, indegree.get(child) - 1);
        if (indegree.get(child) === 0 && !seen.has(child)) next.push(child);
      }
    }
    current = [...new Set(next)].sort();
  }
  const left = ids.filter((id) => !seen.has(id));
  if (left.length) layers.push(left);
  return layers;
}

export function autoLayout(nodes, edges) {
  const layers = topologicalLayers(nodes, edges);
  const positions = new Map();
  layers.forEach((layer, layerIndex) => {
    const offset = Math.max(0, (layers[0].length - layer.length) * 70);
    layer.forEach((id, index) => {
      positions.set(id, {
        x: 90 + layerIndex * 330,
        y: 110 + offset + index * 218,
      });
    });
  });
  return positions;
}

export function normalizeTemplate(raw) {
  const source = raw && typeof raw === 'object' ? raw : {};
  const nodes = Array.isArray(source.nodes) ? source.nodes : [];
  const edges = Array.isArray(source.edges) ? source.edges : [];
  const normalizedNodes = [];
  const used = new Set();
  nodes.forEach((node, index) => {
    if (!node || typeof node !== 'object') return;
    let id = String(node.id || `n${index + 1}`);
    while (used.has(id)) id = `${id}_${index}`;
    used.add(id);
    const params = node.params && typeof node.params === 'object' && !Array.isArray(node.params) ? clone(node.params) : {};
    const normalized = {
      id,
      type: String(node.type || 'unknown'),
      params,
      x: Number.isFinite(Number(node.x)) ? Number(node.x) : 90 + (index % 3) * 300,
      y: Number.isFinite(Number(node.y)) ? Number(node.y) : 110 + Math.floor(index / 3) * 150,
    };
    if (node.label) normalized.label = String(node.label);
    if (node.muted === true) normalized.muted = true;
    if (node.bypassed === true) normalized.bypassed = true;
    if (node.collapsed === true) normalized.collapsed = true;
    if (node.cache === true) normalized.cache = true;
    if (Array.isArray(node.param_ports)) {
      normalized.param_ports = node.param_ports.filter((item) => typeof item === 'string');
    }
    normalizedNodes.push(normalized);
  });
  const normalizedEdges = [];
  const seenEdges = new Set();
  edges.forEach((edge, index) => {
    if (!edge || typeof edge !== 'object') return;
    const source = String(edge.source || '');
    const target = String(edge.target || '');
    if (!used.has(source) || !used.has(target) || source === target) return;
    const sourcePort = String(edge.source_port || edge.sourcePort || '');
    const targetPort = String(edge.target_port || edge.targetPort || '');
    const key = `${source}|${target}|${sourcePort}|${targetPort}`;
    if (seenEdges.has(key)) return;
    seenEdges.add(key);
    normalizedEdges.push({
      id: String(edge.id || `e_${source}_${target}_${index}`),
      source,
      target,
      source_port: sourcePort,
      target_port: targetPort,
    });
  });
  const normalizedGroups = [];
  const usedGroups = new Set();
  const groups = Array.isArray(source.groups) ? source.groups : [];
  groups.forEach((group, index) => {
    if (!group || typeof group !== 'object' || Array.isArray(group)) return;
    let id = String(group.id || `g${index + 1}`);
    while (usedGroups.has(id)) id = `${id}_${index}`;
    usedGroups.add(id);
    const members = Array.isArray(group.node_ids)
      ? [...new Set(group.node_ids.filter((item) => typeof item === 'string' && used.has(item)))]
      : [];
    if (!members.length) return;
    normalizedGroups.push({
      id,
      title: String(group.title || '分组').slice(0, 80) || '分组',
      node_ids: members,
    });
  });
  return {
    schemaVersion: String(source.schemaVersion || '1.0.0'),
    id: source.id ? String(source.id) : null,
    name: String(source.name || '未命名流程'),
    description: String(source.description || ''),
    variables: source.variables && typeof source.variables === 'object' && !Array.isArray(source.variables) ? clone(source.variables) : {},
    nodes: normalizedNodes,
    edges: normalizedEdges,
    groups: normalizedGroups,
  };
}

export function validateLocal(template, manifestById) {
  const errors = [];
  if (!template.nodes.length) errors.push('流程至少需要一个节点');
  for (const node of template.nodes) {
    if (!manifestById.has(node.type)) errors.push(`节点「${node.label || node.id}」使用了未安装的类型：${node.type}`);
  }
  const ids = new Set(template.nodes.map((node) => node.id));
  for (const edge of template.edges) {
    if (!ids.has(edge.source) || !ids.has(edge.target)) errors.push('存在指向不存在节点的连线');
  }
  return errors;
}

export function downloadJSON(filename, data) {
  const blob = new Blob([JSON.stringify(data, null, 2) + '\n'], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function safeFileStem(name) {
  const stem = String(name || 'flow').replace(/[\\/:*?"<>|]+/g, '-').trim().slice(0, 60);
  return stem || 'flow';
}
