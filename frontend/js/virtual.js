/* 视口虚拟滚动：只挂载可视区与缓冲区的卡片。
 *
 * 节点库可能包含数百个插件卡片，一次性创建全部 DOM 会拖慢首屏。
 * 这里按“分类标题 + 行”切成块，绝对定位并用 ResizeObserver 记录真实
 * 高度；滚动时只保留视口内及上下缓冲区的块。搜索、分类切换、窗口
 * 尺寸变化都会重建行并与滚动位置解耦。
 */

const DEFAULT_ESTIMATE = { header: 56, row: 178 };

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

export class VirtualNodeGrid {
  constructor({
    container,
    scroller,
    gap = 12,
    minColumn = 270,
    overscan = 500,
    renderBlock,
    onFocusCard,
    estimate = DEFAULT_ESTIMATE,
  }) {
    this.container = container;
    this.scroller = scroller || container.closest('.page-view') || document.scrollingElement;
    this.gap = gap;
    this.minColumn = minColumn;
    this.overscan = overscan;
    this.renderBlock = renderBlock;
    this.onFocusCard = onFocusCard;
    this.estimate = estimate;
    this.sections = [];
    this.items = [];
    this.heights = new Map();
    this.elements = new Map();
    this.columns = 1;
    this.total = 0;
    this.offsets = [];
    this.dirty = true;
    this.frame = 0;
    this.activeNode = 0;
    this.nodeIndex = new Map();
    this.pinnedKey = '';
    this.container.classList.add('library-virtual');
    this.container.setAttribute('role', 'list');
    this.container.setAttribute('aria-label', '节点库');
    this.spacer = document.createElement('div');
    this.spacer.className = 'library-virtual-spacer';
    this.container.replaceChildren(this.spacer);
    this.observer = new ResizeObserver((entries) => this.measure(entries));
    this.onScroll = () => this.schedule();
    this.onKeyDown = (event) => this.handleKey(event);
    this.onFocusIn = (event) => this.handleFocus(event);
    this.onFocusOut = (event) => {
      if (this.container.contains(event.relatedTarget)) return;
      this.pinnedKey = '';
      this.schedule();
    };
    this.scroller.addEventListener('scroll', this.onScroll, { passive: true });
    this.container.addEventListener('keydown', this.onKeyDown);
    this.container.addEventListener('focusin', this.onFocusIn);
    this.container.addEventListener('focusout', this.onFocusOut);
    this.resizeObserver = new ResizeObserver(() => this.refresh());
    this.resizeObserver.observe(this.container);
  }

  setSections(sections, { resetScroll = false } = {}) {
    this.sections = sections;
    const columns = this.measureColumns();
    const changed = columns !== this.columns;
    this.columns = columns;
    if (changed) {
      // 行高随列数变化，旧缓存不能再用；标题高度仍然有效。
      for (const key of [...this.heights.keys()]) {
        if (key.startsWith('R:')) this.heights.delete(key);
      }
    }
    this.buildItems();
    this.dirty = true;
    // 数据可能变化（重命名、插件重载），旧块不能复用。
    for (const entry of this.elements.values()) {
      this.observer.unobserve(entry.el);
      entry.el.remove();
    }
    this.elements.clear();
    if (resetScroll) {
      const scrollerRect = this.scroller.getBoundingClientRect();
      const containerRect = this.container.getBoundingClientRect();
      this.scroller.scrollTop += containerRect.top - scrollerRect.top - 12;
    }
    this.update();
  }

  refresh() {
    const columns = this.measureColumns();
    if (columns !== this.columns) {
      this.columns = columns;
      for (const key of [...this.heights.keys()]) {
        if (key.startsWith('R:')) this.heights.delete(key);
      }
    }
    this.buildItems();
    this.dirty = true;
    this.schedule();
  }

  destroy() {
    cancelAnimationFrame(this.frame);
    this.observer.disconnect();
    this.resizeObserver.disconnect();
    this.scroller.removeEventListener('scroll', this.onScroll);
    this.container.removeEventListener('keydown', this.onKeyDown);
    this.container.removeEventListener('focusin', this.onFocusIn);
    this.container.removeEventListener('focusout', this.onFocusOut);
  }

  measureColumns() {
    const width = this.container.clientWidth || this.scroller.clientWidth || 0;
    if (!width) return this.columns || 1;
    return Math.max(1, Math.floor((width + this.gap) / (this.minColumn + this.gap)));
  }

  buildItems() {
    const items = [];
    this.nodeIndex.clear();
    let index = 0;
    for (const section of this.sections) {
      items.push({
        key: `H:${section.category}`,
        kind: 'header',
        category: section.category,
        count: section.nodes.length,
        first: items.length === 0,
      });
      for (let start = 0; start < section.nodes.length; start += this.columns) {
        const nodes = section.nodes.slice(start, start + this.columns);
        const key = `R:${section.category}:${start / this.columns}`;
        items.push({ key, kind: 'row', category: section.category, nodes, columns: this.columns });
        for (const node of nodes) this.nodeIndex.set(node.id, index);
        index += nodes.length;
      }
    }
    this.items = items;
    this.heights = new Map([...this.heights].filter(([key]) => items.some((item) => item.key === key)));
    this.offsets = [];
    this.dirty = true;
  }

  estimateHeight(item) {
    return item.kind === 'header' ? this.estimate.header : this.estimate.row;
  }

  heightOf(item) {
    return this.heights.get(item.key) ?? this.estimateHeight(item);
  }

  ensureOffsets() {
    if (!this.dirty && this.offsets.length === this.items.length) return;
    const offsets = new Array(this.items.length);
    let total = 0;
    for (let i = 0; i < this.items.length; i += 1) {
      offsets[i] = total;
      total += this.heightOf(this.items[i]);
    }
    this.offsets = offsets;
    this.total = total;
    this.dirty = false;
    this.spacer.style.height = `${total}px`;
  }

  schedule() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      this.update();
    });
  }

  update() {
    if (!this.items.length || !this.container.isConnected) return;
    if (this.container.closest('.hidden')) return;
    this.ensureOffsets();
    const view = this.viewport();
    if (!view) return;
    const start = this.findStart(view.top - this.overscan);
    const end = this.findEnd(view.bottom + this.overscan);
    const visible = new Set();
    for (let i = start; i <= end; i += 1) {
      const item = this.items[i];
      if (!item) continue;
      visible.add(item.key);
      this.mount(item, this.offsets[i]);
    }
    for (const [key, entry] of this.elements) {
      if (visible.has(key) || key === this.pinnedKey) continue;
      this.observer.unobserve(entry.el);
      entry.el.remove();
      this.elements.delete(key);
    }
    this.spacer.style.height = `${this.total}px`;
  }

  viewport() {
    const scroller = this.scroller;
    if (!scroller || !this.container.isConnected) return null;
    const scrollerRect = scroller.getBoundingClientRect
      ? scroller.getBoundingClientRect()
      : { top: 0, height: window.innerHeight };
    const containerRect = this.container.getBoundingClientRect();
    if (scrollerRect.height === 0) return null;
    const top = scrollerRect.top - containerRect.top;
    return { top, bottom: top + (scroller.clientHeight || scrollerRect.height) };
  }

  findStart(y) {
    let low = 0;
    let high = this.items.length - 1;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (this.offsets[mid] + this.heightOf(this.items[mid]) < y) low = mid + 1;
      else high = mid;
    }
    return clamp(low, 0, this.items.length - 1);
  }

  findEnd(y) {
    let low = 0;
    let high = this.items.length - 1;
    while (low < high) {
      const mid = Math.ceil((low + high) / 2);
      if (this.offsets[mid] <= y) low = mid;
      else high = mid - 1;
    }
    return clamp(low, 0, this.items.length - 1);
  }

  mount(item, top) {
    let entry = this.elements.get(item.key);
    if (!entry) {
      const el = this.renderBlock(item, this.columns);
      el.classList.add('library-vblock');
      el.dataset.vkey = item.key;
      el.style.transform = `translateY(${top}px)`;
      this.container.appendChild(el);
      entry = { el, height: 0 };
      this.elements.set(item.key, entry);
      this.observer.observe(el);
    }
    entry.el.style.transform = `translateY(${top}px)`;
  }

  measure(entries) {
    let changed = false;
    for (const entry of entries) {
      const el = entry.target;
      const key = el.dataset.vkey;
      if (!key) continue;
      const height = el.getBoundingClientRect().height;
      if (!height) continue;
      const stored = this.elements.get(key);
      if (stored) stored.height = height;
      if (Math.abs((this.heights.get(key) ?? -1) - height) > 0.5) {
        this.heights.set(key, height);
        changed = true;
      }
    }
    if (changed) {
      this.dirty = true;
      this.schedule();
    }
  }

  nodeElements() {
    return [...this.container.querySelectorAll('.library-node')];
  }

  handleFocus(event) {
    const card = event.target.closest?.('.library-node');
    if (!card) return;
    const block = card.closest('.library-vblock');
    if (block) this.pinnedKey = block.dataset.vkey || '';
    const id = card.dataset.nodeType;
    if (id && this.nodeIndex.has(id)) this.activeNode = this.nodeIndex.get(id);
  }

  handleKey(event) {
    const keys = ['ArrowDown', 'ArrowUp', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    const cards = this.nodeElements();
    if (!cards.length) return;
    event.preventDefault();
    if (event.key === 'Home') this.activeNode = 0;
    else if (event.key === 'End') this.activeNode = this.nodeIndex.size - 1;
    else this.activeNode = clamp(this.activeNode + (event.key === 'ArrowDown' ? 1 : -1), 0, this.nodeIndex.size - 1);
    this.scrollToNode(this.activeNode);
  }

  scrollToNode(index) {
    const target = [...this.nodeIndex.entries()].find(([, value]) => value === index);
    if (!target) return;
    const id = target[0];
    const itemIndex = this.items.findIndex(
      (item) => item.kind === 'row' && item.nodes.some((node) => node.id === id),
    );
    if (itemIndex < 0) return;
    this.ensureOffsets();
    const top = this.offsets[itemIndex];
    const scrollerRect = this.scroller.getBoundingClientRect();
    const containerRect = this.container.getBoundingClientRect();
    const absoluteTop = this.scroller.scrollTop + (containerRect.top - scrollerRect.top) + top;
    this.scroller.scrollTop = Math.max(0, absoluteTop - 96);
    this.update();
    requestAnimationFrame(() => {
      const el = this.container.querySelector(`.library-node[data-node-type="${CSS.escape(id)}"]`);
      el?.focus({ preventScroll: true });
    });
  }
}
