(function (global) {
  "use strict";

  const STORAGE_KEY = "lanshelf.uploads.v1";
  const MAX_RETRIES = 5;
  const RETRY_BASE_MS = 500;
  const RETRY_CAP_MS = 5000;
  const SPEED_WINDOW_MS = 5000;
  const DEFAULT_CHUNK = 1024 * 1024;
  const MIN_CHUNK = 256 * 1024;
  const REQUEST_TIMEOUT_MS = 90 * 1000;
  const MAX_TIMEOUT_RETRIES = 1;

  function isIOSDevice() {
    const nav = global.navigator;
    if (!nav) return false;
    const ua = nav.userAgent || "";
    const platform = nav.platform || "";
    const maxTouchPoints = nav.maxTouchPoints || 0;
    return (
      /iPad|iPhone|iPod/.test(ua) ||
      (platform === "MacIntel" && maxTouchPoints > 1)
    );
  }

  class UploadError extends Error {
    constructor(message, { status = 0, code = "", offset = null } = {}) {
      super(message);
      this.name = "UploadError";
      this.status = status;
      this.code = code;
      this.offset = Number.isInteger(offset) ? offset : null;
    }
  }

  class UploadAuthError extends UploadError {
    constructor(message = "Session expired. Unlock to continue.") {
      super(message, { status: 401, code: "auth" });
      this.name = "UploadAuthError";
    }
  }

  function abortError() {
    const error = new Error("Upload paused");
    error.name = "AbortError";
    return error;
  }

  function isAbortError(error, signal) {
    return Boolean(signal?.aborted) || error?.name === "AbortError";
  }

  function safeStorage() {
    try {
      return global.localStorage || null;
    } catch {
      return null;
    }
  }

  function clampChunk(value) {
    if (!Number.isInteger(value) || value < 64 * 1024) {
      return DEFAULT_CHUNK;
    }
    return Math.min(value, 8 * 1024 * 1024);
  }

  function clampTimeout(value) {
    if (!Number.isFinite(value) || value <= 0) {
      return REQUEST_TIMEOUT_MS;
    }
    return Math.max(1, Math.floor(value));
  }

  class UploadManager {
    constructor({
      queue = null,
      fetchImpl = null,
      storage = undefined,
      getCsrfToken = () => "",
      refreshSession = null,
      onAuthRequired = null,
      onChange = null,
      onFinished = null,
      limit = isIOSDevice() ? 2 : 5,
      chunkSize = DEFAULT_CHUNK,
      requestTimeout = REQUEST_TIMEOUT_MS,
      now = () =>
        global.performance?.now?.() ?? Date.now(),
    } = {}) {
      const TransferQueue = global.LanShelfTransfers?.TransferQueue;

      if (!queue && typeof TransferQueue !== "function") {
        throw new Error("LanShelfTransfers is not loaded");
      }

      this._isIOS = isIOSDevice();
      const effectiveLimit = this._isIOS ? Math.min(limit, 2) : limit;

      this.queue =
        queue ||
        new TransferQueue({
          limit: effectiveLimit,
          onChange: () => this._syncQueue(),
        });

      if (queue && this._isIOS && typeof this.queue.setLimit === "function") {
        this.queue.setLimit(effectiveLimit);
      }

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
      this.storage = storage === undefined ? safeStorage() : storage;
      this.getCsrfToken =
        typeof getCsrfToken === "function" ? getCsrfToken : () => "";
      this.refreshSession =
        typeof refreshSession === "function" ? refreshSession : null;
      this.onAuthRequired =
        typeof onAuthRequired === "function" ? onAuthRequired : null;
      this.onChange = typeof onChange === "function" ? onChange : null;
      this.onFinished =
        typeof onFinished === "function" ? onFinished : null;
      this.now = now;
      this.chunkSize = clampChunk(chunkSize);
      this.requestTimeout = clampTimeout(requestTimeout);

      this.records = new Map();
      this.pending = new Map();
      this._nextKey = 1;
      this._authNotified = false;
      this._restored = false;
      this._autoPaused = new Set();

      this._wakeLock = null;
      this._wakeLockPending = false;
      this._bindLifecycle();
    }

    _bindLifecycle() {
      const doc = global.document;
      if (!doc || typeof doc.addEventListener !== "function") return;

      const handleVisibility = () => {
        if (doc.visibilityState === "visible") {
          if (this._autoPaused.size > 0) {
            this.resumeAutoPaused();
          }
          this._updateWakeLock();
        }
      };

      doc.addEventListener("visibilitychange", handleVisibility);
      if (typeof global.addEventListener === "function") {
        global.addEventListener("pageshow", handleVisibility);
        global.addEventListener("focus", handleVisibility);
      }
    }

    async _updateWakeLock() {
      const nav = global.navigator;
      const doc = global.document;
      if (!nav?.wakeLock || typeof nav.wakeLock.request !== "function") {
        return;
      }

      const hasActiveWork = [...this.records.values()].some(
        (r) => r.state === "active" || r.state === "queued",
      );

      if (hasActiveWork && doc?.visibilityState === "visible") {
        if (this._wakeLock || this._wakeLockPending) return;
        this._wakeLockPending = true;
        try {
          const lock = await nav.wakeLock.request("screen");
          this._wakeLock = lock;
          lock.addEventListener(
            "release",
            () => {
              if (this._wakeLock === lock) {
                this._wakeLock = null;
              }
            },
            { once: true },
          );
        } catch {
          // Ignore if low-power mode or permissions block wake lock
        } finally {
          this._wakeLockPending = false;
        }
      } else if (!hasActiveWork && this._wakeLock) {
        const lock = this._wakeLock;
        this._wakeLock = null;
        try {
          await lock.release();
        } catch {
          // Ignore release errors
        }
      }
    }

    setLimit(limit) {
      const effectiveLimit = this._isIOS ? Math.min(limit, 2) : limit;
      this.queue.setLimit(effectiveLimit);
    }

    enqueue(file, { folder = "/", policy = "keep" } = {}) {
      if (!file || typeof file.slice !== "function") {
        throw new TypeError("a file is required");
      }

      const record = this._makeRecord(file, folder, policy);
      return this._enqueue(record);
    }

    pause(queueId) {
      const record = this.records.get(queueId);
      if (!record || !["queued", "active"].includes(record.state)) {
        return false;
      }

      const paused = this.queue.pause(queueId);
      if (paused) record.state = "paused";
      this._notify();
      return paused;
    }

    resume(queueId) {
      const record = this.records.get(queueId);
      if (!record || record.state !== "paused") return false;

      this._autoPaused.delete(queueId);
      record.error = null;
      record.authRequired = false;
      const resumed = this.queue.resume(queueId);
      if (resumed) record.state = "queued";
      this._notify();
      return resumed;
    }

    cancel(queueId) {
      const record = this.records.get(queueId);
      if (
        !record ||
        !["queued", "active", "paused"].includes(record.state)
      ) {
        return false;
      }

      record.state = "cancelled";
      record.error = null;
      this._autoPaused.delete(queueId);
      const cancelled = this.queue.cancel(queueId);
      this._persist();
      this._notify();
      this._discardSession(record);
      return cancelled;
    }

    retry(queueId) {
      const record = this.records.get(queueId);
      if (!record || !["failed", "cancelled"].includes(record.state)) {
        return false;
      }

      if (record.state === "cancelled") {
        record.uploadId = null;
        record.offset = 0;
      }

      record.state = "queued";
      record.error = null;
      record.authRequired = false;
      record.speed = 0;
      record.eta = null;
      this._autoPaused.delete(queueId);

      const retried = this.queue.retry(queueId);
      this._notify();
      return retried;
    }

    remove(queueId) {
      const record = this.records.get(queueId);
      if (
        !record ||
        !["done", "cancelled", "failed"].includes(record.state)
      ) {
        return false;
      }

      this.records.delete(queueId);
      this._autoPaused.delete(queueId);
      if (record.uploadId) this._discardSession(record);
      this._persist();
      this._notify();
      return true;
    }

    clearFinished() {
      for (const [queueId, record] of [...this.records]) {
        if (record.state === "done" || record.state === "cancelled") {
          this.records.delete(queueId);
          this._autoPaused.delete(queueId);
        }
      }
      this._persist();
      this._notify();
    }

    pauseAll() {
      for (const [queueId, record] of this.records) {
        if (record.state === "active" || record.state === "queued") {
          if (this.pause(queueId)) this._autoPaused.add(queueId);
        }
      }
    }

    resumeAutoPaused() {
      let resumed = false;

      for (const queueId of [...this._autoPaused]) {
        this._autoPaused.delete(queueId);
        const record = this.records.get(queueId);
        if (!record || record.state !== "paused") continue;

        record.authRequired = false;
        if (this.resume(queueId)) resumed = true;
      }

      return resumed;
    }

    retryAuthFailures() {
      this._authNotified = false;

      for (const [queueId, record] of this.records) {
        if (record.state === "failed" && record.authRequired) {
          record.authRequired = false;
          record.state = "queued";
          record.error = null;
          this.queue.retry(queueId);
        }
      }

      this._notify();
    }

    async restore() {
      if (this._restored) return this.snapshot();

      this._restored = true;
      const saved = this._readPersisted();
      for (const entry of saved) {
        if (
          !entry ||
          typeof entry.uploadId !== "string" ||
          !entry.uploadId
        ) {
          continue;
        }
        if (this._hasUpload(entry.uploadId)) continue;
        try {
          const response = await this.fetchImpl(
            `/api/uploads/${encodeURIComponent(entry.uploadId)}`,
            {
              headers: { Accept: "application/json" },
              credentials: "same-origin",
              cache: "no-store",
            },
          );
          if (response.status === 401) {
            this._authRequired();
            break;
          }
          if (!response.ok) continue;
          const payload = await response.json().catch(() => null);
          if (!payload || payload.id !== entry.uploadId) continue;
          const size = Number.isInteger(payload.size)
            ? payload.size
            : entry.size;
          const name =
            typeof payload.name === "string" ? payload.name : entry.name;
          if (typeof name !== "string" || !Number.isInteger(size)) {
            continue;
          }
          const record = {
            key: this._nextKey++,
            uploadId: entry.uploadId,
            queueId: null,
            name,
            serverName: null,
            size,
            folder:
              typeof payload.folder === "string"
                ? payload.folder
                : entry.folder || "/",
            policy: entry.policy === "replace" ? "replace" : "keep",
            file: null,
            offset: Number.isInteger(payload.offset)
              ? payload.offset
              : 0,
            chunkSize: clampChunk(payload.chunk_size),
            state: "needs-file",
            error: null,
            authRequired: false,
            samples: [],
            speed: 0,
            eta: null,
            createdAt: this.now(),
            finishedAt: null,
          };
          this.pending.set(entry.uploadId, record);
        } catch {
          // Keep the stored entry for a future page load.
          break;
        }
      }
      this._persist();
      this._notify();
      return this.snapshot();
    }

    resumePending(uploadId, file) {
      const record = this.pending.get(uploadId);
      if (!record) {
        throw new UploadError("That upload is no longer available.");
      }
      if (!file || typeof file.slice !== "function") {
        throw new UploadError("Choose the original file to resume.");
      }
      if (file.name !== record.name || file.size !== record.size) {
        throw new UploadError(
          `Choose "${record.name}" to resume this upload.`,
        );
      }
      this.pending.delete(uploadId);
      record.file = file;
      record.offset = 0;
      record.state = "queued";
      record.samples = [];
      return this._enqueue(record);
    }

    discardPending(uploadId) {
      const record = this.pending.get(uploadId);
      if (!record) return false;
      this.pending.delete(uploadId);
      this._discardSession(record);
      this._persist();
      this._notify();
      return true;
    }

    snapshot() {
      const items = [
        ...this.pending.values(),
        ...this.records.values(),
      ];
      return items.map((record) => {
        const size = record.size;
        const offset = Math.max(
          0,
          Math.min(record.offset || 0, size),
        );
        return {
          key: record.queueId ?? record.uploadId,
          queueId: record.queueId,
          uploadId: record.uploadId,
          pending: record.state === "needs-file",
          name: record.serverName || record.name,
          originalName: record.name,
          size,
          offset,
          folder: record.folder,
          policy: record.policy,
          state: record.state,
          error: record.error,
          authRequired: record.authRequired,
          percent: size > 0 ? offset / size : 1,
          speed: record.state === "active" ? record.speed : 0,
          eta: record.state === "active" ? record.eta : null,
        };
      });
    }

    _makeRecord(file, folder, policy) {
      return {
        key: this._nextKey++,
        uploadId: null,
        queueId: null,
        name: file.name,
        serverName: null,
        size: file.size,
        folder: typeof folder === "string" && folder ? folder : "/",
        policy: policy === "replace" ? "replace" : "keep",
        file,
        offset: 0,
        chunkSize: this.chunkSize,
        state: "queued",
        error: null,
        authRequired: false,
        samples: [],
        speed: 0,
        eta: null,
        createdAt: this.now(),
        finishedAt: null,
      };
    }

    _enqueue(record) {
      record.state = "queued";
      const queueId = this.queue.add({
        label: record.name,
        run: ({ signal }) => this._execute(record, signal),
      });
      record.queueId = queueId;
      this.records.set(queueId, record);
      this._notify();
      return queueId;
    }
    async _execute(record, signal) {
      record.state = "active";
      record.authRequired = false;
      record.error = null;
      record.speed = 0;
      record.eta = null;
      record.samples = [{ t: this.now(), bytes: record.offset || 0 }];
      this._notify();
      try {
        return await this._upload(record, signal);
      } catch (error) {
        if (error instanceof UploadAuthError) {
          record.authRequired = true;
        }
        if (!isAbortError(error, signal)) {
          record.error =
            error instanceof Error ? error.message : String(error);
        }
        throw error;
      } finally {
        this._updateWakeLock();
      }
    }
    async _upload(record, signal) {
      if (!this.fetchImpl) {
        throw new UploadError("Uploads are not supported by this browser.");
      }
      let restarts = 0;
      upload: while (true) {
        this._throwIfAborted(signal);
        if (!record.uploadId) {
          const info = await this._start(record, signal);
          record.uploadId = info.id;
          record.offset = Number.isInteger(info.offset)
            ? info.offset
            : 0;
          record.chunkSize = clampChunk(info.chunk_size);
          this._persist();
          this._syncProgress(record, record.offset, true);
        } else {
          try {
            const info = await this._status(record, signal);
            record.offset = Number.isInteger(info.offset)
              ? info.offset
              : 0;
            record.chunkSize = clampChunk(info.chunk_size);
            this._syncProgress(record, record.offset, true);
          } catch (error) {
            if (error instanceof UploadError && error.status === 404) {
              record.uploadId = null;
              record.offset = 0;
              this._persist();
              continue upload;
            }
            throw error;
          }
        }
        while (record.offset < record.size) {
          this._throwIfAborted(signal);
          const end = Math.min(
            record.offset + record.chunkSize,
            record.size,
          );
          let payload;
          try {
            payload = await this._chunk(record, end, signal);
          } catch (error) {
            if (error instanceof UploadError && error.status === 404) {
              if (restarts >= 1) throw error;
              restarts += 1;
              record.uploadId = null;
              record.offset = 0;
              this._persist();
              continue upload;
            }
            if (
              error instanceof UploadError &&
              error.status === 409 &&
              Number.isInteger(error.offset)
            ) {
              this._syncProgress(record, error.offset, true);
              continue;
            }
            const timedOut =
              error instanceof UploadError && error.code === "timeout";
            const shrunk = timedOut && record.chunkSize > MIN_CHUNK;
            if (shrunk) {
              record.chunkSize = Math.max(
                MIN_CHUNK,
                Math.floor(record.chunkSize / 2),
              );
            }
            const canResync =
              error instanceof UploadError &&
              !isAbortError(error, signal) &&
              (error.status === 0 ||
                error.status === 408 ||
                error.status === 409 ||
                error.status >= 500);
            if (canResync) {
              try {
                const info = await this._status(record, signal);
                if (
                  Number.isInteger(info.offset) &&
                  info.offset !== record.offset
                ) {
                  record.chunkSize = Math.min(
                    record.chunkSize,
                    clampChunk(info.chunk_size),
                  );
                  this._syncProgress(record, info.offset, true);
                  continue;
                }
              } catch (statusError) {
                if (isAbortError(statusError, signal)) throw statusError;
              }
              if (shrunk) continue;
            }
            throw error;
          }
          const next = Number.isInteger(payload.offset)
            ? payload.offset
            : end;
          if (next <= record.offset && record.offset < record.size) {
            throw new UploadError(
              "The server did not accept the upload chunk.",
            );
          }
          this._syncProgress(record, next);
        }
        this._throwIfAborted(signal);
        try {
          const result = await this._finish(record, signal);
          this._complete(record, result);
          return result;
        } catch (error) {
          if (error instanceof UploadError && error.status === 409) {
            if (Number.isInteger(error.offset)) {
              this._syncProgress(record, error.offset, true);
              continue;
            }
            try {
              const info = await this._status(record, signal);
              if (
                Number.isInteger(info.offset) &&
                info.offset !== record.offset &&
                info.offset <= record.size
              ) {
                this._syncProgress(record, info.offset, true);
                continue;
              }
            } catch (statusError) {
              if (isAbortError(statusError, signal)) throw statusError;
            }
            throw error;
          }
          if (error instanceof UploadError && error.status === 404) {
            throw new UploadError(
              "The server did not confirm the upload. Refresh the folder before retrying.",
            );
          }
          throw error;
        }
      }
    }
    async _start(record, signal) {
      return this._request(
        "/api/uploads/start",
        {
          method: "POST",
          headers: this._jsonHeaders(),
          body: JSON.stringify({
            name: record.name,
            size: record.size,
            folder: record.folder,
            policy: record.policy,
          }),
        },
        signal,
      );
    }
    async _status(record, signal) {
      return this._request(
        `/api/uploads/${encodeURIComponent(record.uploadId)}`,
        {
          headers: { Accept: "application/json" },
          cache: "no-store",
        },
        signal,
      );
    }

    async _chunk(record, end, signal) {
      const slice = record.file.slice(record.offset, end);
      const body =
        this._isIOS && typeof slice.arrayBuffer === "function"
          ? await slice.arrayBuffer()
          : slice;
      const headers = this._jsonHeaders({
        "Content-Type": "application/octet-stream",
      });
      return this._request(
        `/api/uploads/${encodeURIComponent(record.uploadId)}/chunk?offset=${record.offset}`,
        {
          method: "POST",
          headers,
          body,
        },
        signal,
      );
    }

    async _finish(record, signal) {
      return this._request(
        `/api/uploads/${encodeURIComponent(record.uploadId)}/finish`,
        {
          method: "POST",
          headers: this._jsonHeaders(),
          body: "{}",
        },
        signal,
      );
    }
    _jsonHeaders(extra = {}) {
      const headers = {
        Accept: "application/json",
        "Content-Type": "application/json",
        ...extra,
      };
      const csrf = this.getCsrfToken();
      if (csrf) headers["X-CSRF-Token"] = csrf;
      return headers;
    }
    async _request(url, options, signal) {
      let attempt = 0;
      let csrfRetried = false;
      let timeoutRetries = 0;
      while (true) {
        this._throwIfAborted(signal);
        const controller = new AbortController();
        let timedOut = false;
        const onAbort = () => controller.abort();
        const timer = global.setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, this.requestTimeout);
        if (signal) {
          if (signal.aborted) {
            global.clearTimeout(timer);
            throw abortError();
          }
          signal.addEventListener("abort", onAbort, { once: true });
        }
        const request = {
          ...options,
          credentials: "same-origin",
          cache: "no-store",
          signal: controller.signal,
        };
        let response = null;
        let payload = null;
        let readError = null;
        let headerOffset = null;
        try {
          response = await this.fetchImpl(url, request);
          const header = response.headers?.get?.("X-Upload-Offset");
          if (
            header !== null &&
            header !== undefined &&
            header !== "" &&
            Number.isInteger(Number(header)) &&
            Number(header) >= 0
          ) {
            headerOffset = Number(header);
          }
          try {
            payload = await response.json();
          } catch (error) {
            readError = error;
          }
          if (
            !readError &&
            response.ok &&
            (payload === null || typeof payload !== "object")
          ) {
            if (headerOffset === null) {
              readError = new SyntaxError(
                "The server sent an incomplete response.",
              );
            } else {
              payload = {};
            }
          }
          if (
            !readError &&
            response.ok &&
            headerOffset !== null &&
            !Number.isInteger(payload?.offset)
          ) {
            payload.offset = headerOffset;
          }
        } catch (error) {
          readError = error;
        } finally {
          global.clearTimeout(timer);
          signal?.removeEventListener("abort", onAbort);
        }
        if (readError && (!response || response.ok)) {
          if (signal?.aborted) throw abortError();
          if (readError?.name === "AbortError" && !timedOut) {
            throw abortError();
          }
          if (timedOut) {
            if (timeoutRetries >= MAX_TIMEOUT_RETRIES) {
              throw new UploadError(
                "The server stopped responding. Check the connection and retry.",
                { code: "timeout" },
              );
            }
            timeoutRetries += 1;
          } else if (attempt >= MAX_RETRIES) {
            throw new UploadError(
              "The server sent an incomplete response. Check the connection and retry.",
            );
          }
          await this._wait(attempt, null, signal);
          attempt += 1;
          continue;
        }
        if (response.ok) {
          this._authNotified = false;
          return payload;
        }
        if (response.status === 401) {
          this._authRequired();
          throw new UploadAuthError();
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
            // The upload will fail with the original 403 below.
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
            : `Upload failed (${response.status}).`;
        throw new UploadError(message, {
          status: response.status,
          code: typeof payload?.error === "string" ? payload.error : "",
          offset: payload?.offset ?? headerOffset,
        });
      }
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
    _syncProgress(record, next, reset = false) {
      const offset = Math.max(0, Math.min(next, record.size));
      const now = this.now();
      if (reset) {
        record.samples = [{ t: now, bytes: offset }];
        record.speed = 0;
        record.eta = null;
      } else if (offset > record.offset) {
        record.samples.push({ t: now, bytes: offset });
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
          const speed = (offset - first.bytes) / seconds;
          if (speed > 0) {
            record.speed = speed;
            record.eta = (record.size - offset) / speed;
          }
        }
      }
      record.offset = offset;
      if (offset >= record.size) {
        record.eta = 0;
      }
      this._notify();
    }
    _complete(record, result) {
      record.state = "done";
      record.offset = record.size;
      record.serverName =
        typeof result?.name === "string"
          ? result.name
          : record.name;
      record.finishedAt = this.now();
      record.speed = 0;
      record.eta = 0;
      record.error = null;
      record.authRequired = false;
      record.uploadId = null;
      this._persist();
      this._notify();
      if (this.onFinished) {
        try {
          this.onFinished(record, result);
        } catch (error) {
          console.error("UploadManager onFinished failed", error);
        }
      }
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
        } else if (item.state === "paused") {
          record.state = "paused";
        } else if (item.state === "queued") {
          if (record.state !== "paused") record.state = "queued";
        } else if (item.state === "failed") {
          if (record.state !== "paused" && record.state !== "cancelled") {
            record.state = "failed";
            record.error = record.error || item.error;
          }
        } else if (item.state === "cancelled") {
          record.state = "cancelled";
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
          console.error("UploadManager onAuthRequired failed", error);
        }
      }
    }
    _throwIfAborted(signal) {
      if (signal?.aborted) throw abortError();
    }
    _hasUpload(uploadId) {
      for (const record of this.records.values()) {
        if (record.uploadId === uploadId) return true;
      }
      return this.pending.has(uploadId);
    }
    async _discardSession(record) {
      const uploadId = record.uploadId;
      if (!uploadId || !this.fetchImpl) return;
      try {
        await this.fetchImpl(
          `/api/uploads/${encodeURIComponent(uploadId)}/cancel`,
          {
            method: "POST",
            headers: this._jsonHeaders(),
            body: "{}",
            credentials: "same-origin",
            cache: "no-store",
          },
        );
      } catch {
        // The staging files expire on their own.
      }
      if (record.uploadId === uploadId) {
        record.uploadId = null;
      }
      this._persist();
    }
    _persist() {
      if (!this.storage) return;
      const entries = [...this.pending.values(), ...this.records.values()]
        .filter(
          (record) =>
            record.uploadId &&
            record.state !== "done" &&
            record.state !== "cancelled",
        )
        .map((record) => ({
          uploadId: record.uploadId,
          name: record.name,
          size: record.size,
          folder: record.folder,
          policy: record.policy,
          savedAt: Date.now(),
        }));
      const unique = new Map(
        entries.map((entry) => [entry.uploadId, entry]),
      );
      try {
        if (unique.size === 0) {
          this.storage.removeItem(STORAGE_KEY);
        } else {
          this.storage.setItem(
            STORAGE_KEY,
            JSON.stringify([...unique.values()]),
          );
        }
      } catch {
        // Storage can be unavailable in private windows.
      }
    }
    _readPersisted() {
      if (!this.storage) return [];
      try {
        const raw = this.storage.getItem(STORAGE_KEY);
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        return Array.isArray(parsed) ? parsed : [];
      } catch {
        return [];
      }
    }
    _notify() {
      this._updateWakeLock();
      if (!this.onChange) return;
      try {
        this.onChange(this.snapshot());
      } catch (error) {
        console.error("UploadManager onChange failed", error);
      }
    }
  }
  const api = Object.freeze({ UploadManager, UploadError, UploadAuthError });
  global.LanShelfUpload = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);