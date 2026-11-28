/* 与后端通信：REST + 自动重连 WebSocket。 */

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body && typeof options.body !== 'string') {
    headers['Content-Type'] = 'application/json; charset=utf-8';
    options.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch (error) {
    throw new ApiError(`无法连接后端：${error.message}`, 0);
  }
  let data = null;
  const text = await response.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text.slice(0, 500) };
    }
  }
  if (!response.ok) {
    let detail = data?.detail;
    if (Array.isArray(detail)) {
      detail = detail.map((item) => item.msg || JSON.stringify(item)).join('；');
    }
    throw new ApiError(detail || `请求失败（HTTP ${response.status}）`, response.status);
  }
  return data;
}

export const api = {
  health: () => request('/api/health'),
  meta: () => request('/api/meta'),
  nodes: () => request('/api/nodes'),
  nodeCard: (id) => request(`/api/nodes/${encodeURIComponent(id)}/card`),
  plugins: () => request('/api/plugins'),
  pluginTabs: () => request('/api/plugins/ui'),
  reloadPlugin: (id) => request(`/api/plugins/${encodeURIComponent(id)}/reload`, { method: 'POST' }),
  templates: () => request('/api/templates'),
  template: (id) => request(`/api/templates/${encodeURIComponent(id)}`),
  saveTemplate: (template) => request('/api/templates', { method: 'POST', body: template }),
  deleteTemplate: (id) => request(`/api/templates/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  run: (payload) => request('/api/runs', { method: 'POST', body: payload }),
  runs: (limit = 20) => request(`/api/runs?limit=${limit}`),
  runDetail: (id) => request(`/api/runs/${encodeURIComponent(id)}`),
  cancelRun: (id) => request(`/api/runs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  approvals: () => request('/api/tools/approvals'),
  approveTool: (id) => request(`/api/tools/approvals/${encodeURIComponent(id)}/approve`, { method: 'POST' }),
  denyTool: (id) => request(`/api/tools/approvals/${encodeURIComponent(id)}/deny`, { method: 'POST' }),
  security: () => request('/api/security'),
  saveSecurity: (payload) => request('/api/security/settings', { method: 'POST', body: payload }),
  activateBypass: (reason, commandFull = '') =>
    request('/api/security/bypass', {
      method: 'POST',
      body: { reason, command_full: commandFull, confirm: true },
    }),
  clearBypass: () => request('/api/security/bypass', { method: 'DELETE' }),
  config: () => request('/api/config'),
  saveConfig: (config) => request('/api/config', { method: 'POST', body: config }),
  storage: () => request('/api/storage'),
  cleanupStorage: (dryRun = false) =>
    request('/api/storage/cleanup', { method: 'POST', body: { dry_run: dryRun } }),
  migrateStorage: (path, copy = true) =>
    request('/api/storage/migrate', { method: 'POST', body: { path, copy } }),
  providers: () => request('/api/providers'),
  saveProviderKey: (id, apiKey) =>
    request(`/api/providers/${encodeURIComponent(id)}/secret`, { method: 'POST', body: { api_key: apiKey } }),
  deleteProviderKey: (id) =>
    request(`/api/providers/${encodeURIComponent(id)}/secret`, { method: 'DELETE' }),
  testProvider: (id, { model = '', apiKey = '' } = {}) =>
    request(`/api/providers/${encodeURIComponent(id)}/test`, {
      method: 'POST',
      body: { model, api_key: apiKey },
    }),
  listProviderModels: (id, apiKey = '') =>
    request(`/api/providers/${encodeURIComponent(id)}/models`, {
      method: 'POST',
      body: { api_key: apiKey },
    }),
  providerBalance: (id) => request(`/api/providers/${encodeURIComponent(id)}/balance`),
  files: (limit = 30) => request(`/api/files?limit=${limit}`),
  uploadFile: (filename, base64) =>
    request('/api/files/upload', { method: 'POST', body: { filename, data: base64 } }),
  fileInfo: (path) => request(`/api/files/info?path=${encodeURIComponent(path)}`),
  openFile: (path) => request('/api/files/open', { method: 'POST', body: { path } }),
  openUrl: (url) => request('/api/open-url', { method: 'POST', body: { url } }),
  automation: () => request('/api/automation'),
  checkAutomation: () => request('/api/automation/check', { method: 'POST' }),
  network: () => request('/api/network'),
  saveProxyPassword: (password) =>
    request('/api/network/secret', { method: 'POST', body: { password } }),
  deleteProxyPassword: () => request('/api/network/secret', { method: 'DELETE' }),
  testNetwork: (url) => request('/api/network/test', { method: 'POST', body: { url } }),
};

export class WSClient {
  constructor({ onMessage, onStatus } = {}) {
    this.onMessage = onMessage || (() => {});
    this.onStatus = onStatus || (() => {});
    this.ws = null;
    this.closed = false;
    this.retry = 0;
    this.timer = null;
    this.lastPing = 0;
  }

  connect() {
    this.closed = false;
    if (this.timer) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    let socket;
    try {
      socket = new WebSocket(`${protocol}//${location.host}/ws`);
    } catch (error) {
      this.onStatus('offline', error.message);
      this.scheduleReconnect();
      return;
    }
    this.ws = socket;
    this.onStatus('connecting');
    socket.addEventListener('open', () => {
      this.retry = 0;
      this.onStatus('online');
      this.lastPing = Date.now();
    });
    socket.addEventListener('message', (event) => {
      let data;
      try {
        data = JSON.parse(event.data);
      } catch {
        return;
      }
      if (data?.type === 'pong') return;
      this.onMessage(data);
    });
    socket.addEventListener('close', () => {
      if (this.ws === socket) this.ws = null;
      if (this.closed) return;
      this.onStatus('offline');
      this.scheduleReconnect();
    });
    socket.addEventListener('error', () => {
      // close 事件会负责重连。
    });
  }

  scheduleReconnect() {
    if (this.closed) return;
    const delay = Math.min(1000 * 2 ** this.retry, 12000);
    this.retry += 1;
    this.timer = setTimeout(() => this.connect(), delay);
  }

  send(data) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(data));
      return true;
    }
    return false;
  }

  close() {
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }
}
