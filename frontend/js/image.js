/* 图片预览：缩略图与可缩放的灯箱。 */

const IMAGE_EXT = /\.(png|jpe?g|webp|gif|bmp|avif)(?:[?#].*)?$/i;

export function isImagePath(path) {
  return IMAGE_EXT.test(String(path || ""));
}

export function isPreviewablePath(path) {
  return /^(uploads|outputs)\//i.test(String(path || "").replace(/\\/g, "/"));
}

export function imagePreviewUrl(path) {
  return `/api/files/preview?path=${encodeURIComponent(String(path || ""))}`;
}

function pathOf(value) {
  if (!value || typeof value !== "object") return "";
  for (const key of ["path", "file", "file_path", "src", "url"]) {
    const item = value[key];
    if (typeof item === "string" && isImagePath(item)) return item;
  }
  return "";
}

/** 从节点输出里找出 uploads/outputs 下的图片路径。 */
export function collectImagePaths(value, limit = 8) {
  const found = [];
  const seen = new Set();
  const visit = (item, depth = 0) => {
    if (found.length >= limit || depth > 4) return;
    if (typeof item === "string") {
      if (isImagePath(item) && isPreviewablePath(item) && !seen.has(item)) {
        seen.add(item);
        found.push(item);
      }
      return;
    }
    if (Array.isArray(item)) {
      for (const child of item) visit(child, depth + 1);
      return;
    }
    if (!item || typeof item !== "object") return;
    const direct = pathOf(item);
    if (direct && isPreviewablePath(direct) && !seen.has(direct)) {
      seen.add(direct);
      found.push(direct);
    }
    for (const child of Object.values(item)) visit(child, depth + 1);
  };
  visit(value);
  return found;
}

export function imageThumb(path, caption = "", { tiny = false } = {}) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = `image-thumb${tiny ? " tiny" : ""}`;
  button.title = `${caption || path}（点击放大）`;
  const img = document.createElement("img");
  img.loading = "lazy";
  img.alt = caption || path;
  img.draggable = false;
  img.src = imagePreviewUrl(path);
  const meta = document.createElement("span");
  meta.className = "image-thumb-caption";
  meta.textContent = caption || path;
  img.addEventListener("error", () => {
    button.classList.add("broken");
    meta.textContent = "无法预览";
  });
  button.append(img, meta);
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    openImageLightbox(imagePreviewUrl(path), caption || path);
  });
  return button;
}

let active = null;

export function openImageLightbox(src, caption = "") {
  if (active) active.close();
  const overlay = document.createElement("div");
  overlay.className = "image-lightbox";
  const bar = document.createElement("div");
  bar.className = "image-lightbox-bar";
  const title = document.createElement("span");
  title.className = "image-lightbox-caption";
  title.textContent = caption;
  const actions = document.createElement("div");
  actions.className = "image-lightbox-actions";
  const zoomOut = document.createElement("button");
  zoomOut.type = "button";
  zoomOut.textContent = "−";
  zoomOut.title = "缩小";
  const reset = document.createElement("button");
  reset.type = "button";
  reset.textContent = "100%";
  reset.title = "恢复原始大小";
  const zoomIn = document.createElement("button");
  zoomIn.type = "button";
  zoomIn.textContent = "＋";
  zoomIn.title = "放大";
  const close = document.createElement("button");
  close.type = "button";
  close.className = "close";
  close.textContent = "×";
  close.title = "关闭（Esc）";
  actions.append(zoomOut, reset, zoomIn, close);
  bar.append(title, actions);
  const stage = document.createElement("div");
  stage.className = "image-lightbox-stage";
  const img = document.createElement("img");
  img.src = src;
  img.alt = caption;
  img.draggable = false;
  stage.appendChild(img);
  overlay.append(bar, stage);
  document.body.appendChild(overlay);
  document.body.classList.add("lightbox-open");

  let scale = 1;
  let x = 0;
  let y = 0;
  let dragging = false;
  let startX = 0;
  let startY = 0;
  let originX = 0;
  let originY = 0;

  const apply = () => {
    img.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
    reset.textContent = `${Math.round(scale * 100)}%`;
  };
  const zoom = (factor) => {
    scale = Math.min(8, Math.max(0.2, scale * factor));
    apply();
  };
  const closeBox = () => {
    window.removeEventListener("keydown", onKey);
    document.body.classList.remove("lightbox-open");
    overlay.remove();
    active = null;
  };
  const onKey = (event) => {
    if (event.key === "Escape") closeBox();
  };
  const onWheel = (event) => {
    event.preventDefault();
    zoom(event.deltaY < 0 ? 1.12 : 1 / 1.12);
  };
  const onPointerDown = (event) => {
    if (event.button !== 0) return;
    dragging = true;
    startX = event.clientX;
    startY = event.clientY;
    originX = x;
    originY = y;
    stage.setPointerCapture?.(event.pointerId);
    stage.classList.add("dragging");
  };
  const onPointerMove = (event) => {
    if (!dragging) return;
    x = originX + event.clientX - startX;
    y = originY + event.clientY - startY;
    apply();
  };
  const onPointerUp = (event) => {
    dragging = false;
    stage.classList.remove("dragging");
    try {
      stage.releasePointerCapture?.(event.pointerId);
    } catch {
      // 指针已经被释放。
    }
  };
  const onDoubleClick = () => {
    scale = scale > 1.05 ? 1 : 2;
    x = 0;
    y = 0;
    apply();
  };
  zoomOut.addEventListener("click", () => zoom(1 / 1.25));
  zoomIn.addEventListener("click", () => zoom(1.25));
  reset.addEventListener("click", () => {
    scale = 1;
    x = 0;
    y = 0;
    apply();
  });
  close.addEventListener("click", closeBox);
  overlay.addEventListener("click", (event) => {
    if (event.target === overlay) closeBox();
  });
  stage.addEventListener("wheel", onWheel, { passive: false });
  stage.addEventListener("pointerdown", onPointerDown);
  stage.addEventListener("pointermove", onPointerMove);
  stage.addEventListener("pointerup", onPointerUp);
  stage.addEventListener("pointercancel", onPointerUp);
  stage.addEventListener("dblclick", onDoubleClick);
  window.addEventListener("keydown", onKey);
  active = { close: closeBox };
  apply();
}
