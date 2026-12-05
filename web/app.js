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
  authenticated: false,
  csrfToken: "",
  maxTransfers: 5,
};

const els = {
  list: document.getElementById("entries"),
  breadcrumbs: document.getElementById("breadcrumbs"),
  topbar: document.querySelector(".topbar"),
  status: document.getElementById("status"),
  empty: document.getElementById("empty"),
  main: document.querySelector("main"),
  heading: document.getElementById("page-title"),
  filter: document.getElementById("filter"),
  sort: document.getElementById("sort"),
  back: document.getElementById("back"),
  refresh: document.getElementById("refresh"),
  logout: document.getElementById("logout"),
  login: document.getElementById("login"),
  loginForm: document.getElementById("login-form"),
  loginError: document.getElementById("login-error"),
  loginSubmit: document.getElementById("login-submit"),
  pin: document.getElementById("pin"),
};

let loadToken = 0;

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
  const originalIcon = button.textContent;
  const originalLabel = button.dataset.label || "Copy link";
  button.textContent = "✓";
  button.setAttribute("aria-label", "Link copied");
  window.setTimeout(() => {
    button.textContent = originalIcon;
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

function showLogin(message = "") {
  loadToken += 1;
  state.authenticated = false;
  state.csrfToken = "";
  state.parent = null;
  state.entries = [];
  state.filter = "";
  els.filter.value = "";
  els.back.hidden = true;
  els.list.replaceChildren();
  els.list.removeAttribute("aria-busy");
  els.breadcrumbs.replaceChildren();
  els.empty.hidden = true;
  document.title = "LanShelf";
  clearStatus();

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

  return payload?.authenticated === true;;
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
      els.filter.value = "";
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
}

function renderEntry(entry) {
  const item = document.createElement("li");
  item.className = "entry";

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
  icon.textContent = iconFor(entry);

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
    chevron.textContent = "›";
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
  copy.textContent = "🔗";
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
    download.textContent = "↓";
    item.append(download);
  }

  return item;
}

function iconFor(entry) {
  if (entry.type === "dir") return "📁";

  const mime = entry.mime || "";
  const extension = entry.extension || "";

  if (mime.startsWith("image/")) return "🖼️";
  if (mime.startsWith("video/")) return "🎬";
  if (mime.startsWith("audio/")) return "🎵";
  if (mime === "application/pdf") return "📕";
  if (["zip", "7z", "rar", "tar", "gz", "bz2", "xz"].includes(extension)) {
    return "🗜️";
  }
  if (
    mime.startsWith("text/") ||
    ["md", "json", "js", "ts", "py", "html", "css", "csv"].includes(extension)
  ) {
    return "📃";
  }
  return "📄";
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
      hideLogin();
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