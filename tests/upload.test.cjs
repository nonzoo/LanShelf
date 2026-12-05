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
