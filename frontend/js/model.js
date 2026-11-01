/* 数据模型与纯函数：节点尺寸、模板规范化、DAG 工具、格式化。 */

export const NODE_W = 248;
export const NODE_H = 136;
export const HEADER_H = 48;
export const CATEGORIES = ['AI 模型', '基础', '逻辑', '文件', '网络', '触发', '数据', '知识', '工具', '其他'];

const CATEGORY_SAFE = new Set(CATEGORIES);

export function categoryClass(category) {
  const safe = CATEGORY_SAFE.has(category) ? category : '其他';
  return `cat-${safe}`;
}

export function catColor(category) {
  return {
    'AI 模型': '#fcd535',
    基础: '#929aa5',
    网络: '#3b82f6',
    逻辑: '#f0b90b',
    文件: '#2dbdb6',
    触发: '#f6465d',
    数据: '#a78bfa',
    知识: '#d946ef',
    工具: '#0ecb81',
    其他: '#707a8a',
  }[category] || '#707a8a';
}

export function catSoft(category) {
  const color = catColor(category);
  const value = color.replace('#', '');
  const r = parseInt(value.slice(0, 2), 16);
  const g = parseInt(value.slice(2, 4), 16);
  const b = parseInt(value.slice(4, 6), 16);
  return `rgba(${r},${g},${b},.13)`;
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

export function portList(manifest, direction) {
  const key = direction === 'in' ? 'input_ports' : 'output_ports';
  const raw = manifest?.[key];
  if (Array.isArray(raw) && raw.length) {
    return raw.map((port, index) => ({
      name: String(port?.name || `port${index + 1}`),
      type: String(port?.type || 'any'),
      label: String(port?.label || port?.name || `端口${index + 1}`),
      multiple: port?.multiple !== false,
    }));
  }
  if (!manifest) {
    return [{ name: direction === 'in' ? 'input' : 'output', type: 'any', label: direction === 'in' ? '输入' : '输出', multiple: true }];
  }
  return [];
}

export function portY(index, count) {
  const top = HEADER_H + 14;
  const bottom = NODE_H - 34;
  if (count <= 1) return (top + bottom) / 2;
  return top + (index * (bottom - top)) / (count - 1);
}

export function nodeSummary(manifest, node) {
  const params = node?.params || {};
  if (!manifest || manifest.missing) return '待安装插件';
  switch (manifest.id) {
    case 'agent_model':
      return `${params.provider || 'deepseek'} · ${params.model || '默认模型'}${params.reasoning_effort && params.reasoning_effort !== 'auto' ? ` · ${params.reasoning_effort}` : ''}`;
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
        y: 110 + offset + index * 188,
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
  return {
    schemaVersion: String(source.schemaVersion || '1.0.0'),
    id: source.id ? String(source.id) : null,
    name: String(source.name || '未命名流程'),
    description: String(source.description || ''),
    variables: source.variables && typeof source.variables === 'object' && !Array.isArray(source.variables) ? clone(source.variables) : {},
    nodes: normalizedNodes,
    edges: normalizedEdges,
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
