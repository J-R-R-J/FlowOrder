/* 插件自定义节点卡片：在 Shadow DOM 中加载 card.html / card.css / card.js。 */

import { api } from './api.js';

const BASE_CSS = `
:host {
  display: block;
  height: 100%;
  overflow: hidden;
  color: var(--text-2);
  font-family: var(--font);
  font-size: 11px;
  line-height: 1.5;
  letter-spacing: 0.002em;
}
:host *, :host *::before, :host *::after { box-sizing: border-box; }
.plugin-card { height: 100%; overflow: hidden; }
.card-error { padding: 10px 12px; color: var(--red); font-size: 10.5px; line-height: 1.5; }
`;

const assetCache = new Map();
const moduleCache = new Map();

export function hasCustomCard(manifest) {
  const card = manifest?.card;
  if (!card || typeof card !== 'object') return false;
  return Boolean(card.html || card.css || card.js);
}

export function clearCardCache() {
  assetCache.clear();
  moduleCache.clear();
}

function loadAssets(manifest) {
  const key = `${manifest.id}:${manifest.version || ''}`;
  if (!assetCache.has(key)) {
    assetCache.set(key, api.nodeCard(manifest.id).catch((error) => {
      assetCache.delete(key);
      throw error;
    }));
  }
  return assetCache.get(key);
}

async function loadModule(manifest, assets) {
  if (!assets.files?.js) return null;
  const key = `${manifest.id}:${assets.mtime || manifest.version || ''}`;
  if (moduleCache.has(key)) return moduleCache.get(key);
  const url = `/api/nodes/${encodeURIComponent(manifest.id)}/card/js?v=${encodeURIComponent(assets.mtime || manifest.version || '')}`;
  const promise = import(/* webpackIgnore: true */ url).catch((error) => {
    moduleCache.delete(key);
    throw error;
  });
  moduleCache.set(key, promise);
  return promise;
}

function createHelper() {
  const h = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };
  return { h };
}

export async function mountNodeCard(host, { node, manifest, store, canvas, notify } = {}) {
  if (!hasCustomCard(manifest)) return false;
  const shadow = host.attachShadow({ mode: 'open' });
  const style = document.createElement('style');
  const container = document.createElement('div');
  container.className = 'plugin-card';
  shadow.append(style, container);
  host.dataset.cardState = 'loading';
  try {
    const assets = await loadAssets(manifest);
    style.textContent = `${BASE_CSS}\n${assets.files?.css || ''}`;
    if (assets.files?.html) container.innerHTML = assets.files.html;
    const module = await loadModule(manifest, assets);
    const render = module?.render || module?.default;
    if (typeof render === 'function') {
      const run = store?.activeRun?.() || null;
      const context = {
        node,
        manifest,
        params: node?.params || {},
        run,
        output: run?.nodeOutputs?.[node.id] ?? null,
        html: assets.files?.html || '',
        ...createHelper(),
        sourceForPort: (port) => {
          const edge = store?.state?.edges?.find(
            (item) => item.target === node.id && item.target_port === port,
          );
          return edge ? store.nodeById(edge.source) : null;
        },
        canvas,
        store,
      };
      const result = await render(context);
      if (result instanceof Node) container.replaceChildren(result);
      else if (typeof result === 'string') container.innerHTML = result;
    }
    host.dataset.cardState = 'ready';
  } catch (error) {
    console.error(`节点卡片加载失败 ${manifest?.id}`, error);
    host.dataset.cardState = 'error';
    container.innerHTML = `<div class="card-error">卡片加载失败：${String(error.message || error)}</div>`;
    notify?.(`节点卡片加载失败：${manifest?.name || manifest?.id}`, 'error');
  }
  // 交互控件不应触发画布拖动；空白区域仍可拖动节点。
  shadow.addEventListener('pointerdown', (event) => {
    if (event.target.closest('button, a, input, select, textarea, [data-card-interactive]')) {
      event.stopPropagation();
    }
  });
  return true;
}
