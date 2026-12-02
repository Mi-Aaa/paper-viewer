import { getDocument, GlobalWorkerOptions } from "./vendor/pdfjs/legacy/build/pdf.min.mjs";

const assets = new URL("./vendor/pdfjs/", import.meta.url);
GlobalWorkerOptions.workerSrc = new URL("legacy/build/pdf.worker.min.mjs", assets).href;

export async function openPaperPdfs(base) {
  const options = {
    cMapUrl: new URL("cmaps/", assets).href,
    cMapPacked: true,
    standardFontDataUrl: new URL("standard_fonts/", assets).href,
    iccUrl: new URL("iccs/", assets).href,
    wasmUrl: new URL("wasm/", assets).href,
  };
  const original = getDocument({...options, url: base + "/original.pdf"});
  const japanese = getDocument({...options, url: base + "/japanese.pdf"});
  try {
    const [en, ja] = await Promise.all([original.promise, japanese.promise]);
    return {en, ja};
  } catch (error) {
    await Promise.allSettled([original.destroy(), japanese.destroy()]);
    throw error;
  }
}

const NEARBY_PAGES = 2;
const MEBIBYTE = 1024 * 1024;

function paneBudget() {
  const memory = navigator.deviceMemory;
  if (memory && memory <= 4) return 48 * MEBIBYTE;
  return (memory >= 8 ? 128 : 96) * MEBIBYTE;
}

function bitmapWidth(width, aspect, dpr) {
  const maxEdge = Math.max(width, width / aspect);
  return Math.max(1, Math.round(width * Math.min(dpr, 4096 / maxEdge)));
}

function isMissing(state) {
  return state.canvas?.width !== state.width && state.failedWidth !== state.width;
}

export function observePdfPages(pdf, pageNodes, scrollViewport, dimensions, prepareText) {
  const budget = paneBudget();
  const states = pageNodes.map((element, index) => ({
    element,
    index,
    surface: element.firstElementChild,
    aspect: dimensions[index].width / dimensions[index].height,
  }));
  const byElement = new Map(states.map(state => [state.element, state]));
  const visible = new Set();
  const cache = new Set();
  let cacheBytes = 0;
  let priority = [];
  let canKeepAll = false;
  let movingDown = true;
  let lastTop = scrollViewport().scrollTop;
  let active = null;
  let idleTimer;
  let measuredWidth;
  let measuredDpr;

  function release(state) {
    const {canvas} = state;
    if (!canvas) return;
    cacheBytes -= canvas.width * canvas.height * 4;
    canvas.remove();
    canvas.width = canvas.height = 0;
    state.canvas = null;
    cache.delete(state);
  }

  function trimCache() {
    if (cacheBytes <= budget) return;
    const protectedPages = new Set(priority);
    for (const state of cache) {
      if (cacheBytes <= budget) break;
      if (!protectedPages.has(state)) release(state);
    }
  }

  async function render(state) {
    const job = {state, width: state.width, task: null};
    active = job;
    let canvas;
    try {
      const page = await pdf.getPage(state.index + 1);
      if (active !== job) return;
      const intrinsic = page.getViewport({scale: 1});
      const viewport = page.getViewport({scale: job.width / intrinsic.width});
      canvas = document.createElement("canvas");
      canvas.width = job.width;
      canvas.height = Math.ceil(viewport.height);
      job.task = page.render({canvas, viewport});
      await job.task.promise;
      if (active !== job) return;

      prepareText(state.index);
      release(state);
      state.surface.replaceChildren(canvas);
      state.canvas = canvas;
      cache.add(state);
      cacheBytes += canvas.width * canvas.height * 4;
      trimCache();
    } catch (error) {
      if (active !== job || error.name === "RenderingCancelledException") return;
      state.failedWidth = job.width;
      if (!state.canvas) state.surface.textContent = "このページを表示できませんでした。";
      console.error("PDF page rendering failed", error);
    } finally {
      if (canvas && state.canvas !== canvas) canvas.width = canvas.height = 0;
      if (active === job) {
        active = null;
        schedule();
      }
    }
  }

  function schedule() {
    clearTimeout(idleTimer);
    if (!priority.length) return;
    const next = priority.find(isMissing);
    if (active) {
      const stale = active.width !== active.state.width;
      const farAway = !priority.includes(active.state) && (!canKeepAll || next);
      const visibleWaiting = visible.has(next) && !visible.has(active.state);
      if (!stale && !farAway && !visibleWaiting) return;
      active.task?.cancel();
      active = null;
    }
    if (next) {
      render(next);
    } else if (canKeepAll) {
      const remaining = states.find(isMissing);
      if (remaining) idleTimer = setTimeout(() => render(remaining), 120);
    }
  }

  function updatePriority() {
    const onScreen = [...visible].sort((a, b) => a.index - b.index);
    priority = [...onScreen];
    if (onScreen.length && measuredWidth) {
      const first = onScreen[0].index;
      const last = onScreen[onScreen.length - 1].index;
      let reserved = onScreen.reduce((sum, state) => sum + state.bytes, 0);
      for (let distance = 1; distance <= NEARBY_PAGES; distance++) {
        const ahead = states[last + distance], behind = states[first - distance];
        for (const state of movingDown ? [ahead, behind] : [behind, ahead]) {
          if (!state || reserved + state.bytes > budget) continue;
          priority.push(state);
          reserved += state.bytes;
        }
      }
    }

    // Recently viewed surfaces stay in the buffer until other pages need the space.
    for (const state of priority) {
      if (cache.delete(state)) cache.add(state);
    }
    trimCache();
    if (measuredWidth) schedule();
  }

  function updateSize() {
    const width = states[0].surface.clientWidth;
    const dpr = devicePixelRatio || 1;
    if (!width || (width === measuredWidth && dpr === measuredDpr)) return;
    measuredWidth = width;
    measuredDpr = dpr;
    let total = 0;
    for (const state of states) {
      state.width = bitmapWidth(width, state.aspect, dpr);
      state.bytes = state.width * Math.ceil(state.width / state.aspect) * 4;
      total += state.bytes;
    }
    canKeepAll = total <= budget * .9;
    updatePriority();
  }

  const resize = new ResizeObserver(updateSize);
  resize.observe(states[0].element);
  window.addEventListener("resize", updateSize);

  const intersection = new IntersectionObserver(entries => {
    const top = scrollViewport().scrollTop;
    if (top !== lastTop) movingDown = top > lastTop;
    lastTop = top;
    for (const {target, isIntersecting} of entries) {
      const state = byElement.get(target);
      if (isIntersecting) visible.add(state);
      else visible.delete(state);
    }
    updatePriority();
  });
  for (const page of pageNodes) intersection.observe(page);
}
