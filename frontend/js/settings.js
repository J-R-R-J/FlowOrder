/* 设置页：模型密钥、网络代理、自动化、存储、端口与外观。 */

import { api } from './api.js';
import { imageThumb } from './image.js';
import { formatBytes, formatDateTime } from './model.js';

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, className, onClick) {
  const node = el('button', className, text);
  node.type = 'button';
  if (onClick) node.addEventListener('click', onClick);
  return node;
}

function input(type, value, placeholder = '') {
  const node = el('input');
  node.type = type;
  if (value !== undefined && value !== null) node.value = String(value);
  if (placeholder) node.placeholder = placeholder;
  return node;
}

function numberInput(value, { min, max, step = 1 } = {}) {
  const node = input('number', value);
  node.step = String(step);
  if (min !== undefined) node.min = String(min);
  if (max !== undefined) node.max = String(max);
  return node;
}

function clampInt(value, min, max, fallback) {
  const parsed = Number.parseInt(value, 10);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.min(max, Math.max(min, parsed));
}

function checkboxRow(checked, text) {
  // 用 div 而不是 label，避免 field() 再包一层 label 形成非法的嵌套 label。
  const row = el('div', 'field-check');
  const box = el('input');
  box.type = 'checkbox';
  box.checked = Boolean(checked);
  row.append(box, el('span', '', text));
  return { row, box };
}

function select(options, value) {
  const node = el('select');
  for (const [key, label] of options) {
    const option = el('option', '', label);
    option.value = key;
    node.appendChild(option);
  }
  node.value = value;
  return node;
}

function field(label, control, hint, full = false) {
  const wrap = el('div', `settings-field${full ? ' settings-full' : ''}`);
  wrap.appendChild(el('label', '', label));
  wrap.appendChild(control);
  if (hint) wrap.appendChild(el('span', 'hint', hint));
  return wrap;
}

function card(title, description, body, actions = null) {
  const node = el('section', 'settings-card');
  const head = el('div', 'settings-card-head');
  const copy = el('div');
  copy.append(el('h2', '', title), el('p', '', description));
  head.appendChild(copy);
  if (actions) head.appendChild(actions);
  const content = el('div', 'settings-card-body');
  if (body) content.appendChild(body);
  node.append(head, content);
  return node;
}

function statusText(value) {
  return {
    queued: '排队',
    running: '运行中',
    cancelling: '取消中',
    success: '成功',
    failed: '失败',
    cancelled: '已取消',
    skipped: '跳过',
    idle: '空闲',
  }[value] || value || '未知';
}

export class SettingsView {
  constructor(store, { notify, confirm, onImport, onExport } = {}) {
    this.store = store;
    this.notify = notify || (() => {});
    this.confirm = confirm || (async () => true);
    this.onImport = onImport;
    this.onExport = onExport;
    this.root = document.getElementById('settings-content');
    this.nav = document.getElementById('settings-nav');
    this.section = 'providers';
    this.data = {
      config: null,
      providers: null,
      storage: null,
      automation: null,
      network: null,
      files: null,
      meta: null,
    };
    this.restartFields = new Set();
    this.devsidecar = { status: null, busy: false };
    this.bind();
  }

  bind() {
    this.nav?.addEventListener('click', (event) => {
      const tab = event.target.closest('[data-section]');
      if (tab) this.show(tab.dataset.section);
    });
    document.getElementById('btn-settings-refresh')?.addEventListener('click', () => this.reload());
    this.bindDevSidecar();
  }

  async show(section = this.section) {
    this.section = section;
    for (const tab of this.nav.querySelectorAll('[data-section]')) {
      tab.classList.toggle('active', tab.dataset.section === section);
    }
    this.toggleDevSidecar(section);
    if (!this.data.config) {
      await this.reload();
      return;
    }
    this.render();
  }

  async reload() {
    this.root.replaceChildren(el('div', 'empty-state', '正在读取配置与密钥状态…'));
    const results = await Promise.allSettled([
      api.config(),
      api.providers(),
      api.storage(),
      api.automation(),
      api.network(),
      api.files(20),
      api.meta(),
    ]);
    const [config, providers, storage, automation, network, files, meta] = results;
    if (config.status === 'fulfilled') {
      this.data.config = config.value.config;
      this.store.setConfig(this.data.config);
    }
    if (providers.status === 'fulfilled') this.data.providers = providers.value;
    if (storage.status === 'fulfilled') this.data.storage = storage.value;
    if (automation.status === 'fulfilled') this.data.automation = automation.value;
    if (network.status === 'fulfilled') this.data.network = network.value;
    if (files.status === 'fulfilled') this.data.files = files.value.files || [];
    if (meta.status === 'fulfilled') {
      this.data.meta = meta.value;
      this.store.setMeta(meta.value);
    }
    if (!this.data.config) {
      this.root.replaceChildren(el('div', 'empty-state', '无法读取配置，请确认后端仍在运行。'));
      return;
    }
    const failed = results.filter((item) => item.status === 'rejected');
    if (failed.length) {
      this.notify(`部分设置读取失败：${failed[0].reason?.message || '未知错误'}`, 'warning');
    }
    this.render();
  }

  render() {
    if (this.section === 'devsidecar') {
      // 增强模式面板是 index.html 里的静态 section，不参与其它设置的动态渲染
      this.root.replaceChildren();
      return;
    }
    const views = {
      providers: () => this.renderProviders(),
      network: () => this.renderNetwork(),
      automation: () => this.renderAutomation(),
      storage: () => this.renderStorage(),
      runtime: () => this.renderRuntime(),
      plugins: () => this.renderPlugins(),
      about: () => this.renderAbout(),
    };
    this.root.replaceChildren((views[this.section] || views.providers)());
  }

  // ------------------------------------------------------------------
  // 增强模式（DevSidecar）
  // ------------------------------------------------------------------
  toggleDevSidecar(section) {
    const panel = document.getElementById('settings-devsidecar');
    if (!panel) return;
    const active = section === 'devsidecar';
    panel.hidden = !active;
    this.root.hidden = active;
    if (active) void this.refreshDevSidecar();
  }

  devsidecarError(text = '') {
    const node = document.getElementById('devsidecar-error');
    if (node) node.textContent = text;
  }

  async devsidecarRequest(path, payload, method = 'POST') {
    const options = {
      method,
      headers: { 'Content-Type': 'application/json; charset=utf-8' },
    };
    if (payload !== undefined) options.body = JSON.stringify(payload);
    let response;
    try {
      response = await fetch(path, options);
    } catch (error) {
      throw new Error(`无法连接后端：${error.message}`);
    }
    const text = await response.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = { detail: text };
    }
    if (!response.ok) throw new Error(data?.detail || `请求失败（HTTP ${response.status}）`);
    return data || {};
  }

  async devsidecarAction(label, action) {
    if (this.devsidecar.busy) return null;
    this.devsidecar.busy = true;
    this.devsidecarError('');
    try {
      return await action();
    } catch (error) {
      this.devsidecarError(`${label}失败：${error.message}`);
      this.notify(`${label}失败：${error.message}`, 'error');
      return null;
    } finally {
      this.devsidecar.busy = false;
    }
  }

  applyDevSidecarStatus(status) {
    this.devsidecar.status = status;
    const statusLine = document.getElementById('devsidecar-status');
    const unlock = document.getElementById('devsidecar-unlock');
    const systemProxy = document.getElementById('devsidecar-system-proxy');
    const parts = [
      status.running ? `代理运行中（127.0.0.1:${status.port}）` : '代理未运行',
      status.enhanced_enabled ? '增强模式已解锁' : '增强模式未解锁',
      status.system_proxy_enabled ? '系统代理已接管' : '系统代理未接管',
    ];
    if (statusLine) statusLine.textContent = parts.join(' · ');
    if (unlock) unlock.checked = Boolean(status.enhanced_enabled);
    if (systemProxy) systemProxy.checked = Boolean(status.system_proxy_enabled);
    const firstError = Array.isArray(status.errors) ? status.errors[0] : '';
    this.devsidecarError(firstError || '');
  }

  async refreshDevSidecar() {
    try {
      const status = await this.devsidecarRequest('/api/devsidecar/status', undefined, 'GET');
      this.applyDevSidecarStatus(status);
    } catch (error) {
      this.devsidecarError(`读取状态失败：${error.message}`);
    }
  }

  async startDevSidecar() {
    const result = await this.devsidecarAction('启动代理', () =>
      this.devsidecarRequest('/api/devsidecar/start', {}),
    );
    if (!result) return;
    this.applyDevSidecarStatus(result);
    this.notify('DevSidecar 代理已启动', 'success');
  }

  async stopDevSidecar() {
    const result = await this.devsidecarAction('停止代理', () =>
      this.devsidecarRequest('/api/devsidecar/stop', {}),
    );
    if (!result) return;
    this.applyDevSidecarStatus(result);
    this.notify('DevSidecar 代理已停止', 'success');
  }

  async setDevSidecarEnhanced(enabled) {
    const result = await this.devsidecarAction(enabled ? '解锁增强模式' : '上锁增强模式', () =>
      this.devsidecarRequest('/api/devsidecar/enhanced', { enabled }),
    );
    const box = document.getElementById('devsidecar-unlock');
    if (!result) {
      if (box) box.checked = !enabled;
      return;
    }
    this.applyDevSidecarStatus(result);
    this.notify(enabled ? '增强模式已解锁' : '增强模式已上锁', 'success');
  }

  async toggleDevSidecarSystemProxy(enabled) {
    const confirmed = await this.confirm(
      enabled ? '接管系统代理？' : '恢复系统代理？',
      enabled
        ? '将把 Windows 系统代理指向本机 DevSidecar 端口，所有程序的网络出口会随之改变；停止代理时会自动恢复原值。'
        : '将把 Windows 系统代理恢复到接管前的设置。',
      { confirmText: enabled ? '确认接管' : '确认恢复' },
    );
    const box = document.getElementById('devsidecar-system-proxy');
    if (!confirmed) {
      if (box) box.checked = !enabled;
      return;
    }
    const result = await this.devsidecarAction('切换系统代理', () =>
      this.devsidecarRequest('/api/devsidecar/system-proxy', { enabled, confirm: true }),
    );
    if (!result) {
      if (box) box.checked = !enabled;
      return;
    }
    this.applyDevSidecarStatus(result);
    this.notify(enabled ? '系统代理已接管' : '系统代理已恢复', 'success');
  }

  bindDevSidecar() {
    document.getElementById('devsidecar-refresh')?.addEventListener('click', () => {
      void this.refreshDevSidecar();
    });
    document.getElementById('devsidecar-start')?.addEventListener('click', () => {
      void this.startDevSidecar();
    });
    document.getElementById('devsidecar-stop')?.addEventListener('click', () => {
      void this.stopDevSidecar();
    });
    document.getElementById('devsidecar-unlock')?.addEventListener('change', (event) => {
      void this.setDevSidecarEnhanced(event.target.checked);
    });
    document.getElementById('devsidecar-system-proxy')?.addEventListener('change', (event) => {
      void this.toggleDevSidecarSystemProxy(event.target.checked);
    });
  }

  renderPlugins() {
    const list = el('div', 'plugin-shadow-list');
    const body = el('div', 'settings-stack');
    body.append(
      el(
        'p',
        'hint',
        '第三方设置项渲染在各自的 Shadow DOM 内：插件样式被隔离，不会污染全局页面；脚本不会执行。',
      ),
      list,
    );
    void this.fillPluginSettings(list);
    return card('插件设置', '只有显式声明 permissions:["ui"] 且已启用的插件会出现在这里。', body);
  }

  async fillPluginSettings(container) {
    let settings = [];
    try {
      const data = await api.pluginTabs();
      settings = Array.isArray(data.settings) ? data.settings : [];
    } catch (error) {
      container.replaceChildren(el('p', 'page-note', `读取失败：${error.message}`));
      return;
    }
    if (!settings.length) {
      container.replaceChildren(el('p', 'page-note', '当前没有插件提供设置页。'));
      return;
    }
    const hosts = [];
    for (const item of settings) {
      const host = el('section', 'plugin-shadow-host');
      const shadow = host.attachShadow({ mode: 'open' });
      const style = document.createElement('style');
      style.textContent =
        ':host{display:block;all:initial;color:#e6e6e6;font:13px/1.5 "Segoe UI","Microsoft YaHei",sans-serif}' +
        ':host h3{font-size:15px;margin:0 0 8px}' +
        ':host iframe{width:100%;height:280px;border:0;display:block;background:transparent;color-scheme:dark}';
      shadow.append(style);
      const title = document.createElement('h3');
      title.textContent = item.title || '插件设置';
      const frame = document.createElement('iframe');
      frame.className = 'plugin-setting-frame';
      frame.title = item.title || '插件设置';
      frame.setAttribute('sandbox', 'allow-scripts');
      frame.setAttribute('referrerpolicy', 'no-referrer');
      frame.src = item.url;
      this.bindPluginFrame(frame);
      shadow.append(title, frame);
      hosts.push(host);
    }
    container.replaceChildren(...hosts);
  }

  bindPluginFrame(frame) {
    window.addEventListener('message', (event) => {
      if (event.source !== frame.contentWindow) return;
      const data = event.data;
      if (!data || data.type !== 'floworder:settings-height') return;
      const height = Number(data.height);
      if (!Number.isFinite(height)) return;
      frame.style.height = `${Math.max(120, Math.min(1200, Math.round(height)))}px`;
    });
  }

  async saveConfig(mutator, message = '设置已保存') {
    const candidate = JSON.parse(JSON.stringify(this.data.config));
    mutator(candidate);
    try {
      const result = await api.saveConfig(candidate);
      this.data.config = result.config;
      this.store.setConfig(result.config);
      for (const path of result.restart_fields || []) this.restartFields.add(path);
      this.notify(message, 'success');
      await this.reload();
      return result;
    } catch (error) {
      this.notify(error.message || '保存失败', 'error');
      throw error;
    }
  }

  restartBanner() {
    const wrap = el('div', 'restart-banner');
    wrap.appendChild(el('span', '', '●'));
    wrap.appendChild(el('span', '', `端口等启动项已写入 ${this.data.storage?.config_path || 'config.json'}；关闭应用并重新启动后生效。`));
    return wrap;
  }

  // ------------------------------------------------------------------
  // 模型与密钥
  // ------------------------------------------------------------------
  providerBalanceCard(providerData) {
    const body = el('div');
    const configured = providerData.filter((item) => item.configured && item.requires_key !== false);
    const refreshers = [];
    if (!configured.length) {
      body.appendChild(el('div', 'empty-note', '绑定 API Key 后，这里会异步显示可查询的厂商余额；不会阻塞设置页。'));
      return card('API 余额', '已绑定密钥的厂商余额；按需异步读取，失败可单独重试。', body);
    }
    const list = el('div', 'balance-list');
    for (const provider of configured) {
      const row = el('div', 'balance-row');
      const copy = el('div', 'balance-copy');
      copy.append(
        el('div', 'balance-name', provider.name),
        el('div', 'balance-note', provider.vendor),
      );
      const value = el('div', 'balance-value', '读取中…');
      const note = el('div', 'balance-note', '');
      const text = el('div', 'balance-text');
      text.append(value, note);
      const refresh = button('刷新', 'link-btn', () => load());
      const actions = el('div', 'balance-actions');
      actions.append(text, refresh);
      row.append(copy, actions);
      list.appendChild(row);

      const load = async () => {
        row.classList.add('loading');
        row.classList.remove('error');
        value.textContent = '读取中…';
        note.textContent = '';
        try {
          const result = await api.providerBalance(provider.id);
          if (!result.supported) {
            row.classList.add('muted');
            value.textContent = '不支持余额查询';
            note.textContent = result.message || '请到厂商控制台查看';
            return;
          }
          row.classList.remove('muted');
          value.textContent = `${result.currency || 'CNY'} ${result.total || '0'}`;
          note.textContent = (result.details || [])
            .filter((item) => item.value)
            .map((item) => `${item.label} ${item.value}`)
            .join(' · ');
        } catch (error) {
          row.classList.add('error');
          value.textContent = '获取失败';
          note.textContent = error.message || '点击刷新重试';
        } finally {
          row.classList.remove('loading');
        }
      };
      refreshers.push(load);
      load();
    }
    body.appendChild(list);
    const refreshAll = button('刷新全部', 'btn small subtle', () => refreshers.forEach((run) => run()));
    return card(
      'API 余额',
      '已绑定密钥的厂商余额；按需异步读取，失败可单独重试。',
      body,
      refreshAll,
    );
  }

  renderProviders() {
    const wrap = el('div');
    const config = this.data.config;
    const providerData = this.data.providers?.providers || [];
    const defaults = el('div');
    const providerSelect = select(
      providerData.map((item) => [item.id, `${item.name} · ${item.vendor}`]),
      config.agent?.default_provider || 'deepseek',
    );
    const modelInput = input('text', config.agent?.default_model || '', '留空则使用提供商的首个模型');
    const modelList = el('datalist');
    modelList.id = 'default-model-options';
    modelInput.setAttribute('list', modelList.id);
    const updateModelSuggestions = (providerId) => {
      const item = providerData.find((entry) => entry.id === providerId);
      modelList.replaceChildren(...(item?.models || []).map((name) => {
        const option = el('option');
        option.value = name;
        return option;
      }));
    };
    updateModelSuggestions(providerSelect.value);
    providerSelect.addEventListener('change', () => updateModelSuggestions(providerSelect.value));
    const reasoning = select(
      [['auto', '自动'], ['minimal', '最低'], ['low', '低'], ['medium', '中'], ['high', '高']],
      config.agent?.default_reasoning || 'auto',
    );
    const maxTokens = numberInput(config.agent?.max_output_tokens || 4096, { min: 1, max: 131072 });
    const grid = el('div', 'settings-grid');
    grid.append(
      field('默认提供商', providerSelect, '新建模型节点时的默认选择。'),
      field('默认模型 / 接入点', modelInput, '可从下方提供商卡片「获取可用模型」，或直接输入；火山引擎通常填写 ep-... 接入点 ID。'),
      field('默认思考强度', reasoning, '不同厂商自动映射到 reasoning_effort / enable_thinking / thinking。'),
      field('默认最大输出 Token', maxTokens),
    );
    grid.appendChild(modelList);
    const security = el('div', 'security-note');
    security.innerHTML = '<svg class="icon"><use href="#i-shield"></use></svg><span><strong>密钥只加密保存，不进入配置。</strong> 使用 Windows DPAPI（当前用户）写入 <code>secrets.bin</code>，保存后注入当前进程环境变量；界面只显示掩码。config.json、模板、日志都不会包含明文 Key。</span>';
    const actions = el('div', 'settings-actions');
    actions.appendChild(button('保存默认模型设置', 'btn primary', async () => {
      await this.saveConfig((candidate) => {
        candidate.agent = candidate.agent || {};
        candidate.agent.default_provider = providerSelect.value;
        candidate.agent.default_model = modelInput.value.trim();
        candidate.agent.default_reasoning = reasoning.value;
        candidate.agent.max_output_tokens = clampInt(maxTokens.value, 1, 131072, 4096);
      }, '默认模型设置已保存');
    }));
    defaults.append(grid, actions);

    const defaultsCard = card(
      '默认模型',
      '模型节点会优先使用这里的默认值；每个节点仍可单独覆盖提供商、模型和思考强度。',
      defaults,
    );

    const local = el('div');
    const localGrid = el('div', 'settings-grid');
    const ollamaUrl = input('text', config.agent?.ollama_url || 'http://127.0.0.1:11434');
    const routerModel = input('text', config.agent?.ollama_router_model || '', '例如 qwen2.5:3b；留空则只用规则路由');
    const routerTimeout = numberInput(config.agent?.router_timeout || 8, { min: 1, max: 120 });
    localGrid.append(
      field('Ollama 服务地址', ollamaUrl, '默认为 http://127.0.0.1:11434；自动补全 /v1 兼容路径。'),
      field('本地路由模型', routerModel, '智能路由用它判断请求复杂度；本地不可用时自动降级到规则与默认 API。'),
      field('路由探测超时（秒）', routerTimeout, '健康检查与本地判断的总超时，建议 5–15 秒。'),
    );
    const localActions = el('div', 'settings-actions');
    localActions.appendChild(button('保存本地模型设置', 'btn primary', async () => {
      await this.saveConfig((candidate) => {
        candidate.agent = candidate.agent || {};
        candidate.agent.ollama_url = ollamaUrl.value.trim() || 'http://127.0.0.1:11434';
        candidate.agent.ollama_router_model = routerModel.value.trim();
        candidate.agent.router_timeout = clampInt(routerTimeout.value, 1, 120, 8);
      }, '本地模型设置已保存');
    }));
    local.append(localGrid, localActions);
    const localCard = card(
      '本地模型（Ollama）',
      '无需 API Key。填写服务地址后可拉取本地模型，并通过智能路由节点在本地与云端之间分发请求。',
      local,
    );

    const list = el('div', 'provider-list');
    for (const provider of providerData) {
      list.appendChild(this.providerCard(provider, {
        onUseModel: (model) => {
          providerSelect.value = provider.id;
          updateModelSuggestions(provider.id);
          modelInput.value = model;
          modelInput.focus();
          modelInput.scrollIntoView({ block: 'center', behavior: 'smooth' });
          this.notify(`已填入默认模型：${provider.name} / ${model}。点击「保存默认模型设置」后生效。`, 'info');
        },
      }));
    }
    const listCard = card(
      'API 密钥与本地服务',
      '支持 DeepSeek、Kimi、通义千问、GLM、火山引擎、OpenAI 兼容接口与本地 Ollama。',
      list,
    );

    wrap.append(this.providerBalanceCard(providerData), security.cloneNode(true), defaultsCard, localCard, listCard);
    return wrap;
  }

  providerCard(provider, { onUseModel } = {}) {
    const node = el('div', `provider-card${provider.configured ? ' configured' : ''}`);
    const head = el('div', 'provider-head');
    const logo = el('div', 'provider-logo', provider.name.slice(0, 2).toUpperCase());
    const copy = el('div', 'provider-copy');
    copy.appendChild(el('strong', '', provider.name));
    copy.appendChild(el('span', '', `${provider.vendor} · ${provider.note || ''}`));
    const status = el('div', `provider-status${provider.configured ? ' ok' : ''}`);
    status.appendChild(el('span', 'dot'));
    status.appendChild(el('span', '', provider.requires_key === false
      ? '本地服务'
      : (provider.configured ? (provider.source === 'env' ? '环境变量' : '已加密保存') : '未配置')));
    head.append(logo, copy, status);

    const body = el('div', 'provider-body');
    const needsKey = provider.requires_key !== false;
    const keyInput = needsKey ? input('password', '', provider.configured ? `已配置 ${provider.masked}，留空不修改` : '粘贴 API Key') : null;
    if (keyInput) keyInput.autocomplete = 'new-password';
    const keyRow = el('div', 'key-input-row');
    if (keyInput) keyRow.appendChild(keyInput);
    let probeModel = '';
    const testButton = button('测试连通', 'btn small', async () => {
      testButton.disabled = true;
      testButton.textContent = '测试中…';
      try {
        const result = await api.testProvider(provider.id, {
          model: probeModel,
          apiKey: keyInput ? keyInput.value.trim() : '',
        });
        this.notify(`${provider.name} 连通：${result.latency_ms} ms · ${result.model || ''} · ${result.reply || 'ok'}`, 'success');
        status.className = 'provider-status ok';
        status.lastChild.textContent = '连通正常';
      } catch (error) {
        this.notify(`${provider.name} 测试失败：${error.message}`, 'error');
        status.className = 'provider-status';
        status.lastChild.textContent = '测试失败';
      } finally {
        testButton.disabled = false;
        testButton.textContent = '测试连通';
      }
    });
    if (needsKey) {
      keyRow.appendChild(testButton);
      body.appendChild(keyRow);
    } else {
      body.appendChild(el('span', 'hint', '无需 API Key；先填写上方 Ollama 服务地址，再「获取可用模型」。'));
    }

    const meta = el('div', 'provider-meta');
    for (const tag of provider.tags || []) meta.appendChild(el('span', 'provider-tag', tag));
    for (const env of provider.env_names || []) meta.appendChild(el('span', 'provider-tag env', env));
    body.appendChild(meta);
    const rawBase = provider.id === 'ollama'
      ? String(this.data.config?.agent?.ollama_url || provider.base_url)
      : provider.base_url;
    const base = rawBase.replace(/\/+$/, '');
    const endpoint = `${base}${provider.id === 'ollama' && !base.endsWith('/v1') ? '/v1' : ''}/chat/completions`;
    const suggestions = (provider.models || []).slice(0, 3).join(' / ');
    body.appendChild(el('span', 'hint', `接口：${endpoint}${suggestions ? ` · 模型建议：${suggestions}` : ' · 点击「获取可用模型」读取本地模型'}`));

    const modelsRow = el('div', 'provider-models');
    modelsRow.hidden = true;
    body.appendChild(modelsRow);

    const actions = el('div', 'provider-actions');
    const modelsButton = button('获取可用模型', 'btn small', async () => {
      modelsButton.disabled = true;
      modelsButton.textContent = '读取中…';
      try {
        const result = await api.listProviderModels(provider.id, keyInput ? keyInput.value.trim() : '');
        const names = result.models || [];
        if (!names.length) throw new Error('没有读到模型名称');
        const modelSelect = select(names.map((name) => [name, name]), probeModel || names[0]);
        modelSelect.addEventListener('change', () => {
          probeModel = modelSelect.value;
          this.notify(`测试连通将使用：${probeModel}`, 'info');
        });
        const useButton = button('设为默认', 'btn small primary', () => {
          onUseModel?.(modelSelect.value);
        });
        const note = el(
          'span',
          'hint',
          result.fallback
            ? (result.note || '该提供商未开放模型列表，已回退到内置建议。')
            : `已连通 · ${result.count} 个模型 · ${result.latency_ms} ms`,
        );
        modelsRow.replaceChildren(modelSelect, useButton, note);
        modelsRow.hidden = false;
        probeModel = modelSelect.value;
        status.className = 'provider-status ok';
        status.lastChild.textContent = result.fallback ? '内置模型列表' : `可用模型 ${result.count}`;
        this.notify(
          result.fallback ? `${provider.name}：${result.note}` : `${provider.name} 可用模型 ${result.count} 个`,
          result.fallback ? 'warning' : 'success',
        );
      } catch (error) {
        modelsRow.hidden = true;
        this.notify(`${provider.name} 获取模型失败：${error.message}`, 'error');
      } finally {
        modelsButton.disabled = false;
        modelsButton.textContent = '获取可用模型';
      }
    });
    if (needsKey) {
      actions.appendChild(button('加密保存密钥', 'btn small primary', async () => {
        const value = keyInput.value.trim();
        if (!value) {
          this.notify('请先粘贴 API Key', 'warning');
          return;
        }
        try {
          const result = await api.saveProviderKey(provider.id, value);
          keyInput.value = '';
          this.notify(result.message || `${provider.name} 密钥已加密保存`, 'success');
          await this.reload();
        } catch (error) {
          this.notify(error.message || '保存密钥失败', 'error');
        }
      }));
    }
    actions.appendChild(modelsButton);
    if (!needsKey) actions.appendChild(testButton);
    if (needsKey) {
      actions.appendChild(button('清除', 'btn small danger-text', async () => {
        const ok = await this.confirm('清除密钥', `确定清除 ${provider.name} 的本地加密密钥吗？环境变量中的密钥不会被修改。`);
        if (!ok) return;
        try {
          await api.deleteProviderKey(provider.id);
          this.notify(`${provider.name} 本地密钥已清除`, 'success');
          await this.reload();
        } catch (error) {
          this.notify(error.message || '清除失败', 'error');
        }
      }));
    }
    actions.appendChild(button(needsKey ? '获取密钥 ↗' : 'Ollama 文档 ↗', 'btn small ghost', () => window.open(provider.docs, '_blank', 'noopener')));
    body.appendChild(actions);
    node.append(head, body);
    return node;
  }

  // ------------------------------------------------------------------
  // 网络与代理
  // ------------------------------------------------------------------
  renderNetwork() {
    const config = this.data.config;
    const network = config.network || {};
    const data = this.data.network || {};
    const wrap = el('div');
    const mode = select(
      [['system', '跟随系统 / 环境变量'], ['none', '直连（不使用代理）'], ['manual', '手动代理']],
      network.proxy_mode || 'system',
    );
    const httpProxy = input('text', network.http_proxy || '', 'http://127.0.0.1:7890');
    const httpsProxy = input('text', network.https_proxy || '', 'http://127.0.0.1:7890');
    const noProxy = input('text', network.no_proxy || '127.0.0.1,localhost');
    const username = input('text', network.proxy_username || '');
    const password = input('password', '', data.password_configured ? '已加密保存，留空不修改' : '代理密码（可选）');
    const timeout = input('number', network.request_timeout || 60);
    const testUrl = input('text', 'https://www.baidu.com');
    const testResult = el('div', 'settings-note', '测试会使用当前已保存的代理配置。');

    const grid = el('div', 'settings-grid');
    grid.append(
      field('代理模式', mode, 'HTTP / 模型 / 网络检测节点共用此出口。'),
      field('请求超时（秒）', timeout),
      field('HTTP 代理', httpProxy, '仅“手动代理”模式生效。'),
      field('HTTPS 代理', httpsProxy, '可以留空，沿用 HTTP 代理。'),
      field('绕过代理', noProxy, '逗号分隔的主机名。'),
      field('代理用户名', username),
    );
    const passwordRow = el('div', 'key-input-row');
    passwordRow.appendChild(password);
    passwordRow.appendChild(button('保存密码', 'btn small', async () => {
      if (!password.value.trim()) {
        this.notify('请先输入代理密码', 'warning');
        return;
      }
      try {
        await api.saveProxyPassword(password.value.trim());
        password.value = '';
        this.notify('代理密码已加密保存', 'success');
        await this.reload();
      } catch (error) {
        this.notify(error.message || '保存代理密码失败', 'error');
      }
    }));
    passwordRow.appendChild(button('清除', 'btn small danger-text', async () => {
      try {
        await api.deleteProxyPassword();
        this.notify('代理密码已清除', 'success');
        await this.reload();
      } catch (error) {
        this.notify(error.message || '清除失败', 'error');
      }
    }));
    grid.appendChild(field('代理密码', passwordRow, 'DPAPI 加密；不写入 config.json。', true));

    const effective = el('div', 'settings-note');
    const proxies = data.effective && Object.keys(data.effective).length
      ? Object.entries(data.effective).map(([key, value]) => `${key} → ${value}`).join(' · ')
      : '当前无手动代理，使用系统/直连策略。';
    effective.textContent = `生效代理：${proxies}`;

    const testRow = el('div', 'settings-actions');
    testRow.appendChild(testUrl);
    testRow.appendChild(button('测试网络', 'btn', async () => {
      testResult.textContent = '测试中…';
      try {
        const result = await api.testNetwork(testUrl.value.trim());
        testResult.textContent = result.ok
          ? `可用 · HTTP ${result.status} · ${result.latency_ms} ms · ${result.url}`
          : `不可用 · ${result.error || `HTTP ${result.status}`} · ${result.latency_ms} ms`;
        this.notify(result.ok ? '网络可用' : '网络不可用', result.ok ? 'success' : 'error');
      } catch (error) {
        testResult.textContent = error.message || '测试失败';
        this.notify(error.message || '测试失败', 'error');
      }
    }));
    testRow.appendChild(button('保存网络设置', 'btn primary', async () => {
      await this.saveConfig((candidate) => {
        candidate.network = candidate.network || {};
        Object.assign(candidate.network, {
          proxy_mode: mode.value,
          http_proxy: httpProxy.value.trim(),
          https_proxy: httpsProxy.value.trim(),
          no_proxy: noProxy.value.trim(),
          proxy_username: username.value.trim(),
          request_timeout: Number(timeout.value) || 60,
        });
      }, '网络设置已保存');
    }));
    const gridWrap = el('div');
    gridWrap.append(grid, effective, testRow, testResult);
    wrap.appendChild(card('代理与请求', '模型、HTTP、网络检测共用一套出口；修改后立即生效，无需重启。', gridWrap));
    return wrap;
  }

  // ------------------------------------------------------------------
  // 自动化
  // ------------------------------------------------------------------
  renderAutomation() {
    const config = this.data.config;
    const automation = config.automation || {};
    const data = this.data.automation || {};
    const wrap = el('div');

    const enabled = checkboxRow(automation.enabled !== false, '启用后台触发器');
    const schedule = checkboxRow(automation.schedule_enabled !== false, '允许 schedule_trigger');
    const process = checkboxRow(automation.process_enabled !== false, '允许 process_trigger / window_trigger');
    const poll = numberInput(automation.poll_seconds || 5, { min: 1, max: 3600 });
    const grid = el('div', 'settings-grid');
    grid.append(
      field('总开关', enabled.row, '关闭后不会自动启动任何流程。', true),
      field('定时触发', schedule.row),
      field('进程 / 窗口触发', process.row),
      field('轮询间隔（秒）', poll, '默认 5 秒；过低会增加进程枚举频率。'),
    );
    const actions = el('div', 'settings-actions');
    actions.appendChild(button('保存自动化设置', 'btn primary', async () => {
      await this.saveConfig((candidate) => {
        candidate.automation = {
          ...(candidate.automation || {}),
          enabled: enabled.box.checked,
          schedule_enabled: schedule.box.checked,
          process_enabled: process.box.checked,
          poll_seconds: clampInt(poll.value, 1, 3600, 5),
        };
      }, '自动化设置已保存');
    }));
    actions.appendChild(button('立即检查一次', 'btn', async () => {
      try {
        const result = await api.checkAutomation();
        this.data.automation = result;
        this.notify('检查完成', 'success');
        this.render();
      } catch (error) {
        this.notify(error.message || '检查失败', 'error');
      }
    }));
    const summary = el('div', 'settings-note', `进程探测 ${data.running_processes || 0} 个 · 当前窗口：${data.active_window || '（未读取）'}`);
    const configBox = el('div');
    configBox.append(grid, actions, summary);

    const list = el('div');
    const triggers = data.triggers || [];
    if (!triggers.length) {
      list.appendChild(el('div', 'empty-state', '还没有带触发节点的用户模板。新建流程并拖入「定时触发 / 进程触发 / 窗口触发」，保存后这里会出现。'));
    } else {
      const head = el('div', 'trigger-row');
      head.append(el('span', '', '流程'), el('span', '', '类型'), el('span', '', '下次 / 上次'), el('span', '', '状态'));
      list.appendChild(head);
      for (const item of triggers) {
        const row = el('div', 'trigger-row');
        row.append(
          el('span', 'trigger-name', item.template_name || item.template_id),
          el('span', '', item.label || item.type),
          el('span', 'trigger-meta', item.next_at ? formatDateTime(item.next_at) : (item.last_fired ? `上次 ${formatDateTime(item.last_fired)}` : '等待条件')),
          el('span', 'trigger-meta', item.type),
        );
        list.appendChild(row);
      }
    }
    wrap.appendChild(card('触发器', '触发器扫描用户模板中的入口节点；同一模板正在运行时不会重复叠加启动。', configBox));
    wrap.appendChild(card('当前触发器', '条件满足时启动一次运行，并通过 WebSocket 通知界面。', list));
    return wrap;
  }

  // ------------------------------------------------------------------
  // 数据与存储
  // ------------------------------------------------------------------
  renderStorage() {
    const config = this.data.config;
    const storage = this.data.storage || {};
    const storageConfig = { auto_cleanup: true, retention_days: 7, max_log_mb: 10, max_upload_mb: 25, ...(config.storage || {}) };
    const wrap = el('div');
    const pathInput = input('text', storage.root || this.data.meta?.data_dir || '');
    pathInput.spellcheck = false;
    const pathRow = el('div', 'path-row');
    pathRow.appendChild(pathInput);
    const buttons = el('div', 'path-actions');
    buttons.appendChild(button('选择目录…', 'btn small', async () => {
      const bridge = window.pywebview?.api;
      if (!bridge?.choose_directory) {
        this.notify('当前环境不支持目录选择，请直接输入绝对路径', 'warning');
        return;
      }
      try {
        const selected = await bridge.choose_directory();
        if (selected) pathInput.value = selected;
      } catch (error) {
        this.notify(error.message || '选择目录失败', 'error');
      }
    }));
    buttons.appendChild(button('打开当前目录', 'btn small', async () => {
      try {
        await window.pywebview?.api?.open_data_dir?.();
      } catch (error) {
        this.notify(error.message || '打开目录失败', 'error');
      }
    }));
    buttons.appendChild(button('迁移并切换', 'btn small', async () => {
      const target = pathInput.value.trim();
      if (!target) return this.notify('请填写目标目录', 'warning');
      const ok = await this.confirm('迁移数据目录', `将把 config、templates、nodes 复制到：\n${target}\n旧目录会保留，重启后生效。`);
      if (!ok) return;
      try {
        const result = await api.migrateStorage(target, true);
        this.notify(`已复制 ${result.copied_files || 0} 个文件，重启后生效`, 'success');
        await this.reload();
      } catch (error) {
        this.notify(error.message || '迁移失败', 'error');
      }
    }));
    buttons.appendChild(button('恢复默认目录', 'btn small ghost', async () => {
      const target = storage.default_root;
      if (!target) return;
      const ok = await this.confirm('恢复默认数据目录', `将把当前数据复制回默认目录：\n${target}\n重启后生效。`);
      if (!ok) return;
      try {
        await api.migrateStorage(target, true);
        this.notify('已切换回默认目录，重启后生效', 'success');
        await this.reload();
      } catch (error) {
        this.notify(error.message || '迁移失败', 'error');
      }
    }));

    const pathBlock = el('div');
    pathBlock.append(pathRow, buttons);
    pathBlock.appendChild(el('div', 'hint', `默认目录：${storage.default_root || 'C:\\Users\\<用户名>\\AppData\\Roaming\\FlowOrder'}。自定义目录会写入固定位置的 location.json 指针；迁移采用复制，旧目录不自动删除。`));

    const stats = el('div', 'stats-grid');
    const items = [
      ['总计', storage.total_bytes],
      ['日志', storage.sections?.logs?.bytes],
      ['运行', storage.sections?.runs?.bytes],
      ['模板', storage.sections?.templates?.bytes],
      ['节点', storage.sections?.nodes?.bytes],
      ['上传 / 输出', (storage.sections?.uploads?.bytes || 0) + (storage.sections?.outputs?.bytes || 0)],
      ['知识 / 数据库', (storage.sections?.knowledge?.bytes || 0) + (storage.sections?.databases?.bytes || 0)],
      ['磁盘可用', storage.disk?.free],
    ];
    for (const [label, value] of items) {
      const item = el('div', 'stat-item');
      item.append(el('span', 'stat-label', label), el('span', 'stat-value', formatBytes(value)));
      stats.appendChild(item);
    }

    const autoCleanup = checkboxRow(Boolean(storageConfig.auto_cleanup), '启动时与后台定时自动清理');
    const retention = numberInput(storageConfig.retention_days, { min: 1, max: 365 });
    const maxLog = numberInput(storageConfig.max_log_mb, { min: 1, max: 500 });
    const maxUpload = numberInput(storageConfig.max_upload_mb, { min: 1, max: 200 });
    const cleanupOptions = el('div', 'settings-grid');
    cleanupOptions.append(
      field('自动清理', autoCleanup.row, '', true),
      field('保留天数', retention, '最小 1 天，最大 365 天；只清理 runs、轮转日志、tmp 和损坏配置备份。'),
      field('crash.log 上限（MB）', maxLog, '范围 1–500 MB。'),
      field('单文件上传上限（MB）', maxUpload, '范围 1–200 MB。'),
    );

    const cleanupResult = el('span', 'storage-note', '只清理日志 / 运行产物 / 临时文件；模板、知识库、数据库与节点永不自动删除。');
    const cleanupActions = el('div', 'settings-actions');
    cleanupActions.appendChild(button('清理数据存储', 'btn danger', async () => {
      const ok = await this.confirm('清理数据存储', `将清理：${storage.root}\n\n• runs 运行产物\n• 轮转日志\n• tmp 临时文件\n• 损坏配置备份\n\n模板、知识库、数据库与节点不会被删除。`);
      if (!ok) return;
      try {
        const response = await api.cleanupStorage(false);
        this.data.storage = response.storage;
        cleanupResult.textContent = `已清理 ${response.result?.removed_files || 0} 个文件，释放 ${formatBytes(response.result?.removed_bytes || 0)}。`;
        this.notify('数据清理完成', 'success');
        this.render();
      } catch (error) {
        cleanupResult.textContent = error.message || '清理失败';
        this.notify(error.message || '清理失败', 'error');
      }
    }));
    cleanupActions.appendChild(button('保存存储策略', 'btn primary', async () => {
      const retentionDays = clampInt(retention.value, 1, 365, 7);
      const maxLogMb = clampInt(maxLog.value, 1, 500, 10);
      const maxUploadMb = clampInt(maxUpload.value, 1, 200, 25);
      retention.value = String(retentionDays);
      maxLog.value = String(maxLogMb);
      maxUpload.value = String(maxUploadMb);
      await this.saveConfig((candidate) => {
        candidate.storage = {
          ...(candidate.storage || {}),
          auto_cleanup: autoCleanup.box.checked,
          retention_days: retentionDays,
          max_log_mb: maxLogMb,
          max_upload_mb: maxUploadMb,
        };
      }, '存储策略已保存');
    }));
    cleanupActions.appendChild(cleanupResult);

    const storageBlock = el('div');
    storageBlock.append(pathBlock, stats, cleanupOptions, cleanupActions);

    const filesList = el('div');
    const files = this.data.files || [];
    if (!files.length) {
      filesList.appendChild(el('div', 'empty-state', 'uploads / outputs 目录里还没有文件。模型、文件上传和文件输出节点产生的文件会出现在这里。'));
    } else {
      for (const file of files) {
        const row = el('div', 'node-state-row file-row');
        if (String(file.mime || '').startsWith('image/')) {
          row.appendChild(imageThumb(file.path, file.name, { tiny: true }));
        }
        row.appendChild(el('span', 'mono file-row-name', `${file.folder}/${file.name}`));
        row.appendChild(el('span', 'mono', formatBytes(file.size)));
        row.appendChild(button('下载', 'link-btn', () => window.open(`/api/files/download?path=${encodeURIComponent(file.path)}`, '_blank', 'noopener')));
        filesList.appendChild(row);
      }
    }

    wrap.appendChild(card('数据目录', '自定义数据文件夹；清理按钮只处理可再生成的运行数据。', storageBlock));
    wrap.appendChild(card('最近文件', '上传与输出目录中的文件可从这里下载。', filesList));
    return wrap;
  }

  // ------------------------------------------------------------------
  // 运行与外观
  // ------------------------------------------------------------------
  renderRuntime() {
    const config = this.data.config;
    const meta = this.data.meta || this.store.state.meta || {};
    const currentPort = meta.port;
    const port = numberInput(config.server.port, { min: 0, max: 65535 });
    const portMode = select([['fixed', '固定端口（冲突时报错）'], ['auto', '自动递增寻找']], config.server.port_mode);
    const width = numberInput(config.ui.width, { min: 900, max: 3840 });
    const height = numberInput(config.ui.height, { min: 600, max: 2160 });
    const workers = numberInput(config.executor.node_workers, { min: 1, max: 16 });
    const timeout = numberInput(config.executor.node_timeout, { min: 5, max: 3600 });
    const onError = select([['abort', '任一节点失败就中止'], ['continue', '失败节点跳过，其他分支继续']], config.executor.on_error);
    const dev = checkboxRow(Boolean(config.dev_mode), '开发模式（监听插件目录）');
    const theme = select([['dark', '深色工作台（推荐）'], ['light', '浅色纸面']], document.documentElement.dataset.theme || 'dark');

    const changedPort = Number(port.value) !== Number(currentPort) || portMode.value !== (meta.port_mode || 'fixed');
    const banner = changedPort
      ? this.restartBanner()
      : el('div', 'restart-banner', `当前运行端口：${currentPort || '未知'}。修改端口或端口模式后，重启应用生效。`);

    const grid = el('div', 'settings-grid');
    grid.append(
      field('服务端口', port, '0 表示让系统分配；建议 30000–40000。'),
      field('端口模式', portMode, '固定端口被占用时启动会失败；自动模式会递增。'),
      field('窗口宽度', width),
      field('窗口高度', height),
      field('节点并发数', workers, '单次运行最多同时执行几个节点。'),
      field('节点超时（秒）', timeout),
      field('失败策略', onError),
      field('主题', theme, '深色是默认工作台；浅色使用同一套纸白与发丝线。'),
      field('开发模式', dev.row, '生产使用建议关闭。', true),
    );
    const actions = el('div', 'settings-actions');
    actions.appendChild(button('保存运行设置', 'btn primary', async () => {
      if (!(await this.confirm('保存并重启后生效', '端口、端口模式、窗口尺寸与开发模式需要重启应用；其余设置立即生效。是否保存？'))) return;
      const result = await this.saveConfig((candidate) => {
        candidate.server.port = clampInt(port.value, 0, 65535, 0);
        candidate.server.port_mode = portMode.value;
        candidate.ui.width = clampInt(width.value, 900, 3840, 1400);
        candidate.ui.height = clampInt(height.value, 600, 2160, 800);
        candidate.executor.node_workers = clampInt(workers.value, 1, 16, 2);
        candidate.executor.node_timeout = clampInt(timeout.value, 5, 3600, 120);
        candidate.executor.on_error = onError.value;
        candidate.dev_mode = dev.box.checked;
      }, '运行设置已保存');
      if (result) {
        this.notify('端口等启动项已保存；关闭应用并重新运行 main.py 后生效', 'success');
      }
    }));
    actions.appendChild(button('切换主题', 'btn', () => {
      const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = next;
      localStorage.setItem('floworder.theme', next);
      this.render();
    }));

    const tools = el('div');
    tools.style.marginTop = '14px';
    tools.appendChild(el('h3', '', '模板导入 / 导出'));
    const toolActions = el('div', 'settings-actions');
    toolActions.appendChild(button('导入 JSON', 'btn', () => this.onImport?.()));
    toolActions.appendChild(button('导出当前模板', 'btn', () => this.onExport?.()));
    tools.appendChild(toolActions);

    const block = el('div');
    block.append(banner, grid, actions, tools);
    return card('运行、端口与外观', '端口修改会写入配置，但必须重启应用后才会换端口。', block);
  }

  // ------------------------------------------------------------------
  // 关于
  // ------------------------------------------------------------------
  renderAbout() {
    const meta = this.data.meta || {};
    const storage = this.data.storage || {};
    const wrap = el('div');
    const info = el('div', 'about-list');
    const rows = [
      ['产品', `${meta.title || '流序 FlowOrder'} ${meta.version || ''}`],
      ['Python', meta.python || '—'],
      ['平台', meta.platform || '—'],
      ['运行端口', String(meta.port || '—')],
      ['数据目录', storage.root || meta.data_dir || '—'],
      ['默认目录', storage.default_root || '—'],
      ['配置文件', storage.config_path || '—'],
      ['密钥库', this.data.providers?.storage?.encrypted ? '已创建（DPAPI 加密）' : '尚未创建'],
      ['节点类型', String(meta.node_count ?? this.store.state.manifests.length)],
      ['模板数量', String(meta.template_count ?? this.store.state.templates.length)],
      ['WebSocket', this.store.state.connection === 'online' ? '已连接' : '未连接'],
    ];
    for (const [label, value] of rows) {
      info.append(el('span', '', label), el('span', label === '数据目录' || label === '配置文件' || label === '默认目录' ? 'mono' : '', value));
    }
    const block = el('div');
    block.appendChild(info);
    block.appendChild(el('div', 'security-note', '数据只在本机 127.0.0.1 回环服务中处理；模型请求直接发往所选提供商，不经过中转。'));
    return card('关于流序', '本地优先的 Agent 工作流桌面工具。', block);
  }
}
