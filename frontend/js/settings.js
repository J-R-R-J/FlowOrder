/* 设置页：模型密钥、网络代理、自动化、存储、端口与外观。 */

import { api } from './api.js';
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
    this.bind();
  }

  bind() {
    this.nav?.addEventListener('click', (event) => {
      const tab = event.target.closest('[data-section]');
      if (tab) this.show(tab.dataset.section);
    });
    document.getElementById('btn-settings-refresh')?.addEventListener('click', () => this.reload());
  }

  async show(section = this.section) {
    this.section = section;
    for (const tab of this.nav.querySelectorAll('[data-section]')) {
      tab.classList.toggle('active', tab.dataset.section === section);
    }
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
    const views = {
      providers: () => this.renderProviders(),
      network: () => this.renderNetwork(),
      automation: () => this.renderAutomation(),
      storage: () => this.renderStorage(),
      runtime: () => this.renderRuntime(),
      about: () => this.renderAbout(),
    };
    this.root.replaceChildren((views[this.section] || views.providers)());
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
    const reasoning = select(
      [['auto', '自动'], ['minimal', '最低'], ['low', '低'], ['medium', '中'], ['high', '高']],
      config.agent?.default_reasoning || 'auto',
    );
    const maxTokens = input('number', config.agent?.max_output_tokens || 4096);
    const grid = el('div', 'settings-grid');
    grid.append(
      field('默认提供商', providerSelect, '新建模型节点时的默认选择。'),
      field('默认模型 / 接入点', modelInput, '火山引擎通常填写 ep-... 接入点 ID。'),
      field('默认思考强度', reasoning, '不同厂商自动映射到 reasoning_effort / enable_thinking / thinking。'),
      field('默认最大输出 Token', maxTokens),
    );
    const security = el('div', 'security-note');
    security.innerHTML = '<svg class="icon"><use href="#i-shield"></use></svg><span><strong>密钥只加密保存，不进入配置。</strong> 使用 Windows DPAPI（当前用户）写入 <code>secrets.bin</code>，保存后注入当前进程环境变量；界面只显示掩码。config.json、模板、日志都不会包含明文 Key。</span>';
    const actions = el('div', 'settings-actions');
    actions.appendChild(button('保存默认模型设置', 'btn primary', async () => {
      await this.saveConfig((candidate) => {
        candidate.agent = candidate.agent || {};
        candidate.agent.default_provider = providerSelect.value;
        candidate.agent.default_model = modelInput.value.trim();
        candidate.agent.default_reasoning = reasoning.value;
        candidate.agent.max_output_tokens = Number(maxTokens.value) || 4096;
      }, '默认模型设置已保存');
    }));
    defaults.append(grid, actions);

    const defaultsCard = card(
      '默认模型',
      '模型节点会优先使用这里的默认值；每个节点仍可单独覆盖提供商、模型和思考强度。',
      defaults,
    );

    const list = el('div', 'provider-list');
    for (const provider of providerData) {
      list.appendChild(this.providerCard(provider));
    }
    const listCard = card(
      'API 密钥',
      '支持 DeepSeek、Kimi、通义千问、GLM、火山引擎与 OpenAI 兼容接口。',
      list,
    );

    wrap.append(security.cloneNode(true), defaultsCard, listCard);
    return wrap;
  }

  providerCard(provider) {
    const node = el('div', `provider-card${provider.configured ? ' configured' : ''}`);
    const head = el('div', 'provider-head');
    const logo = el('div', 'provider-logo', provider.name.slice(0, 2).toUpperCase());
    const copy = el('div', 'provider-copy');
    copy.appendChild(el('strong', '', provider.name));
    copy.appendChild(el('span', '', `${provider.vendor} · ${provider.note || ''}`));
    const status = el('div', `provider-status${provider.configured ? ' ok' : ''}`);
    status.appendChild(el('span', 'dot'));
    status.appendChild(el('span', '', provider.configured ? (provider.source === 'env' ? '环境变量' : '已加密保存') : '未配置'));
    head.append(logo, copy, status);

    const body = el('div', 'provider-body');
    const keyInput = input('password', '', provider.configured ? `已配置 ${provider.masked}，留空不修改` : '粘贴 API Key');
    keyInput.autocomplete = 'new-password';
    const keyRow = el('div', 'key-input-row');
    keyRow.appendChild(keyInput);
    const testButton = button('测试连通', 'btn small', async () => {
      testButton.disabled = true;
      testButton.textContent = '测试中…';
      try {
        const result = await api.testProvider(provider.id);
        this.notify(`${provider.name} 连通：${result.latency_ms} ms · ${result.reply || 'ok'}`, 'success');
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
    keyRow.appendChild(testButton);
    body.appendChild(keyRow);

    const meta = el('div', 'provider-meta');
    for (const tag of provider.tags || []) meta.appendChild(el('span', 'provider-tag', tag));
    for (const env of provider.env_names || []) meta.appendChild(el('span', 'provider-tag env', env));
    body.appendChild(meta);
    body.appendChild(el('span', 'hint', `接口：${provider.base_url}/chat/completions · 模型建议：${(provider.models || []).slice(0, 3).join(' / ')}`));

    const actions = el('div', 'provider-actions');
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
    actions.appendChild(button('获取密钥 ↗', 'btn small ghost', () => window.open(provider.docs, '_blank', 'noopener')));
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

    const enabled = el('input'); enabled.type = 'checkbox'; enabled.checked = automation.enabled !== false;
    const schedule = el('input'); schedule.type = 'checkbox'; schedule.checked = automation.schedule_enabled !== false;
    const process = el('input'); process.type = 'checkbox'; process.checked = automation.process_enabled !== false;
    const poll = input('number', automation.poll_seconds || 5);
    const toggle = (inputEl, text) => {
      const label = el('label', 'field-check');
      label.append(inputEl, el('span', '', text));
      return label;
    };
    const grid = el('div', 'settings-grid');
    grid.append(
      field('总开关', toggle(enabled, '启用后台触发器'), '关闭后不会自动启动任何流程。', true),
      field('定时触发', toggle(schedule, '允许 schedule_trigger')),
      field('进程 / 窗口触发', toggle(process, '允许 process_trigger / window_trigger')),
      field('轮询间隔（秒）', poll, '默认 5 秒；过低会增加进程枚举频率。'),
    );
    const actions = el('div', 'settings-actions');
    actions.appendChild(button('保存自动化设置', 'btn primary', async () => {
      await this.saveConfig((candidate) => {
        candidate.automation = {
          ...(candidate.automation || {}),
          enabled: enabled.checked,
          schedule_enabled: schedule.checked,
          process_enabled: process.checked,
          poll_seconds: Number(poll.value) || 5,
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
      ['磁盘可用', storage.disk?.free],
    ];
    for (const [label, value] of items) {
      const item = el('div', 'stat-item');
      item.append(el('span', 'stat-label', label), el('span', 'stat-value', formatBytes(value)));
      stats.appendChild(item);
    }

    const autoCleanup = el('input'); autoCleanup.type = 'checkbox'; autoCleanup.checked = Boolean(storageConfig.auto_cleanup);
    const retention = input('number', storageConfig.retention_days);
    const maxLog = input('number', storageConfig.max_log_mb);
    const maxUpload = input('number', storageConfig.max_upload_mb);
    const cleanupOptions = el('div', 'settings-grid');
    const autoLabel = el('label', 'field-check');
    autoLabel.append(autoCleanup, el('span', '', '启动时与后台定时自动清理'));
    cleanupOptions.append(
      field('自动清理', autoLabel, '', true),
      field('保留天数', retention, '只清理 runs、轮转日志、tmp 和损坏配置备份。'),
      field('crash.log 上限（MB）', maxLog),
      field('单文件上传上限（MB）', maxUpload),
    );

    const cleanupResult = el('span', 'storage-note', '只清理日志 / 运行产物 / 临时文件；模板与节点永不自动删除。');
    const cleanupActions = el('div', 'settings-actions');
    cleanupActions.appendChild(button('清理数据存储', 'btn danger', async () => {
      const ok = await this.confirm('清理数据存储', `将清理：${storage.root}\n\n• runs 运行产物\n• 轮转日志\n• tmp 临时文件\n• 损坏配置备份\n\n模板与节点不会被删除。`);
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
      await this.saveConfig((candidate) => {
        candidate.storage = {
          ...(candidate.storage || {}),
          auto_cleanup: autoCleanup.checked,
          retention_days: Number(retention.value) || 7,
          max_log_mb: Number(maxLog.value) || 10,
          max_upload_mb: Number(maxUpload.value) || 25,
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
        const row = el('div', 'node-state-row');
        row.appendChild(el('span', 'mono', `${file.folder}/${file.name}`));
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
    const port = input('number', config.server.port);
    const portMode = select([['fixed', '固定端口（冲突时报错）'], ['auto', '自动递增寻找']], config.server.port_mode);
    const width = input('number', config.ui.width);
    const height = input('number', config.ui.height);
    const workers = input('number', config.executor.node_workers);
    const timeout = input('number', config.executor.node_timeout);
    const onError = select([['abort', '任一节点失败就中止'], ['continue', '失败节点跳过，其他分支继续']], config.executor.on_error);
    const dev = el('input'); dev.type = 'checkbox'; dev.checked = Boolean(config.dev_mode);
    const devLabel = el('label', 'field-check'); devLabel.append(dev, el('span', '', '开发模式（监听插件目录）'));
    const theme = select([['dark', '深色控制台（推荐）'], ['light', '浅色（交易页风格）']], document.documentElement.dataset.theme || 'dark');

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
      field('主题', theme, '深色是默认工作台；浅色沿用同一套黄色 CTA。'),
      field('开发模式', devLabel, '生产使用建议关闭。', true),
    );
    const actions = el('div', 'settings-actions');
    actions.appendChild(button('保存运行设置', 'btn primary', async () => {
      if (!(await this.confirm('保存并重启后生效', '端口、端口模式、窗口尺寸与开发模式需要重启应用；其余设置立即生效。是否保存？'))) return;
      const result = await this.saveConfig((candidate) => {
        candidate.server.port = Number(port.value) || 0;
        candidate.server.port_mode = portMode.value;
        candidate.ui.width = Number(width.value) || 1280;
        candidate.ui.height = Number(height.value) || 800;
        candidate.executor.node_workers = Number(workers.value) || 2;
        candidate.executor.node_timeout = Number(timeout.value) || 120;
        candidate.executor.on_error = onError.value;
        candidate.dev_mode = dev.checked;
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
