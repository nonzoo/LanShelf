"use strict";

const dateFormatter = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
});

const fullDateFormatter = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

const state = {
  path: "/",
  parent: null,
  breadcrumbs: [],
  entries: [],
  filter: "",
  sort: "name",
  selection: new Set(),
  authenticated: false,
  csrfToken: "",
  maxTransfers: 5,
  uploadsEnabled: true,
  transfersCollapsed: false,
  urls: {
    ip: null,
    mdns: null,
  },
};

const els = {
  list: document.getElementById("entries"),
  breadcrumbs: document.getElementById("breadcrumbs"),
  topbar: document.querySelector(".topbar"),
  status: document.getElementById("status"),
  serverUrls: document.getElementById("server-urls"),
  empty: document.getElementById("empty"),
  main: document.querySelector("main"),
  heading: document.getElementById("page-title"),
  filter: document.getElementById("filter"),
  sort: document.getElementById("sort"),
  back: document.getElementById("back"),
  upload: document.getElementById("upload"),
  fileInput: document.getElementById("file-input"),
  refresh: document.getElementById("refresh"),
  logout: document.getElementById("logout"),
  transfers: document.getElementById("transfers"),
  transferList: document.getElementById("transfer-list"),
  transfersToggle: document.getElementById("transfers-toggle"),
  transfersSummary: document.getElementById("transfers-summary"),
  transfersClear: document.getElementById("transfers-clear"),
  overallBar: document.getElementById("overall-bar"),
  selection: document.getElementById("selection"),
  selectionCount: document.getElementById("selection-count"),
  selectionAll: document.getElementById("selection-all"),
  selectionClear: document.getElementById("selection-clear"),
  selectionDownload: document.getElementById("selection-download"),
  dropzone: document.getElementById("dropzone"),
  dropFolder: document.getElementById("drop-folder"),
  conflict: document.getElementById("conflict"),
  conflictMessage: document.getElementById("conflict-message"),
  conflictAll: document.getElementById("conflict-all"),
  conflictReplace: document.getElementById("conflict-replace"),
  conflictKeep: document.getElementById("conflict-keep"),
  conflictSkip: document.getElementById("conflict-skip"),
  login: document.getElementById("login"),
  loginForm: document.getElementById("login-form"),
  loginError: document.getElementById("login-error"),
  loginSubmit: document.getElementById("login-submit"),
  pin: document.getElementById("pin"),
};

let loadToken = 0;
let transferRenderTimer = 0;
let folderRefreshTimer = 0;
let dragDepth = 0;
let conflictResolve = null;
let conflictApplyAll = "";

const transferQueue =
  window.LanShelfTransfers && window.LanShelfTransfers.TransferQueue
    ? new window.LanShelfTransfers.TransferQueue({ limit: 5 })
    : null;

const uploadManager =
  window.LanShelfUpload && transferQueue
    ? new window.LanShelfUpload.UploadManager({
        queue: transferQueue,
        getCsrfToken: () => state.csrfToken,
        refreshSession: async () => {
          await requestSession();
        },
        onAuthRequired: () => {
          if (state.authenticated) {
            showLogin("Session expired. Enter the PIN again.");
          }
        },
        onChange: () => scheduleTransferRender(),
        onFinished: (record) => scheduleFolderRefresh(record),
      })
    : null;

const downloadManager =
  window.LanShelfDownload && transferQueue
    ? new window.LanShelfDownload.DownloadManager({
        queue: transferQueue,
        getCsrfToken: () => state.csrfToken,
        refreshSession: async () => {
          await requestSession();
        },
        onAuthRequired: () => {
          if (state.authenticated) {
            showLogin("Session expired. Enter the PIN again.");
          }
        },
        onChange: () => scheduleTransferRender(),
      })
    : null;

function pathFromUrl() {
  const params = new URLSearchParams(window.location.search);
  return params.get("path") || "/";
}

function urlForPath(path) {
  return path === "/" ? "/" : `/?path=${encodeURIComponent(path)}`;
}

async function copyText(text) {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to the legacy path.
    }
  }

  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.top = "0";
  area.style.left = "-9999px";
  area.style.fontSize = "16px";
  document.body.append(area);
  area.focus();
  area.select();
  area.setSelectionRange(0, text.length);

  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch {
    copied = false;
  }
  area.remove();

  if (!copied) {
    window.prompt("Copy this link:", text);
  }
  return copied;
}

function flashCopied(button) {
  const originalIcon = button.firstElementChild;
  const originalLabel = button.dataset.label || "Copy link";
  button.replaceChildren(createIcon("check"));
  button.setAttribute("aria-label", "Link copied");
  window.setTimeout(() => {
    button.replaceChildren(originalIcon);
    button.setAttribute("aria-label", originalLabel);
  }, 1500);
}

function setStatus(message, kind) {
  els.status.textContent = message;
  els.status.dataset.kind = kind;
  els.status.hidden = false;
}

function clearStatus() {
  els.status.textContent = "";
  els.status.hidden = true;
  delete els.status.dataset.kind;
}

function renderServerUrls() {
  const entries = [];

  if (state.urls.ip) {
    entries.push(["IP", state.urls.ip]);
  }
  if (state.urls.mdns) {
    entries.push(["mDNS", state.urls.mdns]);
  }

  els.serverUrls.replaceChildren();
  els.serverUrls.hidden = entries.length === 0;
  if (entries.length === 0) {
    return;
  }

  els.serverUrls.append("Server: ");
  entries.forEach(([label, url], index) => {
    if (index > 0) {
      els.serverUrls.append(" · ");
    }

    const link = document.createElement("a");
    link.href = url;
    link.textContent = `${label}: ${url}`;
    els.serverUrls.append(link);
  });
}

function showLogin(message = "") {
  loadToken += 1;
  state.authenticated = false;
  state.csrfToken = "";
  state.parent = null;
  state.entries = [];
  state.filter = "";
  state.selection.clear();
  els.filter.value = "";
  els.back.hidden = true;
  els.list.replaceChildren();
  els.list.removeAttribute("aria-busy");
  els.breadcrumbs.replaceChildren();
  els.empty.hidden = true;
  els.selection.hidden = true;
  document.title = "LanShelf";
  clearStatus();

  if (uploadManager) uploadManager.pauseAll();
  if (downloadManager) downloadManager.cancelAll();
  closeConflict();
  hideDropzone();
  syncUploadControls();

  document.body.classList.add("is-locked");
  els.topbar.inert = true;
  els.main.inert = true;
  els.breadcrumbs.inert = true;
  els.login.hidden = false;
  els.loginError.textContent = message;
  els.loginError.hidden = !message;
  els.pin.value = "";
  els.pin.focus();
}

function hideLogin() {
  state.authenticated = true;
  document.body.classList.remove("is-locked");
  els.topbar.inert = false;
  els.main.inert = false;
  els.breadcrumbs.inert = false;
  els.login.hidden = true;
  els.loginError.textContent = "";
  els.loginError.hidden = true;
  els.pin.value = "";
  syncUploadControls();

  if (uploadManager) {
    uploadManager.retryAuthFailures();
    uploadManager.resumeAutoPaused();
  }
  if (downloadManager) downloadManager.retryAuthFailures();
}

async function requestSession() {
  const response = await fetch("/api/session", {
    headers: { Accept: "application/json" },
    cache: "no-store",
  });

  if (!response.ok) {
    throw new Error(`Session check failed (${response.status}).`);
  }

  const payload = await response.json();

  state.csrfToken =
    typeof payload?.csrf_token === "string" ? payload.csrf_token : "";
  state.maxTransfers =
    Number.isInteger(payload?.max_transfers) && payload.max_transfers > 0
      ? payload.max_transfers
      : 5;
  state.uploadsEnabled = payload?.uploads_enabled !== false;
  state.urls = {
    ip:
      typeof payload?.urls?.ip === "string"
        ? payload.urls.ip
        : null,
    mdns:
      typeof payload?.urls?.mdns === "string"
        ? payload.urls.mdns
        : null,
  };
  renderServerUrls();

  if (uploadManager) uploadManager.setLimit(state.maxTransfers);
  if (downloadManager) downloadManager.setLimit(state.maxTransfers);

  return payload?.authenticated === true;
}

async function start() {
  state.path = pathFromUrl();
  const expired =
    new URLSearchParams(window.location.search).get("expired") === "1";

  let pairingError = "";
  let pairingAttempted = false;

  const pairing = window.LanShelfPairing;
  if (pairing) {
    try {
      pairingAttempted = Boolean(pairing.tokenFromLocation());
      await pairing.consume();
    } catch (error) {
      if (error instanceof TypeError) {
        pairingError = "Can't reach the server. Is it still running?";
      } else {
        pairingError =
          error instanceof Error && error.message
            ? error.message
            : "Could not use this QR code. Enter the PIN instead.";
      }
    }
  }

  try {
    if (await requestSession()) {
      hideLogin();
      await restoreUploads();
      load(state.path, { syncUrl: true });
      return;
    }

    let message = "";
    if (pairingError) {
      message = pairingError;
    } else if (pairingAttempted) {
      message = "QR login did not complete. Enter the PIN instead.";
    } else if (expired) {
      message = "Session expired. Enter the PIN again.";
    }
    showLogin(message);
  } catch (error) {
    const message =
      error instanceof TypeError
        ? "Can't reach the server. Is it still running?"
        : "Could not check the session. Reload to try again.";
    showLogin(pairingError || message);
  }
}

async function load(path, { push = false, syncUrl = true } = {}) {
  const token = ++loadToken;
  setStatus("Loading…", "loading");
  els.list.setAttribute("aria-busy", "true");

  try {
    const response = await fetch(`/api/list?path=${encodeURIComponent(path)}`, {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      // Fall through to the status-based error below.
    }

    if (token !== loadToken) return;

    if (response.status === 401) {
      // Keep the folder the user asked for so unlocking returns there.
      state.path = path;
      showLogin("Session expired. Enter the PIN again.");
      return;
    }

    if (!response.ok) {
      const detail = payload?.error || `request failed (${response.status})`;
      throw new Error(`Could not open folder: ${detail}`);
    }

    if (!payload || !Array.isArray(payload.entries)) {
      throw new Error("Unexpected server response.");
    }

    const pathChanged = payload.path !== state.path;
    state.path = payload.path;
    state.parent = payload.parent;
    state.breadcrumbs = payload.breadcrumbs;
    state.entries = payload.entries;

    if (pathChanged) {
      state.filter = "";
      state.selection.clear();
      els.filter.value = "";
    } else {
      const files = new Set(
        state.entries
          .filter((entry) => entry.type === "file")
          .map((entry) => entry.path),
      );
      for (const selected of state.selection) {
        if (!files.has(selected)) state.selection.delete(selected);
      }
    }

    if (syncUrl) {
      if (push) {
        window.history.pushState({ path: state.path }, "", urlForPath(state.path));
      } else {
        window.history.replaceState({ path: state.path }, "", urlForPath(state.path));
      }
    }

    renderBreadcrumbs();
    renderEntries();
    updateBackButton();
    window.scrollTo({ top: 0 });

    if (payload.truncated) {
      setStatus(
        `This folder has more than ${payload.limit} items; only ${payload.limit} can be shown.`,
        "warning",
      );
    } else {
      clearStatus();
    }
  } catch (error) {
    if (token !== loadToken) return;
    const message =
      error instanceof TypeError
        ? "Can't reach the server. Is it still running?"
        : error.message || "Could not load this folder.";
    setStatus(message, "error");
  } finally {
    if (token === loadToken) {
      els.list.removeAttribute("aria-busy");
    }
  }
}

function navigate(path) {
  if (path === state.path) return;
  load(path, { push: true });
}

function renderBreadcrumbs() {
  els.breadcrumbs.replaceChildren();

  state.breadcrumbs.forEach((crumb, index) => {
    if (index > 0) {
      const separator = document.createElement("span");
      separator.className = "crumb-sep";
      separator.setAttribute("aria-hidden", "true");
      separator.textContent = "/";
      els.breadcrumbs.append(separator);
    }

    if (index === state.breadcrumbs.length - 1) {
      const current = document.createElement("span");
      current.className = "crumb current";
      current.setAttribute("aria-current", "page");
      current.textContent = crumb.name;
      els.breadcrumbs.append(current);
    } else {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "crumb";
      button.textContent = crumb.name;
      button.addEventListener("click", () => navigate(crumb.path));
      els.breadcrumbs.append(button);
    }
  });

  const current = state.breadcrumbs[state.breadcrumbs.length - 1];
  document.title =
    current && current.path !== "/" ? `${current.name} · LanShelf` : "LanShelf";
  els.heading.textContent =
    current && current.path !== "/"
      ? `Files in ${current.name}`
      : "LanShelf file browser";

  els.breadcrumbs.scrollLeft = els.breadcrumbs.scrollWidth;
}

function visibleEntries() {
  const needle = state.filter.trim().toLocaleLowerCase();
  const filtered = needle
    ? state.entries.filter((entry) =>
        entry.name.toLocaleLowerCase().includes(needle),
      )
    : state.entries.slice();

  filtered.sort((a, b) => {
    if (a.type !== b.type) return a.type === "dir" ? -1 : 1;

    if (state.sort === "date") {
      return (b.mtime || 0) - (a.mtime || 0);
    }

    if (state.sort === "size") {
      return (b.size || 0) - (a.size || 0);
    }

    return a.name.localeCompare(b.name, undefined, {
      sensitivity: "base",
      numeric: true,
    });
  });

  return filtered;
}

function renderEntries() {
  const entries = visibleEntries();
  els.list.replaceChildren();

  for (const entry of entries) {
    els.list.append(renderEntry(entry));
  }

  els.empty.hidden = entries.length !== 0;
  if (state.entries.length > 0 && entries.length === 0) {
    els.empty.textContent = "No items match this filter.";
  } else {
    els.empty.textContent = "This folder is empty.";
  }

  syncSelection();
}

function selectedEntries() {
  if (state.selection.size === 0) return [];

  return state.entries.filter(
    (entry) =>
      entry.type === "file" && state.selection.has(entry.path),
  );
}

function syncSelection() {
  const count = selectedEntries().length;
  els.selectionCount.textContent =
    count === 1 ? "1 file selected" : `${count} files selected`;
  els.selection.hidden = !state.authenticated || count === 0;

  const files = visibleEntries().filter((entry) => entry.type === "file");
  const allSelected =
    files.length > 0 &&
    files.every((entry) => state.selection.has(entry.path));

  els.selectionAll.textContent = allSelected ? "Select none" : "Select all";
  els.selectionAll.disabled = files.length === 0;
  els.selectionDownload.disabled = count === 0 || !downloadManager;
}

function clearSelection() {
  if (state.selection.size === 0) {
    syncSelection();
    return;
  }

  state.selection.clear();
  renderEntries();
}

function selectAllVisible() {
  const files = visibleEntries().filter((entry) => entry.type === "file");
  const allSelected =
    files.length > 0 &&
    files.every((entry) => state.selection.has(entry.path));

  if (allSelected) {
    state.selection.clear();
  } else {
    for (const entry of files) state.selection.add(entry.path);
  }

  renderEntries();
}

function downloadSelection() {
  if (!downloadManager) {
    setStatus(
      "Downloads are not available. Reload the page.",
      "error",
    );
    return;
  }

  const selected = selectedEntries();
  if (selected.length === 0) return;

  try {
    downloadManager.enqueueZip({
      paths: selected.map((entry) => entry.path),
      folder: state.path,
    });
  } catch (error) {
    setStatus(
      error instanceof Error
        ? error.message
        : "Could not start the download.",
      "error",
    );
    return;
  }

  state.transfersCollapsed = false;
  clearSelection();
  renderTransfers();
}

function renderEntry(entry) {
  const item = document.createElement("li");
  item.className = "entry";
  item.classList.toggle(
    "is-selected",
    entry.type === "file" && state.selection.has(entry.path),
  );

  if (entry.type === "file") {
    const select = document.createElement("label");
    select.className = "entry-check";

    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = state.selection.has(entry.path);
    box.setAttribute("aria-label", `Select ${entry.name}`);
    box.addEventListener("change", () => {
      if (box.checked) {
        state.selection.add(entry.path);
      } else {
        state.selection.delete(entry.path);
      }
      item.classList.toggle("is-selected", box.checked);
      syncSelection();
    });

    select.append(box);
    item.append(select);
  } else {
    const spacer = document.createElement("span");
    spacer.className = "entry-check entry-check-empty";
    spacer.setAttribute("aria-hidden", "true");
    item.append(spacer);
  }

  const main = document.createElement(entry.type === "dir" ? "button" : "a");
  main.className = "entry-main";

  if (entry.type === "dir") {
    main.type = "button";
    main.addEventListener("click", () => navigate(entry.path));
  } else if (entry.inline) {
    main.href = entry.view_url;
    main.title = `Open ${entry.name}`;
  } else {
    main.href = entry.download_url;
    main.download = entry.name;
    main.title = `Download ${entry.name}`;
  }

  const icon = document.createElement("span");
  icon.className = "entry-icon";
  icon.setAttribute("aria-hidden", "true");
  icon.append(createIcon(iconFor(entry)));

  const text = document.createElement("span");
  text.className = "entry-text";

  const name = document.createElement("span");
  name.className = "entry-name";
  name.textContent = entry.name;
  name.title = entry.name;

  const meta = document.createElement("span");
  meta.className = "entry-meta";
  fillMeta(meta, entry);

  text.append(name, meta);
  main.append(icon, text);

  if (entry.type === "dir") {
    const chevron = document.createElement("span");
    chevron.className = "chevron";
    chevron.setAttribute("aria-hidden", "true");
    chevron.append(createIcon("chevron"));
    main.append(chevron);
  }

  item.append(main);

  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "entry-copy";
  const copyLabel = `Copy link to ${entry.name}`;
  copy.title = copyLabel;
  copy.setAttribute("aria-label", copyLabel);
  copy.dataset.label = copyLabel;
  copy.append(createIcon("link"));
  copy.addEventListener("click", async () => {
    const target =
      entry.type === "dir" ? urlForPath(entry.path) : entry.view_url;
    const link = new URL(target, window.location.href).href;
    const copied = await copyText(link);
    copy.focus();
    if (copied) flashCopied(copy);
  });
  item.append(copy);

  if (entry.type === "file") {
    const download = document.createElement("a");
    download.className = "entry-download";
    download.href = entry.download_url;
    download.download = entry.name;
    download.title = `Download ${entry.name}`;
    download.setAttribute("aria-label", `Download ${entry.name}`);
    download.append(createIcon("download"));
    item.append(download);
  }

  return item;
}

function iconFor(entry) {
  if (entry.type === "dir") return "folder";

  const mime = entry.mime || "";
  const extension = entry.extension || "";

  if (mime.startsWith("image/")) return "image";
  if (mime.startsWith("video/")) return "video";
  if (mime.startsWith("audio/")) return "audio";
  if (mime === "application/pdf") return "pdf";
  if (["zip", "7z", "rar", "tar", "gz", "bz2", "xz"].includes(extension)) {
    return "archive";
  }
  if (
    mime.startsWith("text/") ||
    ["md", "json", "js", "ts", "py", "html", "css", "csv"].includes(extension)
  ) {
    return "text";
  }
  return "file";
}

const iconPaths = {
  archive: [
    "M4 4h16v16H4z",
    "M4 8h16",
    "M9 4v4",
    "M15 4v4",
    "M10 13h4v3h-4z",
  ],
  audio: [
    "M9 18V5l12-2v13",
    "M9 18a3 2 0 1 1-6 0 3 2 0 0 1 6 0z",
    "M21 16a3 2 0 1 1-6 0 3 2 0 0 1 6 0z",
  ],
  check: ["m5 12 4 4L19 6"],
  chevron: ["m9 18 6-6-6-6"],
  download: ["M12 4v12m-5-5 5 5 5-5", "M4 20h16"],
  file: ["M6 3h8l5 5v13H6z", "M14 3v6h5", "M9 13h6", "M9 17h6"],
  folder: ["M3 6h7l2 2h9v11H3z", "M3 9h18"],
  image: [
    "M3 4h18v16H3z",
    "M8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z",
    "m21 15-5-5L5 20",
  ],
  link: [
    "M10 13a5 5 0 0 0 7.1 0l3-3a5 5 0 0 0-7.1-7.1l-1.7 1.7",
    "M14 11a5 5 0 0 0-7.1 0l-3 3a5 5 0 0 0 7.1 7.1l1.7-1.7",
  ],
  pdf: [
    "M6 3h8l5 5v13H6z",
    "M14 3v6h5",
    "M8 16h1a1.5 1.5 0 0 0 0-3H8v5",
    "m12 18 1.5-5H15l1.5 5",
    "M12.5 16h3",
  ],
  text: ["M6 3h8l5 5v13H6z", "M14 3v6h5", "M9 13h6", "M9 17h6"],
  video: ["M4 6h11v12H4z", "m15 10 5-3v10l-5-3z"],
};

function createIcon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");

  for (const pathData of iconPaths[name] || iconPaths.file) {
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", pathData);
    svg.append(path);
  }

  return svg;
}

function fillMeta(meta, entry) {
  if (entry.type === "dir") {
    meta.textContent = "Folder";
    return;
  }

  const size = document.createElement("span");
  size.className = "entry-size";
  size.textContent = formatSize(entry.size);

  const date = document.createElement("span");
  date.className = "entry-date";
  date.textContent = formatDate(entry.mtime);

  meta.append(size);
  if (date.textContent) {
    const separator = document.createElement("span");
    separator.className = "entry-sep";
    separator.setAttribute("aria-hidden", "true");
    separator.textContent = "·";
    meta.append(separator, date);
    meta.title = fullDateFormatter.format(new Date(entry.mtime * 1000));
  }
}

function formatSize(bytes) {
  if (bytes === null || bytes === undefined) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = Number(bytes);
  let unit = 0;

  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }

  const digits = unit === 0 ? 0 : value >= 10 ? 1 : 2;
  return `${value.toFixed(digits)} ${units[unit]}`;
}

function formatDate(seconds) {
  if (!seconds) return "";
  return dateFormatter.format(new Date(seconds * 1000));
}

function updateBackButton() {
  els.back.hidden = !state.parent;
}

function formatSpeed(bytesPerSecond) {
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond < 1) return "";
  return `${formatSize(bytesPerSecond)}/s`;
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "";

  if (seconds < 1) return "less than a second left";
  if (seconds < 60) return `${Math.ceil(seconds)}s left`;

  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    return `${minutes}m ${Math.round(seconds % 60)}s left`;
  }

  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}m left`;
}

function syncUploadControls() {
  const canUpload =
    state.authenticated && state.uploadsEnabled && Boolean(uploadManager);

  els.upload.hidden = !canUpload;
  if (!canUpload) hideDropzone();
  renderTransfers();
}

function showDropzone() {
  els.dropFolder.textContent =
    state.path === "/" ? "this folder" : state.path;
  els.dropzone.hidden = false;
}

function hideDropzone() {
  dragDepth = 0;
  els.dropzone.hidden = true;
}

async function restoreUploads() {
  if (!uploadManager || !state.authenticated) return;

  try {
    await uploadManager.restore();
  } catch (error) {
    console.error("Could not restore uploads", error);
  }
}

function scheduleFolderRefresh(record) {
  if (!state.authenticated || record.folder !== state.path) return;

  window.clearTimeout(folderRefreshTimer);
  folderRefreshTimer = window.setTimeout(() => {
    if (state.authenticated && record.folder === state.path) {
      load(state.path, { syncUrl: false });
    }
  }, 150);
}

function scheduleTransferRender() {
  if (transferRenderTimer) return;

  transferRenderTimer = window.setTimeout(() => {
    transferRenderTimer = 0;
    renderTransfers();
  }, 120);
}

function transferItems() {
  const items = [];

  if (uploadManager) {
    for (const item of uploadManager.snapshot()) {
      items.push({ ...item, direction: "up" });
    }
  }

  if (downloadManager) {
    for (const item of downloadManager.snapshot()) {
      items.push({ ...item, direction: "down" });
    }
  }

  items.sort((a, b) => {
    const left = typeof a.queueId === "number" ? a.queueId : 0;
    const right = typeof b.queueId === "number" ? b.queueId : 0;
    return left - right;
  });

  return items;
}

function renderTransfers() {
  if ((!uploadManager && !downloadManager) || !state.authenticated) {
    els.transfers.hidden = true;
    els.transferList.replaceChildren();
    document.body.classList.remove(
      "has-transfers",
      "is-transfers-collapsed",
    );
    return;
  }

  const items = transferItems();
  const hasItems = items.length > 0;

  els.transfers.hidden = !hasItems;
  els.transfers.classList.toggle(
    "is-collapsed",
    state.transfersCollapsed,
  );
  els.transfersToggle.setAttribute(
    "aria-expanded",
    String(!state.transfersCollapsed),
  );
  document.body.classList.toggle("has-transfers", hasItems);
  document.body.classList.toggle(
    "is-transfers-collapsed",
    hasItems && state.transfersCollapsed,
  );

  if (!hasItems) {
    els.transferList.replaceChildren();
    els.transfersSummary.textContent = "";
    els.transfersClear.hidden = true;
    els.overallBar.style.width = "0%";
    return;
  }

  const counts = {
    active: 0,
    queued: 0,
    paused: 0,
    pending: 0,
    failed: 0,
    done: 0,
    cancelled: 0,
  };
  let totalSize = 0;
  let totalOffset = 0;

  for (const item of items) {
    if (item.pending) counts.pending += 1;
    else if (counts[item.state] !== undefined) counts[item.state] += 1;

    if (item.state !== "cancelled") {
      totalSize += item.size;
      totalOffset += item.offset;
    }
  }

  const finished = counts.done + counts.cancelled;
  const percent =
    totalSize > 0
      ? totalOffset / totalSize
      : items.length > 0
        ? counts.done / items.length
        : 0;

  els.overallBar.style.width = `${Math.round(percent * 100)}%`;

  const summary = [];
  if (counts.active) summary.push(`${counts.active} active`);
  if (counts.queued) summary.push(`${counts.queued} waiting`);
  if (counts.paused) summary.push(`${counts.paused} paused`);
  if (counts.pending) summary.push(`${counts.pending} to resume`);
  if (counts.failed) summary.push(`${counts.failed} failed`);
  if (counts.done) summary.push(`${counts.done} done`);
  if (counts.cancelled) summary.push(`${counts.cancelled} cancelled`);

  els.transfersSummary.textContent = summary.join(" · ");
  els.transfersClear.hidden = finished === 0;

  const scrollTop = els.transferList.scrollTop;
  const existing = new Map();

  for (const child of [...els.transferList.children]) {
    existing.set(child.dataset.key, child);
  }

  const desired = [];

  for (const item of items) {
    const key = String(item.key);
    let row = existing.get(key);

    if (!row || row.dataset.state !== item.state) {
      const replacement = renderTransfer(item);
      if (row) row.replaceWith(replacement);
      row = replacement;
    } else {
      updateTransferRow(row, item);
    }

    existing.delete(key);
    desired.push(row);
  }

  for (const stale of existing.values()) {
    stale.remove();
  }

  desired.forEach((row, index) => {
    const current = els.transferList.children[index];
    if (current !== row) {
      els.transferList.insertBefore(row, current || null);
    }
  });

  els.transferList.scrollTop = scrollTop;
}

function updateTransferRow(row, item) {
  row.dataset.state = item.state;
  row._name.textContent = item.originalName;
  row._name.title = item.originalName;
  row._percent.textContent = `${Math.round(item.percent * 100)}%`;
  row._fill.style.width = `${Math.round(item.percent * 100)}%`;
  fillTransferMeta(row._meta, item);
}

function renderTransfer(item) {
  const row = document.createElement("li");
  row.className = "transfer";
  row.dataset.state = item.state;
  row.dataset.key = String(item.key);

  const top = document.createElement("div");
  top.className = "transfer-top";

  const direction = document.createElement("span");
  direction.className = "transfer-dir";
  direction.setAttribute("aria-hidden", "true");
  direction.textContent = item.direction === "down" ? "↓" : "↑";

  const name = document.createElement("span");
  name.className = "transfer-name";
  name.textContent = item.originalName;
  name.title = item.originalName;

  const percent = document.createElement("span");
  percent.className = "transfer-percent";
  percent.textContent = `${Math.round(item.percent * 100)}%`;

  top.append(direction, name, percent);

  const bar = document.createElement("div");
  bar.className = "transfer-bar";
  bar.setAttribute("aria-hidden", "true");
  const fill = document.createElement("span");
  fill.style.width = `${Math.round(item.percent * 100)}%`;
  bar.append(fill);

  const meta = document.createElement("div");
  meta.className = "transfer-meta";
  fillTransferMeta(meta, item);

  const actions = document.createElement("div");
  actions.className = "transfer-actions";

  const addAction = (label, handler, primary = false) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    if (primary) button.className = "primary";
    button.addEventListener("click", handler);
    actions.append(button);
  };

  const manager =
    item.direction === "down" ? downloadManager : uploadManager;

  if (item.direction === "down") {
    if (item.state === "active" || item.state === "queued") {
      addAction("Cancel", () => manager?.cancel(item.queueId));
    } else if (item.state === "failed") {
      addAction("Retry", () => manager?.retry(item.queueId), true);
      addAction("Remove", () => manager?.remove(item.queueId));
    } else if (item.state === "done" || item.state === "cancelled") {
      addAction("Remove", () => manager?.remove(item.queueId));
    }
  } else if (item.state === "active" || item.state === "queued") {
    addAction("Pause", () => manager?.pause(item.queueId));
    addAction("Cancel", () => manager?.cancel(item.queueId));
  } else if (item.state === "paused") {
    addAction("Resume", () => manager?.resume(item.queueId), true);
    addAction("Cancel", () => manager?.cancel(item.queueId));
  } else if (item.state === "needs-file") {
    addAction(
      "Resume",
      () => openFilePicker(`resume:${item.uploadId}`),
      true,
    );
    addAction(
      "Discard",
      () => uploadManager?.discardPending(item.uploadId),
    );
  } else if (item.state === "failed") {
    addAction("Retry", () => manager?.retry(item.queueId), true);
    addAction("Remove", () => manager?.remove(item.queueId));
  } else if (
    item.state === "done" ||
    item.state === "cancelled"
  ) {
    addAction("Remove", () => manager?.remove(item.queueId));
  }

  row.append(top, bar, meta);
  if (actions.childElementCount > 0) row.append(actions);

  row._name = name;
  row._percent = percent;
  row._fill = fill;
  row._meta = meta;
  return row;
}

function fillTransferMeta(meta, item) {
  const addMeta = (text, className = "") => {
    if (!text) return;
    const span = document.createElement("span");
    if (className) span.className = className;
    span.textContent = text;
    meta.append(span);
  };

  meta.replaceChildren();

  if (item.state === "active") {
    addMeta(
      `${formatSize(item.offset)} of ${formatSize(item.size)}`,
    );
    addMeta(formatSpeed(item.speed));
    addMeta(formatDuration(item.eta));
  } else if (item.state === "queued") {
    addMeta(
      "Waiting for a free transfer slot. It starts automatically.",
    );
  } else if (item.state === "paused") {
    addMeta("Paused.");
  } else if (item.state === "needs-file") {
    addMeta("Select the original file to resume.");
  } else if (item.state === "failed") {
    addMeta(item.error || "Upload failed.", "transfer-error");
    if (item.authRequired) addMeta("Unlock again to continue.");
  } else if (item.state === "done") {
    if (item.direction === "down") {
      addMeta(
        item.fileCount === 1
          ? `Downloaded ${formatSize(item.size)}.`
          : `Downloaded ${item.fileCount} files ` +
            `(${formatSize(item.size)}).`,
      );
    } else {
      addMeta(`Uploaded ${formatSize(item.size)}.`);
    }

    if (item.name !== item.originalName) {
      addMeta(`Saved as ${item.name}.`);
    }
  } else if (item.state === "cancelled") {
    addMeta("Cancelled.");
  }

  if (item.folder !== state.path && item.state !== "done") {
    addMeta(
      `${item.direction === "down" ? "from" : "to"} ` +
        `${item.folder === "/" ? "home" : item.folder}`,
    );
  }
}

function askConflict(file, folder, canReplace) {
  if (conflictResolve) {
    const previous = conflictResolve;
    conflictResolve = null;
    previous("skip");
  }

  return new Promise((resolve) => {
    conflictResolve = resolve;
    els.conflictMessage.textContent =
      `"${file.name}" already exists in ` +
      `${folder === "/" ? "this folder" : folder}. ` +
      "Replace it, keep both files, or skip this one.";
    els.conflictAll.checked = false;
    els.conflictReplace.disabled = !canReplace;
    els.conflictReplace.title = canReplace
      ? ""
      : "A folder with this name already exists.";
    els.conflict.hidden = false;
    els.conflictKeep.focus();
  });
}

function closeConflict() {
  const resolve = conflictResolve;
  conflictResolve = null;
  els.conflict.hidden = true;

  if (resolve) resolve("skip");
}

function answerConflict(policy) {
  if (!conflictResolve) return;

  if (els.conflictAll.checked) {
    conflictApplyAll = policy;
  }

  const resolve = conflictResolve;
  conflictResolve = null;
  els.conflict.hidden = true;
  resolve(policy);
}

function openFilePicker(mode) {
  els.fileInput.dataset.mode = mode;
  els.fileInput.multiple = mode === "upload";
  els.fileInput.value = "";
  els.fileInput.click();
}

async function handleFiles(files) {
  if (!uploadManager) {
    setStatus("Uploads are not available. Reload the page.", "error");
    return;
  }

  if (!state.authenticated) {
    showLogin("Enter the PIN to upload files.");
    return;
  }

  if (!state.uploadsEnabled) {
    setStatus("Uploads are disabled on this server.", "warning");
    return;
  }

  const selected = files.filter(
    (file) =>
      file &&
      typeof file.name === "string" &&
      typeof file.size === "number" &&
      typeof file.slice === "function",
  );

  if (selected.length === 0) return;

  const folder = state.path;
  const existing = new Map(
    state.entries.map((entry) => [
      entry.name.toLocaleLowerCase(),
      entry,
    ]),
  );

  conflictApplyAll = "";
  state.transfersCollapsed = false;

  for (const file of selected) {
    if (!state.authenticated) break;

    const match = existing.get(file.name.toLocaleLowerCase());
    let policy = "keep";

    if (match) {
      if (
        conflictApplyAll &&
        !(conflictApplyAll === "replace" && match.type === "dir")
      ) {
        policy = conflictApplyAll;
      } else {
        policy = await askConflict(
          file,
          folder,
          match.type !== "dir",
        );
      }

      if (policy === "skip") continue;
    }

    uploadManager.enqueue(file, { folder, policy });
  }

  renderTransfers();
}

async function onFileInputChange() {
  const mode = els.fileInput.dataset.mode || "upload";
  const files = Array.from(els.fileInput.files || []);

  delete els.fileInput.dataset.mode;
  els.fileInput.value = "";

  if (files.length === 0) return;

  if (mode.startsWith("resume:")) {
    const uploadId = mode.slice("resume:".length);
    try {
      uploadManager?.resumePending(uploadId, files[0]);
      state.transfersCollapsed = false;
      renderTransfers();
    } catch (error) {
      setStatus(
        error instanceof Error ? error.message : "Could not resume upload.",
        "error",
      );
    }
    return;
  }

  await handleFiles(files);
}

els.upload.addEventListener("click", () => openFilePicker("upload"));
els.fileInput.addEventListener("change", onFileInputChange);
els.selectionAll.addEventListener("click", selectAllVisible);
els.selectionClear.addEventListener("click", clearSelection);
els.selectionDownload.addEventListener("click", downloadSelection);

els.transfersToggle.addEventListener("click", () => {
  state.transfersCollapsed = !state.transfersCollapsed;
  renderTransfers();
});

els.transfersClear.addEventListener("click", () => {
  uploadManager?.clearFinished();
  downloadManager?.clearFinished();
  renderTransfers();
});

els.conflictReplace.addEventListener("click", () => {
  answerConflict("replace");
});
els.conflictKeep.addEventListener("click", () => {
  answerConflict("keep");
});
els.conflictSkip.addEventListener("click", () => {
  answerConflict("skip");
});

els.conflict.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    event.preventDefault();
    closeConflict();
    return;
  }

  if (event.key !== "Tab") return;

  const focusable = [
    els.conflictReplace,
    els.conflictKeep,
    els.conflictSkip,
    els.conflictAll,
  ].filter((element) => !element.disabled);

  if (focusable.length === 0) return;

  const first = focusable[0];
  const last = focusable[focusable.length - 1];

  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
});

els.conflict.addEventListener("click", (event) => {
  if (event.target === els.conflict) closeConflict();
});

document.addEventListener("dragenter", (event) => {
  if (!state.authenticated || !state.uploadsEnabled) return;

  const types = Array.from(event.dataTransfer?.types || []);
  if (!types.includes("Files")) return;

  event.preventDefault();
  dragDepth += 1;
  showDropzone();
});

document.addEventListener("dragover", (event) => {
  if (els.dropzone.hidden) return;

  event.preventDefault();
  if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
});

document.addEventListener("dragleave", (event) => {
  if (els.dropzone.hidden) return;

  event.preventDefault();
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) hideDropzone();
});

document.addEventListener("drop", (event) => {
  if (els.dropzone.hidden) return;

  event.preventDefault();
  const files = Array.from(event.dataTransfer?.files || []);
  hideDropzone();

  if (files.length > 0) handleFiles(files);
});

window.addEventListener("blur", hideDropzone);

els.loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();

  const pin = els.pin.value.trim();
  if (!pin) return;

  els.loginSubmit.disabled = true;
  els.loginError.hidden = true;

  try {
    const response = await fetch("/api/login", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify({ pin }),
    });

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      // The status code still tells us whether the PIN was accepted.
    }

    if (response.ok) {
      state.csrfToken =
        typeof payload?.csrf_token === "string" ? payload.csrf_token : "";
      state.maxTransfers =
        Number.isInteger(payload?.max_transfers) && payload.max_transfers > 0
          ? payload.max_transfers
          : 5;
      state.uploadsEnabled = payload?.uploads_enabled !== false;
      if (uploadManager) uploadManager.setLimit(state.maxTransfers);
      if (downloadManager) downloadManager.setLimit(state.maxTransfers);
      hideLogin();
      await restoreUploads();
      await load(state.path, { syncUrl: true });
      if (state.authenticated) {
        els.heading.focus();
      }
      return;
    }

    if (response.status === 429) {
      const wait = payload?.retry_after;
      throw new Error(
        wait
          ? `Too many attempts. Try again in ${wait} seconds.`
          : "Too many attempts. Try again later.",
      );
    }

    if (response.status === 401) {
      throw new Error("Incorrect PIN. Try again.");
    }

    throw new Error(payload?.error || `Could not unlock (${response.status}).`);
  } catch (error) {
    const message =
      error instanceof TypeError
        ? "Can't reach the server. Is it still running?"
        : error.message || "Could not unlock.";
    showLogin(message);
  } finally {
    els.loginSubmit.disabled = false;
  }
});

els.login.addEventListener("keydown", (event) => {
  if (event.key !== "Tab") return;

  const focusable = [els.pin, els.loginSubmit].filter(
    (element) => !element.disabled,
  );
  if (focusable.length === 0) return;

  const first = focusable[0];
  const last = focusable[focusable.length - 1];

  if (focusable.length === 1) {
    event.preventDefault();
    first.focus();
  } else if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
});

els.back.addEventListener("click", () => {
  if (state.parent) navigate(state.parent);
});

els.refresh.addEventListener("click", () => {
  load(state.path, { syncUrl: false });
});

els.logout.addEventListener("click", async () => {
  els.logout.disabled = true;
  let message = "";

  try {
    const headers = { Accept: "application/json" };
    if (state.csrfToken) {
      headers["X-CSRF-Token"] = state.csrfToken;
    }

    const response = await fetch("/api/logout", {
      method: "POST",
      headers,
    });
    if (!response.ok) {
      message = "The server did not confirm the lock.";
    }
  } catch {
    message = "Could not reach the server; the session may still be active.";
  } finally {
    els.logout.disabled = false;
    state.path = "/";
    window.history.replaceState({}, "", "/");
    showLogin(message);
  }
});

els.filter.addEventListener("input", () => {
  state.filter = els.filter.value;
  renderEntries();
});

els.sort.addEventListener("change", () => {
  state.sort = els.sort.value;
  renderEntries();
});

window.addEventListener("popstate", () => {
  if (!state.authenticated) return;
  load(pathFromUrl(), { syncUrl: false });
});

start();