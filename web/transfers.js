(function (global) {
  "use strict";

  class TransferQueue {
    constructor({ limit = 5, onChange = null } = {}) {
      if (!Number.isInteger(limit) || limit < 1) {
        throw new RangeError("limit must be a positive integer");
      }

      this.limit = limit;
      this.onChange = onChange;
      this.items = [];
      this.activeCount = 0;
      this._nextId = 1;
      this._listeners = new Set();

      if (typeof onChange === "function") {
        this._listeners.add(onChange);
      }
    }

    subscribe(listener) {
      if (typeof listener !== "function") {
        throw new TypeError("listener must be a function");
      }

      this._listeners.add(listener);
      return () => {
        this._listeners.delete(listener);
      };
    }

    add({ label = "Transfer", run } = {}) {
      if (typeof run !== "function") {
        throw new TypeError("run must be a function");
      }

      const item = {
        id: this._nextId,
        label: String(label),
        run,
        state: "queued",
        error: null,
        controller: null,
      };

      this._nextId += 1;
      this.items.push(item);
      this._notify();
      this._pump();
      return item.id;
    }

    cancel(id) {
      const item = this.items.find((candidate) => candidate.id === id);
      if (!item) return false;

      if (item.state === "queued" || item.state === "paused") {
        item.state = "cancelled";
        this._notify();
        return true;
      }

      if (item.state === "active") {
        item.state = "cancelled";
        item.controller?.abort();
        this._notify();
        return true;
      }

      return false;
    }

    pause(id) {
      const item = this.items.find((candidate) => candidate.id === id);
      if (!item) return false;

      if (item.state === "queued") {
        item.state = "paused";
        this._notify();
        return true;
      }

      if (item.state === "active") {
        item.state = "paused";
        item.controller?.abort();
        this._notify();
        return true;
      }

      return false;
    }

    resume(id) {
      const item = this.items.find((candidate) => candidate.id === id);
      if (!item || item.state !== "paused") return false;

      item.state = "queued";
      item.error = null;
      this._notify();
      this._pump();
      return true;
    }

    setLimit(limit) {
      if (!Number.isInteger(limit) || limit < 1) {
        throw new RangeError("limit must be a positive integer");
      }

      this.limit = limit;
      this._notify();
      this._pump();
    }

    retry(id) {
      const item = this.items.find((candidate) => candidate.id === id);
      if (
        !item ||
        (item.state !== "failed" && item.state !== "cancelled")
      ) {
        return false;
      }

      item.state = "queued";
      item.error = null;
      this._notify();
      this._pump();
      return true;
    }

    snapshot() {
      return this.items.map(({ id, label, state, error }) => ({
        id,
        label,
        state,
        error,
      }));
    }

    _pump() {
      // Derive the active count from the queued items themselves. A run
      // that settles unexpectedly can no longer leave the queue believing
      // every slot is still busy.
      this.activeCount = this.items.reduce(
        (count, item) => count + (item.state === "active" ? 1 : 0),
        0,
      );

      while (this.activeCount < this.limit) {
        const next = this.items.find((item) => item.state === "queued");
        if (!next) return;
        this._start(next);
      }
    }

    _start(item) {
      const runId = (item.runId || 0) + 1;
      const controller = new AbortController();

      item.runId = runId;
      item.state = "active";
      item.error = null;
      item.controller = controller;
      this.activeCount += 1;
      this._notify();

      Promise.resolve()
        .then(() => item.run({ signal: controller.signal }))
        .then(() => {
          if (item.runId === runId && item.state === "active") {
            item.state = "done";
          }
        })
        .catch((error) => {
          // A paused item may have been resumed before its aborted run
          // settled. That older run must not overwrite the new one.
          if (item.runId !== runId) return;

          if (item.state === "paused") {
            return;
          }

          if (item.state === "cancelled" || error?.name === "AbortError") {
            item.state = "cancelled";
            return;
          }

          item.state = "failed";
          item.error = error instanceof Error ? error.message : String(error);
        })
        .finally(() => {
          if (item.runId !== runId) return;

          item.controller = null;
          this.activeCount -= 1;
          this._notify();
          this._pump();
        });
    }

    _notify() {
      const snapshot = this.snapshot();
      const listeners = new Set(this._listeners);
      if (typeof this.onChange === "function") {
        listeners.add(this.onChange);
      }

      for (const listener of listeners) {
        try {
          listener(snapshot);
        } catch (error) {
          console.error("TransferQueue listener failed", error);
        }
      }
    }
  }

  const api = Object.freeze({ TransferQueue });
  global.LanShelfTransfers = api;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);