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

/** 把插件相对资源路径转成受控的 HTTP 地址；目录始终限制在插件目录内。 */
export function nodeAssetUrl(nodeId, assetPath = '') {
  const [rawPath, ...suffixParts] = String(assetPath || '').split(/([?#].*)/);
  const clean = rawPath
    .replace(/\\/g, '/')
    .split('/')
    .filter((part) => part && part !== '.')
    .map((part) => encodeURIComponent(part))
    .join('/');
  return `/api/nodes/${encodeURIComponent(nodeId)}/asset/${clean}${suffixParts.join('')}`;
}

function dirname(path) {
  const text = String(path || '').replace(/\\/g, '/');
  const index = text.lastIndexOf('/');
  return index === -1 ? '' : text.slice(0, index);
}

function resolveRelative(base, reference) {
  const text = String(reference || '').trim();
  if (!text || /^(?:[a-z][a-z0-9+.-]*:|\/\/|\/|#|data:)/i.test(text)) return '';
  const [rawPath, ...suffixParts] = text.split(/([?#].*)/);
  const merged = `${base ? `${base}/` : ''}${rawPath}`;
  const parts = [];
  for (const part of merged.replace(/\\/g, '/').split('/')) {
    if (!part || part === '.') continue;
    if (part === '..') {
      parts.pop();
      continue;
    }
    parts.push(part);
  }
  if (!parts.length) return '';
  return { path: parts.join('/'), suffix: suffixParts.join('') };
}

function rewriteCss(css, nodeId, base) {
  if (!css) return '';
  return String(css)
    .replace(/url\(\s*(['"]?)([^'")]+)\1\s*\)/gi, (whole, _quote, reference) => {
      const resolved = resolveRelative(base, reference);
      if (!resolved || typeof resolved === 'string') return whole;
      return `url("${nodeAssetUrl(nodeId, resolved.path)}${resolved.suffix}")`;
    })
    .replace(/@import\s+(['"])([^'"]+)\1/gi, (whole, _quote, reference) => {
      const resolved = resolveRelative(base, reference);
      if (!resolved || typeof resolved === 'string') return whole;
      return `@import url("${nodeAssetUrl(nodeId, resolved.path)}${resolved.suffix}")`;
    });
}

function rewriteHtml(html, nodeId, base) {
  if (!html) return '';
  if (typeof DOMParser === 'undefined') return html;
  const doc = new DOMParser().parseFromString(`<body>${html}</body>`, 'text/html');
  for (const element of doc.body.querySelectorAll('[src], [href], [poster], [srcset]')) {
    for (const attribute of ['src', 'href', 'poster']) {
      if (!element.hasAttribute(attribute)) continue;
      const resolved = resolveRelative(base, element.getAttribute(attribute));
      if (resolved && typeof resolved !== 'string') {
        element.setAttribute(attribute, `${nodeAssetUrl(nodeId, resolved.path)}${resolved.suffix}`);
      }
    }
    if (element.hasAttribute('srcset')) {
      const rewritten = element
        .getAttribute('srcset')
        .split(',')
        .map((entry) => {
          const [url, ...descriptor] = entry.trim().split(/\s+/);
          const resolved = resolveRelative(base, url);
          if (!resolved || typeof resolved === 'string') return entry.trim();
          return [`${nodeAssetUrl(nodeId, resolved.path)}${resolved.suffix}`, ...descriptor].join(' ');
        })
        .join(', ');
      element.setAttribute('srcset', rewritten);
    }
  }
  for (const style of doc.body.querySelectorAll('style')) {
    style.textContent = rewriteCss(style.textContent, nodeId, base);
  }
  for (const element of doc.body.querySelectorAll('[style*="url("]')) {
    element.setAttribute('style', rewriteCss(element.getAttribute('style'), nodeId, base));
  }
  return doc.body.innerHTML;
}

export async function mountNodeCard(host, { node, manifest, store, canvas, notify } = {}) {
  if (!hasCustomCard(manifest)) return false;
  const shadow = host.attachShadow({ mode: 'open' });
  const style = document.createElement('style');
  const container = document.createElement('div');
  container.className = 'plugin-card';
  shadow.append(style, container);
  host.dataset.cardState = 'loading';
  const card = manifest.card || {};
  const htmlBase = dirname(card.html);
  const cssBase = dirname(card.css);
  try {
    const assets = await loadAssets(manifest);
    style.textContent = `${BASE_CSS}\n${rewriteCss(assets.files?.css || '', manifest.id, cssBase)}`;
    if (assets.files?.html) {
      container.innerHTML = rewriteHtml(assets.files.html, manifest.id, htmlBase);
    }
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
        asset: (name) => nodeAssetUrl(manifest.id, name),
        assetBase: htmlBase,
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
      else if (typeof result === 'string') {
        container.innerHTML = rewriteHtml(result, manifest.id, htmlBase);
      }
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
