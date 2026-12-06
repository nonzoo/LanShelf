const test = require("node:test");
const assert = require("node:assert/strict");

require("../web/transfers.js");
const { UploadManager } = require("../web/upload.js");

const CHUNK = 64 * 1024;

function jsonResponse(status, payload, headers = {}) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: {
      get(name) {
        return headers[name.toLowerCase()] ?? null;
      },
    },
    async json() {
      return payload;
    },
  };
}

function memoryStorage() {
  const values = new Map();
  return {
    getItem(key) {
      return values.has(key) ? values.get(key) : null;
    },
    setItem(key, value) {
      values.set(key, String(value));
    },
    removeItem(key) {
      values.delete(key);
    },
  };
}

class FakeUploadServer {
  constructor({ partialFirstChunk = false } = {}) {
    this.partialFirstChunk = partialFirstChunk;
    this.offset = 0;
    this.size = 0;
    this.bytes = Buffer.alloc(0);
    this.startPayload = null;
    this.chunkSizes = [];
    this.finished = null;
    this.cancelled = false;
    this.id = "test-upload-id-0001";
    this.fetch = this.fetch.bind(this);
  }

  async fetch(url, options = {}) {
    const parsed = new URL(url, "http://lanshelf.test");
    const path = parsed.pathname;

    if (path === "/api/uploads/start") {
      this.startPayload = JSON.parse(options.body);
      this.size = this.startPayload.size;
      this.offset = 0;
      this.bytes = Buffer.alloc(0);
      return jsonResponse(201, this.statusPayload());
    }

    if (path.endsWith("/chunk")) {
      const offset = Number(parsed.searchParams.get("offset"));
      assert.equal(options.method, "POST");
      assert.equal(
        options.headers["Content-Type"],
        "application/octet-stream",
      );
      assert.equal(options.headers["X-CSRF-Token"], "csrf-test");

      const chunk = Buffer.from(await options.body.arrayBuffer());
      this.chunkSizes.push(chunk.length);

      if (offset !== this.offset) {
        return jsonResponse(409, {
          error: "offset does not match the uploaded bytes",
          offset: this.offset,
        });
      }

      let accepted = chunk;

      if (this.partialFirstChunk) {
        this.partialFirstChunk = false;
        accepted = chunk.subarray(0, Math.floor(chunk.length / 2));
      }

      this.bytes = Buffer.concat([this.bytes, accepted]);
      this.offset = this.bytes.length;
      return jsonResponse(200, {
        ...this.statusPayload(),
        complete: this.offset === this.size,
      });
    }

    if (path.endsWith("/finish")) {
      this.finished = {
        name: this.startPayload.name,
        size: this.size,
      };
      return jsonResponse(200, {
        ok: true,
        name: this.startPayload.name,
        folder: this.startPayload.folder,
        path: `/${this.startPayload.name}`,
        size: this.size,
      });
    }

    if (path.endsWith("/cancel")) {
      this.cancelled = true;
      return jsonResponse(200, { ok: true });
    }

    if (path.startsWith("/api/uploads/")) {
      return jsonResponse(200, this.statusPayload());
    }

    return jsonResponse(404, { error: "not found" });
  }

  statusPayload() {
    return {
      id: this.id,
      name: this.startPayload?.name || "",
      folder: this.startPayload?.folder || "/",
      size: this.size,
      offset: this.offset,
      received: this.offset,
      chunk_size: CHUNK,
      max_chunk: CHUNK * 2,
    };
  }
}

function createManager(server, storage = memoryStorage()) {
  const manager = new UploadManager({
    fetchImpl: server.fetch,
    storage,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
  });

  let resolveFinished;
  const finished = new Promise((resolve) => {
    resolveFinished = resolve;
  });

  manager.onFinished = (record, result) => resolveFinished({ record, result });
  return { manager, finished, storage };
}

test("uploads a file in chunks and finalizes it", async () => {
  const data = Buffer.alloc(CHUNK * 3 + 1234, 7);
  const file = new File([data], "chunked.bin");
  const server = new FakeUploadServer();
  const { manager, finished, storage } = createManager(server);

  manager.enqueue(file, { folder: "/docs", policy: "keep" });
  const { result } = await finished;

  assert.equal(server.startPayload.folder, "/docs");
  assert.equal(server.startPayload.size, data.length);
  assert.equal(server.startPayload.policy, "keep");
  assert.deepEqual(server.bytes, data);
  assert.equal(server.chunkSizes.length, 4);
  assert.equal(result.name, "chunked.bin");
  assert.equal(manager.snapshot()[0].state, "done");
  assert.equal(storage.getItem("lanshelf.uploads.v1"), null);
});

test("resumes after the server reports a different offset", async () => {
  const data = Buffer.alloc(CHUNK * 2 + 99, 3);
  const file = new File([data], "resynced.bin");
  const server = new FakeUploadServer({ partialFirstChunk: true });
  const { manager, finished } = createManager(server);

  manager.enqueue(file, { folder: "/", policy: "replace" });
  await finished;

  assert.equal(server.startPayload.policy, "replace");
  assert.deepEqual(server.bytes, data);
  assert.ok(server.chunkSizes.length >= 3);
});

test("re-reads the server offset when chunk responses are lost", async () => {
  const data = Buffer.alloc(CHUNK * 2 + 99, 5);
  const server = new FakeUploadServer();
  let lost = 0;
  let resolveFinished;
  const finished = new Promise((resolve) => {
    resolveFinished = resolve;
  });

  const manager = new UploadManager({
    fetchImpl: async (url, options) => {
      if (String(url).includes("/chunk?") && lost < 6) {
        lost += 1;
        if (lost === 1) {
          // The server stores the chunk but the phone loses the reply.
          await server.fetch(url, options);
        }
        throw new TypeError("Failed to fetch");
      }
      return server.fetch(url, options);
    },
    storage: null,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
  });
  manager._wait = () => Promise.resolve();
  manager.onFinished = (record, result) => resolveFinished({ record, result });

  manager.enqueue(new File([data], "lost-response.bin"));
  const { result } = await finished;

  assert.equal(result.name, "lost-response.bin");
  assert.deepEqual(server.bytes, data);
  assert.equal(manager.snapshot()[0].state, "done");
  assert.equal(manager.snapshot()[0].error, null);
});

test("recovers when a conflict response body is lost", async () => {
  const data = Buffer.alloc(CHUNK + 30, 4);
  const server = new FakeUploadServer();
  let stored = false;
  let conflict = false;
  const manager = new UploadManager({
    fetchImpl: async (url, options) => {
      const label = String(url);
      if (label.includes("/chunk?offset=0") && !stored) {
        stored = true;
        // The server stores the chunk but the phone loses the reply.
        await server.fetch(url, options);
        throw new TypeError("Failed to fetch");
      }
      if (label.includes("/chunk?offset=0") && stored && !conflict) {
        conflict = true;
        // The retry receives a 409 whose JSON body is also lost.
        return {
          status: 409,
          ok: false,
          headers: { get: () => null },
          async json() {
            throw new SyntaxError("Unexpected end of JSON input");
          },
        };
      }
      return server.fetch(url, options);
    },
    storage: null,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
  });
  manager._wait = () => Promise.resolve();
  let resolveFinished;
  const finished = new Promise((resolve) => {
    resolveFinished = resolve;
  });
  manager.onFinished = (record, result) => resolveFinished({ record, result });

  manager.enqueue(new File([data], "lost-conflict.bin"));
  const { result } = await finished;

  assert.equal(result.name, "lost-conflict.bin");
  assert.ok(stored);
  assert.ok(conflict);
  assert.deepEqual(server.bytes, data);
  assert.equal(manager.snapshot()[0].state, "done");
  assert.equal(manager.snapshot()[0].error, null);
});

test("uses the upload offset header when a chunk reply is unreadable", async () => {
  const data = Buffer.alloc(CHUNK * 2 + 11, 6);
  const server = new FakeUploadServer();
  let dropped = false;
  let resolveFinished;
  const finished = new Promise((resolve) => {
    resolveFinished = resolve;
  });

  const manager = new UploadManager({
    fetchImpl: async (url, options) => {
      const response = await server.fetch(url, options);
      if (!dropped && String(url).includes("/chunk?offset=0")) {
        dropped = true;
        return {
          status: 200,
          ok: true,
          headers: {
            get(name) {
              return name.toLowerCase() === "x-upload-offset"
                ? String(server.offset)
                : null;
            },
          },
          async json() {
            throw new SyntaxError("Unexpected end of JSON input");
          },
        };
      }
      return response;
    },
    storage: null,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
  });
  manager._wait = () => Promise.resolve();
  manager.onFinished = (record, result) => resolveFinished({ record, result });

  manager.enqueue(new File([data], "header-recovery.bin"));
  await finished;

  assert.ok(dropped);
  assert.deepEqual(server.bytes, data);
  assert.equal(manager.snapshot()[0].state, "done");
});

test("uses the upload offset header on a lost conflict body", async () => {
  const data = Buffer.alloc(CHUNK * 2 + 5, 8);
  const server = new FakeUploadServer();
  let conflicted = false;
  let resolveFinished;
  const finished = new Promise((resolve) => {
    resolveFinished = resolve;
  });

  const manager = new UploadManager({
    fetchImpl: async (url, options) => {
      if (!conflicted && String(url).includes("/chunk?offset=0")) {
        conflicted = true;
        // The server stores the chunk but the 409 body is unreadable.
        await server.fetch(url, options);
        return {
          status: 409,
          ok: false,
          headers: {
            get(name) {
              return name.toLowerCase() === "x-upload-offset"
                ? String(server.offset)
                : null;
            },
          },
          async json() {
            throw new SyntaxError("Unexpected end of JSON input");
          },
        };
      }
      return server.fetch(url, options);
    },
    storage: null,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
  });
  manager._wait = () => Promise.resolve();
  manager.onFinished = (record, result) => resolveFinished({ record, result });

  manager.enqueue(new File([data], "conflict-header.bin"));
  await finished;

  assert.ok(conflicted);
  assert.deepEqual(server.bytes, data);
  assert.equal(manager.snapshot()[0].state, "done");
});

test("a stalled request times out and is retried", async () => {
  const data = Buffer.alloc(CHUNK + 20, 9);
  const file = new File([data], "stalled.bin");
  const server = new FakeUploadServer();
  const nativeFetch = server.fetch.bind(server);
  let calls = 0;
  let resolveFinished;
  const finished = new Promise((resolve) => {
    resolveFinished = resolve;
  });

  const manager = new UploadManager({
    fetchImpl: (url, options) => {
      calls += 1;
      if (calls === 1) {
        return new Promise((resolve, reject) => {
          options.signal.addEventListener("abort", () => {
            const error = new Error("aborted");
            error.name = "AbortError";
            reject(error);
          });
        });
      }
      return nativeFetch(url, options);
    },
    storage: null,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
    requestTimeout: 30,
  });
  manager.onFinished = (record, result) => resolveFinished({ record, result });

  manager.enqueue(file);
  const { result } = await finished;

  assert.ok(calls >= 2);
  assert.deepEqual(server.bytes, data);
  assert.equal(result.name, "stalled.bin");
  assert.equal(manager.snapshot()[0].state, "done");
});

test("recovers from empty or unreadable successful responses", async () => {
  const data = Buffer.alloc(CHUNK * 2 + 9, 4);
  const server = new FakeUploadServer();
  let broken = 0;
  let resolveFinished;
  const finished = new Promise((resolve) => {
    resolveFinished = resolve;
  });

  const brokenResponse = (json) => ({
    status: 200,
    ok: true,
    headers: { get: () => null },
    json,
  });

  const manager = new UploadManager({
    fetchImpl: (url, options) => {
      if (broken < 2 && String(url).includes("/chunk?")) {
        broken += 1;
        if (broken === 1) {
          return Promise.resolve(brokenResponse(async () => null));
        }
        return Promise.resolve(
          brokenResponse(async () => {
            throw new Error("response body was lost");
          }),
        );
      }
      return server.fetch(url, options);
    },
    storage: null,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
  });
  manager.onFinished = (record, result) => resolveFinished({ record, result });

  manager.enqueue(new File([data], "body-lost.bin"));
  const { result } = await finished;

  assert.equal(broken, 2);
  assert.equal(result.name, "body-lost.bin");
  assert.deepEqual(server.bytes, data);
  assert.equal(manager.snapshot()[0].state, "done");
  assert.equal(manager.snapshot()[0].error, null);
});

test("a permanently stalled upload frees its slot", async () => {
  const server = new FakeUploadServer();
  let stuckAttempts = 0;
  let resolveNext;
  const nextDone = new Promise((resolve) => {
    resolveNext = resolve;
  });

  const manager = new UploadManager({
    fetchImpl: (url, options) => {
      if (
        String(url).endsWith("/start") &&
        String(options.body || "").includes('"stuck.bin"')
      ) {
        stuckAttempts += 1;
        return new Promise((resolve, reject) => {
          options.signal.addEventListener("abort", () => {
            const error = new Error("aborted");
            error.name = "AbortError";
            reject(error);
          });
        });
      }
      return server.fetch(url, options);
    },
    storage: null,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
    requestTimeout: 20,
    limit: 1,
  });
  manager.onFinished = (record) => {
    if (record.name === "next.bin") resolveNext();
  };

  manager.enqueue(new File([Buffer.alloc(CHUNK)], "stuck.bin"));
  manager.enqueue(new File([Buffer.alloc(CHUNK + 5)], "next.bin"));

  await nextDone;

  const [stuck, next] = manager.snapshot();
  assert.equal(stuck.state, "failed");
  assert.match(stuck.error, /stopped responding/);
  assert.equal(next.state, "done");
  assert.equal(stuckAttempts, 2);
  assert.equal(server.finished.name, "next.bin");
});

test("uploads paused by the lock resume automatically", async () => {
  const server = new FakeUploadServer();
  let finished = 0;
  let resolveAll;
  const allDone = new Promise((resolve) => {
    resolveAll = resolve;
  });

  const manager = new UploadManager({
    fetchImpl: server.fetch,
    storage: null,
    getCsrfToken: () => "csrf-test",
    chunkSize: CHUNK,
    limit: 1,
  });
  manager.onFinished = () => {
    finished += 1;
    if (finished === 2) resolveAll();
  };

  manager.enqueue(new File([Buffer.alloc(CHUNK + 1)], "resume-a.bin"));
  manager.enqueue(new File([Buffer.alloc(CHUNK + 2)], "resume-b.bin"));
  manager.pauseAll();

  assert.deepEqual(
    manager.snapshot().map((item) => item.state),
    ["paused", "paused"],
  );

  assert.equal(manager.resumeAutoPaused(), true);
  await allDone;

  assert.deepEqual(
    manager.snapshot().map((item) => item.state),
    ["done", "done"],
  );
});

test("persists an upload while it is active and clears it when done", async () => {
  const data = Buffer.alloc(CHUNK * 2, 1);
  const file = new File([data], "persisted.bin");
  const server = new FakeUploadServer();
  const storage = memoryStorage();
  const originalFetch = server.fetch;
  let savedDuringUpload = null;

  server.fetch = async (url, options) => {
    if (url.includes("/chunk?") && savedDuringUpload === null) {
      savedDuringUpload = storage.getItem("lanshelf.uploads.v1");
    }
    return originalFetch(url, options);
  };

  const { manager, finished } = createManager(server, storage);

  manager.enqueue(file, { folder: "/", policy: "keep" });
  await finished;

  assert.ok(savedDuringUpload);
  const saved = JSON.parse(savedDuringUpload);
  assert.equal(saved.length, 1);
  assert.equal(saved[0].name, "persisted.bin");
  assert.equal(saved[0].uploadId, server.id);
  assert.equal(storage.getItem("lanshelf.uploads.v1"), null);
});
