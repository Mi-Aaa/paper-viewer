const upload = document.querySelector("#upload");
const fileInput = document.querySelector("#pdf");
const uploadButton = upload.querySelector("button");
const uploadStatus = document.querySelector("#upload-status");
const libraryStatus = document.querySelector("#library-status");
const deleteStatus = document.querySelector("#delete-status");
const deleting = new Set();
const papers = document.querySelector("#papers");
const search = document.querySelector("#paper-search");
const sort = document.querySelector("#paper-sort");
const order = document.querySelector("#paper-order");
const nameOrder = new Intl.Collator("ja", {numeric: true, sensitivity: "base"});
const dateFormat = new Intl.DateTimeFormat("ja-JP", {dateStyle: "medium", timeStyle: "short"});
const labels = {
  queued: "待機中",
  running: "翻訳・組版中",
  complete: "閲覧データを準備中",
  failed: "翻訳に失敗",
  interrupted: "中断",
};
let selectedId = /^#([a-f0-9]{64})(?:\/[1-9][0-9]*)?$/.exec(location.hash)?.[1];
let busy = false;
let refreshVersion = 0;
let renderedLibrary = "";
let library = null;
let searchTimer;
let loadedQuery = "";

async function json(path, options) {
  const response = await fetch(path, options);
  if (!response.ok && !response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error(`読み込みに失敗しました（${response.status}）。`);
  }
  const body = await response.json();
  if (!response.ok) throw new Error(body.error);
  return body;
}

async function addPdf(file) {
  if (!file || busy) return;
  busy = true;
  refreshVersion++;
  uploadButton.disabled = true;
  fileInput.disabled = true;
  uploadStatus.textContent = "PDFを読み込んでいます…";
  try {
    const paper = await json("/api/papers", {
      method: "POST",
      headers: {"Content-Type": "application/pdf", "X-PDF-Name": encodeURIComponent(file.name)},
      body: file,
    });
    selectedId = paper.id;
    history.replaceState(null, "", "#" + paper.id);
    fileInput.value = "";
    search.value = "";
    uploadStatus.textContent = paper.status === "complete"
      ? "このPDFはマイライブラリに保存済みです。"
      : "PDFを追加しました。翻訳状況はマイライブラリで確認できます。";
  } catch (error) {
    uploadStatus.textContent = error.message;
  } finally {
    busy = false;
    uploadButton.disabled = false;
    fileInput.disabled = false;
    await refresh();
  }
}

upload.addEventListener("submit", event => {
  event.preventDefault();
  addPdf(fileInput.files[0]);
});
upload.addEventListener("dragover", event => {
  event.preventDefault();
  upload.classList.add("dragging");
});
upload.addEventListener("dragleave", () => upload.classList.remove("dragging"));
upload.addEventListener("drop", event => {
  event.preventDefault();
  upload.classList.remove("dragging");
  addPdf(event.dataTransfer.files[0]);
});

function link(text, href, download) {
  const anchor = document.createElement("a");
  anchor.textContent = text;
  anchor.href = href;
  if (download !== undefined) anchor.download = download;
  return anchor;
}

async function removePaper(paper, button) {
  const title = paper.name.replace(/\.pdf$/i, "");
  if (!window.confirm(`「${title}」を削除しますか？\nライブラリに保存した原本・日本語版・翻訳途中のデータを削除します。元に戻せません。`)) return;
  deleting.add(paper.id);
  button.disabled = true;
  deleteStatus.textContent = "論文を削除しています…";
  try {
    const {deleted} = await json(`/api/papers/${paper.id}`, {method: "DELETE"});
    refreshVersion++;
    library = library?.filter(item => item.id !== paper.id && !deleted.includes(item.id));
    for (const id of deleted) {
      try { localStorage.removeItem("paper-viewed:" + id); } catch {}
    }
    if (location.hash.slice(1).split("/")[0] === paper.id) {
      history.replaceState(null, "", location.pathname + location.search);
    }
    renderLibrary();
    deleteStatus.textContent = "論文を削除しました。";
  } catch (error) {
    deleteStatus.textContent = error.message;
  } finally {
    deleting.delete(paper.id);
    button.disabled = false;
    await refresh();
  }
}

function paperRow(paper) {
  const row = document.createElement("li");
  row.className = "paper";
  row.id = paper.id;
  const info = document.createElement("div");
  const title = document.createElement("h3");
  title.textContent = paper.name.replace(/\.pdf$/i, "") || paper.name;
  const detail = document.createElement("p");
  detail.className = "paper-status";
  const badge = document.createElement("span");
  badge.className = "paper-badge";
  badge.dataset.ready = String(paper.readerReady && !paper.skipped);
  badge.textContent = paper.readerReady ? (paper.skipped ? "一部未翻訳" : "翻訳済み")
    : paper.status === "complete" ? labels.complete
    : `翻訳未完了（${labels[paper.status] ?? "状態不明"}）`;
  detail.append(badge);
  if (paper.pages) {
    const pages = paper.readerReady ? `${paper.pages}ページ${paper.skipped ? ` · ${paper.skipped}箇所は原文表示` : ""}` : `${paper.done} / ${paper.pages}ページ完了`;
    detail.append(` ${pages}`);
  }
  const dates = document.createElement("p");
  dates.className = "paper-status paper-dates";
  dates.textContent = `追加 ${paper.addedAt ? dateFormat.format(paper.addedAt) : "不明"} · 最終閲覧 ${paper.viewedAt ? dateFormat.format(paper.viewedAt) : "履歴なし"}`;
  info.append(title, detail, dates);
  if (paper.error) {
    const error = document.createElement("p");
    error.className = "paper-status";
    error.textContent = paper.error;
    info.append(error);
  }

  const actions = document.createElement("div");
  actions.className = "paper-actions";
  const base = `/api/papers/${paper.id}`;
  if (paper.readerReady) {
    const reader = link("対訳ビューアを開く", "/index.html?paper=" + paper.id);
    reader.className = "primary";
    reader.target = "_blank";
    reader.rel = "noopener";
    reader.setAttribute("aria-label", "対訳ビューアを新しいタブで開く");
    actions.append(reader);
  }
  actions.append(link("原本PDF", base + "/original.pdf", paper.name));
  if (paper.status === "complete") {
    actions.append(link("日本語版PDF", base + "/japanese.pdf", title.textContent + "_日本語版.pdf"));
  }
  if (!["queued", "running"].includes(paper.status)) {
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove-paper";
    remove.textContent = "削除";
    remove.setAttribute("aria-label", `${title.textContent}を削除`);
    remove.disabled = deleting.has(paper.id);
    remove.addEventListener("click", () => removePaper(paper, remove));
    actions.append(remove);
  }
  row.append(info, actions);
  return row;
}

function viewedAt(id) {
  try {
    const timestamp = Number(localStorage.getItem("paper-viewed:" + id));
    return Number.isFinite(timestamp) && timestamp > 0 ? timestamp : null;
  } catch {
    return null;
  }
}

function renderLibrary() {
  if (!library || loadedQuery !== search.value.trim()) return;
  const field = sort.value;
  const sign = order.value === "desc" ? -1 : 1;
  const visible = library
    .map(paper => ({...paper, viewedAt: viewedAt(paper.id)}));
  visible.sort((a, b) => {
    const byName = nameOrder.compare(a.name, b.name) || a.id.localeCompare(b.id);
    if (field === "name") return sign * byName;
    const key = field === "added" ? "addedAt" : "viewedAt";
    if (!a[key] || !b[key]) return Number(Boolean(b[key])) - Number(Boolean(a[key])) || byName;
    return sign * (a[key] - b[key]) || byName;
  });

  const message = visible.length ? `${visible.length}件` : loadedQuery
    ? "検索条件に一致する論文がありません。" : "保存した論文はまだありません。";
  if (libraryStatus.textContent !== message) libraryStatus.textContent = message;
  const snapshot = JSON.stringify(visible);
  if (snapshot !== renderedLibrary) {
    const focusedLink = papers.contains(document.activeElement) ? document.activeElement.href : null;
    papers.replaceChildren(...visible.map(paperRow));
    papers.hidden = !visible.length;
    renderedLibrary = snapshot;
    if (focusedLink) [...papers.querySelectorAll("a")]
      .find(anchor => anchor.href === focusedLink)?.focus({preventScroll: true});
  }
  if (selectedId) {
    document.getElementById(selectedId)?.scrollIntoView({block: "nearest"});
    selectedId = null;
  }
}

async function refresh() {
  if (busy) return;
  const version = ++refreshVersion;
  const query = search.value.trim();
  try {
    const updated = await json(query ? "/api/papers?" + new URLSearchParams({q: query}) : "/api/papers");
    if (version !== refreshVersion) return;
    loadedQuery = query;
    library = updated;
    renderLibrary();
  } catch (error) {
    if (version === refreshVersion) libraryStatus.textContent = error.message;
  }
}
search.addEventListener("input", () => {
  refreshVersion++;
  clearTimeout(searchTimer);
  libraryStatus.textContent = "検索中…";
  searchTimer = setTimeout(refresh, 200);
});
sort.addEventListener("change", renderLibrary);
order.addEventListener("change", renderLibrary);
window.addEventListener("storage", renderLibrary);
window.addEventListener("pageshow", renderLibrary);
refresh();
setInterval(refresh, 2000);
