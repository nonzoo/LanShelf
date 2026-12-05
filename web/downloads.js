(function (global) {
  "use strict";

  const MAX_RETRIES = 5;
  const RETRY_BASE_MS = 500;
  const RETRY_CAP_MS = 5000;
  const SPEED_WINDOW_MS = 5000;
  const MAX_ZIP_ENTRIES = 1000;
  const FORBIDDEN_NAME = /[<>:"/\\|?*\x00-\x1f]/g;

  class DownloadError extends Error {
    constructor(message, { status = 0, code = "" } = {}) {
      super(message);
      this.name = "DownloadError";
      this.status = status;
      this.code = code;
    }
  }

  class DownloadAuthError extends DownloadError {
    constructor(message = "Session expired. Unlock to continue.") {
      super(message, { status: 401, code: "auth" });
      this.name = "DownloadAuthError";
    }
  }

  function abortError() {
    const error = new Error("Download cancelled");
    error.name = "AbortError";
    return error;
  }

  function isAbortError(error, signal) {
    return Boolean(signal?.aborted) || error?.name === "AbortError";
  }

  function zipName(folder) {
    const raw = typeof folder === "string" ? folder : "/";
    const leaf = raw
      .replace(/\\/g, "/")
      .replace(/\/+$/, "")
      .split("/")
      .pop();
    const safe = (leaf || "lanshelf")
      .replace(FORBIDDEN_NAME, "_")
      .replace(/^[. ]+|[. ]+$/g, "");

    return `${(safe || "lanshelf").slice(0, 80)}.zip`;
  }

  function filenameFromDisposition(value) {
    if (typeof value !== "string" || !value) return "";

    const encoded = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(value);
    if (encoded) {
      try {
        return decodeURIComponent(encoded[1].trim());
      } catch {
        // Fall through to the plain filename parameter.
      }
    }

    const quoted = /filename\s*=\s*"((?:[^"\\]|\\.)*)"/i.exec(value);
    if (quoted) {
      return quoted[1].replace(/\\(.)/g, "$1");
    }

    const plain = /filename\s*=\s*([^;]+)/i.exec(value);
    return plain ? plain[1].trim() : "";
  }

  function defaultSave(blob, name) {
    if (!global.document || typeof global.URL?.createObjectURL !== "function") {
      throw new DownloadError("This browser cannot save downloads.");
    }

    const url = global.URL.createObjectURL(blob);
    const link = global.document.createElement("a");
    link.href = url;
    link.download = name;
    link.rel = "noopener";
    link.style.display = "none";
    global.document.body.append(link);
    link.click();
    link.remove();
    global.setTimeout(() => global.URL.revokeObjectURL(url), 60000);
  }

  class DownloadManager {
    constructor({
      queue = null,
      fetchImpl = null,
      getCsrfToken = () => "",
      refreshSession = null,
      onAuthRequired = null,
      onChange = null,
      onFinished = null,
      limit = 5,
      save = null,
      now = () => global.performance?.now?.() ?? Date.now(),
    } = {}) {
      const TransferQueue = global.LanShelfTransfers?.TransferQueue;

      if (!queue && typeof TransferQueue !== "function") {
        throw new Error("LanShelfTransfers is not loaded");
      }

      this.queue = queue || new TransferQueue({ limit });

      if (typeof this.queue.subscribe === "function") {
        this.queue.subscribe(() => this._syncQueue());
      } else {
        this.queue.onChange = () => this._syncQueue();
      }

      this.fetchImpl =
        fetchImpl ||
        (typeof global.fetch === "function"
          ? global.fetch.bind(global)
          : null);
      this.getCsrfToken =
        typeof getCsrfToken === "function" ? getCsrfToken : () => "";
      this.refreshSession =
        typeof refreshSession === "function" ? refreshSession : null;
      this.onAuthRequired =
        typeof onAuthRequired === "function" ? onAuthRequired : null;
      this.onChange = typeof onChange === "function" ? onChange : null;
      this.onFinished =
        typeof onFinished === "function" ? onFinished : null;
      this.save = typeof save === "function" ? save : defaultSave;
      this.now = now;

      this.records = new Map();
      this._nextKey = 1;
      this._authNotified = false;
    }

    setLimit(limit) {
      this.queue.setLimit(limit);
    }

    enqueueZip({ paths, folder = "/", name = "" } = {}) {
      if (!Array.isArray(paths)) {
        throw new TypeError("paths must be an array");
      }

      const unique = [
        ...new Set(
          paths.filter(
            (path) => typeof path === "string" && path.length > 0,
          ),
        ),
      ];

      if (unique.length === 0) {
        throw new DownloadError("Select at least one file.");
      }
      if (unique.length > MAX_ZIP_ENTRIES) {
        throw new DownloadError(
          `At most ${MAX_ZIP_ENTRIES} files fit in one zip.`,
        );
      }

      const label =
        typeof name === "string" && name ? name : zipName(folder);

      const record = {
        queueId: null,
        name: label,
        originalName: label,
        folder: typeof folder === "string" && folder ? folder : "/",
        paths: unique,
        fileCount: unique.length,
        size: 0,
        offset: 0,
        state: "queued",
        error: null,
        authRequired: false,
        samples: [],
        speed: 0,
        eta: null,
        createdAt: this.now(),
        finishedAt: null,
      };

      const queueId = this.queue.add({
        label,
        run: ({ signal }) => this._execute(record, signal),
      });

      record.queueId = queueId;
      this.records.set(queueId, record);
      this._notify();
      return queueId;
    }

    cancel(queueId) {
      const record = this.records.get(queueId);
      if (
        !record ||
        !["queued", "active"].includes(record.state)
      ) {
        return false;
      }

      record.state = "cancelled";
      record.error = null;
      record.speed = 0;
      record.eta = null;
      const cancelled = this.queue.cancel(queueId);
      this._notify();
      return cancelled;
    }

    retry(queueId) {
      const record = this.records.get(queueId);
      if (!record || !["failed", "cancelled"].includes(record.state)) {
        return false;
      }

      record.state = "queued";
      record.error = null;
      record.authRequired = false;
      record.offset = 0;
      record.size = 0;
      record.speed = 0;
      record.eta = null;
      record.samples = [];

      const retried = this.queue.retry(queueId);
      this._notify();
      return retried;
    }

    remove(queueId) {
      const record = this.records.get(queueId);
      if (!record || !["done", "cancelled", "failed"].includes(record.state)) {
        return false;
      }

      this.records.delete(queueId);
      this._notify();
      return true;
    }

    clearFinished() {
      for (const [queueId, record] of [...this.records]) {
        if (record.state === "done" || record.state === "cancelled") {
          this.records.delete(queueId);
        }
      }
      this._notify();
    }

    cancelAll() {
      for (const [queueId, record] of [...this.records]) {
        if (record.state === "queued" || record.state === "active") {
          this.cancel(queueId);
        }
      }
    }

    retryAuthFailures() {
      this._authNotified = false;

      for (const [queueId, record] of this.records) {
        if (record.state === "failed" && record.authRequired) {
          record.authRequired = false;
          record.state = "queued";
          record.error = null;
          record.offset = 0;
          record.size = 0;
          this.queue.retry(queueId);
        }
      }

      this._notify();
    }

    snapshot() {
      return [...this.records.values()].map((record) => {
        const size = record.size;
        const offset = Math.max(0, Math.min(record.offset || 0, size));

        return {
          key: record.queueId,
          queueId: record.queueId,
          name: record.name,
          originalName: record.originalName,
          kind: "zip",
          fileCount: record.fileCount,
          folder: record.folder,
          size,
          offset,
          state: record.state,
          error: record.error,
          authRequired: record.authRequired,
          percent:
            record.state === "done"
              ? 1
              : size > 0
                ? offset / size
                : 0,
          speed: record.state === "active" ? record.speed : 0,
          eta: record.state === "active" ? record.eta : null,
        };
      });
    }

    async _execute(record, signal) {
      record.state = "active";
      record.authRequired = false;
      record.error = null;
      record.speed = 0;
      record.eta = null;
      record.samples = [{ t: this.now(), bytes: 0 }];
      this._notify();

      try {
        await this._download(record, signal);
      } catch (error) {
        if (error instanceof DownloadAuthError) {
          record.authRequired = true;
        }
        if (!isAbortError(error, signal)) {
          record.error =
            error instanceof Error ? error.message : String(error);
        }
        throw error;
      }
    }

    async _download(record, signal) {
      if (!this.fetchImpl) {
        throw new DownloadError(
          "Downloads are not supported by this browser.",
        );
      }

      const body = JSON.stringify({
        paths: record.paths,
        folder: record.folder,
      });
      let attempt = 0;
      let csrfRetried = false;

      while (true) {
        this._throwIfAborted(signal);

        let response;

        try {
          response = await this.fetchImpl("/api/zip", {
            method: "POST",
            headers: this._jsonHeaders(),
            body,
            credentials: "same-origin",
            cache: "no-store",
            signal,
          });
        } catch (error) {
          if (isAbortError(error, signal)) throw abortError();
          if (attempt >= MAX_RETRIES) {
            throw new DownloadError(
              "Can't reach the server. Check the connection and retry.",
            );
          }
          await this._wait(attempt, null, signal);
          attempt += 1;
          continue;
        }

        if (response.ok) {
          this._authNotified = false;
          return await this._receive(record, response, signal);
        }

        const payload = await response.json().catch(() => null);

        if (response.status === 401) {
          this._authRequired();
          throw new DownloadAuthError();
        }

        if (
          response.status === 403 &&
          payload?.error === "invalid CSRF token" &&
          this.refreshSession &&
          !csrfRetried
        ) {
          csrfRetried = true;
          try {
            await this.refreshSession();
          } catch {
            // The download will fail with the original 403 below.
          }
          if (this.getCsrfToken()) continue;
        }

        if (
          (response.status === 429 ||
            response.status === 502 ||
            response.status === 503 ||
            response.status === 504) &&
          attempt < MAX_RETRIES
        ) {
          const retryAfter = this._retryAfter(
            response.headers.get("Retry-After"),
          );
          await this._wait(attempt, retryAfter, signal);
          attempt += 1;
          continue;
        }

        const message =
          typeof payload?.error === "string" && payload.error
            ? payload.error
            : `Download failed (${response.status}).`;

        throw new DownloadError(message, {
          status: response.status,
          code: typeof payload?.error === "string" ? payload.error : "",
        });
      }
    }

    async _receive(record, response, signal) {
      const totalHeader = Number(response.headers.get("X-LanShelf-Total"));
      const total =
        Number.isFinite(totalHeader) && totalHeader >= 0
          ? totalHeader
          : 0;
      const name =
        filenameFromDisposition(
          response.headers.get("Content-Disposition"),
        ) || record.name;

      record.name = name;
      record.size = total;
      record.offset = 0;
      record.received = 0;
      record.samples = [{ t: this.now(), bytes: 0 }];
      this._notify();

      const blob = await this._readBody(record, response, signal);

      await this.save(blob, name);

      this._complete(record);
      return true;
    }

    async _readBody(record, response, signal) {
      const type = response.headers.get("Content-Type") || "application/zip";

      if (response.body && typeof response.body.getReader === "function") {
        const reader = response.body.getReader();
        const chunks = [];
        let received = 0;

        try {
          while (true) {
            this._throwIfAborted(signal);
            const { done, value } = await reader.read();
            if (done) break;
            if (!value || value.length === 0) continue;

            chunks.push(value);
            received += value.length;
            this._syncProgress(record, received);
          }
        } catch (error) {
          try {
            await reader.cancel();
          } catch {
            // The stream is already gone.
          }
          throw error;
        } finally {
          try {
            reader.releaseLock?.();
          } catch {
            // Some browsers do not expose releaseLock.
          }
        }

        return new Blob(chunks, { type });
      }

      const blob = await response.blob();
      this._syncProgress(record, blob.size);
      return blob;
    }

    _syncProgress(record, received) {
      const target = record.size;
      const offset = target > 0 ? Math.min(received, target) : 0;
      const now = this.now();

      record.samples.push({ t: now, bytes: received });

      const cutoff = now - SPEED_WINDOW_MS;
      while (
        record.samples.length > 2 &&
        record.samples[0].t < cutoff
      ) {
        record.samples.shift();
      }

      const first = record.samples[0];
      const seconds = (now - first.t) / 1000;
      if (seconds >= 0.25) {
        const speed = (received - first.bytes) / seconds;
        if (speed > 0) {
          record.speed = speed;
          record.eta =
            target > offset ? (target - offset) / speed : 0;
        }
      }

      record.offset = offset;
      record.received = received;
      this._notify();
    }

    _complete(record) {
      record.state = "done";
      record.offset = record.size;
      record.finishedAt = this.now();
      record.speed = 0;
      record.eta = 0;
      record.error = null;
      record.authRequired = false;
      this._notify();

      if (this.onFinished) {
        try {
          this.onFinished(record);
        } catch (error) {
          console.error("DownloadManager onFinished failed", error);
        }
      }
    }

    _jsonHeaders() {
      const headers = {
        Accept: "application/zip, application/json",
        "Content-Type": "application/json",
      };
      const csrf = this.getCsrfToken();
      if (csrf) headers["X-CSRF-Token"] = csrf;
      return headers;
    }

    _retryAfter(value) {
      if (!value) return null;
      const seconds = Number(value);
      if (!Number.isFinite(seconds) || seconds < 0) return null;
      return Math.min(seconds * 1000, RETRY_CAP_MS);
    }

    _wait(attempt, retryAfter, signal) {
      const delay =
        retryAfter ??
        Math.min(RETRY_BASE_MS * 2 ** attempt, RETRY_CAP_MS);

      return new Promise((resolve, reject) => {
        const timer = global.setTimeout(() => {
          cleanup();
          resolve();
        }, delay);

        const onAbort = () => {
          global.clearTimeout(timer);
          cleanup();
          reject(abortError());
        };

        const cleanup = () => {
          signal?.removeEventListener("abort", onAbort);
        };

        if (signal?.aborted) {
          onAbort();
          return;
        }

        signal?.addEventListener("abort", onAbort, { once: true });
      });
    }

    _throwIfAborted(signal) {
      if (signal?.aborted) throw abortError();
    }

    _syncQueue() {
      const items = new Map(
        this.queue.snapshot().map((item) => [item.id, item]),
      );

      for (const [queueId, record] of this.records) {
        const item = items.get(queueId);
        if (!item) continue;

        if (item.state === "active") {
          record.state = "active";
        } else if (item.state === "queued") {
          record.state = "queued";
        } else if (item.state === "failed") {
          if (record.state !== "cancelled") {
            record.state = "failed";
            record.error = record.error || item.error;
          }
        } else if (item.state === "cancelled") {
          record.state = "cancelled";
          record.speed = 0;
          record.eta = null;
        } else if (item.state === "done") {
          if (record.state !== "done") record.state = "done";
        }
      }

      this._notify();
    }

    _authRequired() {
      if (this._authNotified) return;
      this._authNotified = true;

      if (this.onAuthRequired) {
        try {
          this.onAuthRequired();
        } catch (error) {
          console.error("DownloadManager onAuthRequired failed", error);
        }
      }
    }

    _notify() {
      if (!this.onChange) return;

      try {
        this.onChange(this.snapshot());
      } catch (error) {
        console.error("DownloadManager onChange failed", error);
      }
    }
  }

  const api = Object.freeze({
    DownloadManager,
    DownloadError,
    DownloadAuthError,
    filenameFromDisposition,
    zipName,
  });
  global.LanShelfDownload = api;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
