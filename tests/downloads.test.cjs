const test = require("node:test");
const assert = require("node:assert/strict");

require("../web/transfers.js");
const {
  DownloadManager,
  filenameFromDisposition,
  zipName,
} = require("../web/downloads.js");

const tick = () => new Promise((resolve) => setImmediate(resolve));
const settle = async () => {
  // Retry delays use setTimeout, which needs a real timer tick rather
  // than a setImmediate-only loop.
  for (let index = 0; index < 5; index += 1) {
    await new Promise((resolve) => setTimeout(resolve, 1));
    await tick();
  }
};

function zipResponse(payload, overrides = {}) {
  return new Response(payload, {
    status: 200,
    headers: {
      "Content-Type": "application/zip",
      "X-LanShelf-Total": "10",
      "X-LanShelf-Entries": "2",
      "Content-Disposition":
        'attachment; filename="docs.zip"; filename*=UTF-8\'\'docs.zip',
      ...overrides,
    },
  });
}

function jsonResponse(status, payload, headers = {}) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

test("downloads selected files as one zip", async () => {
  const payload = Buffer.from("PK-zip-bytes");
  const calls = [];
  const saved = [];
  const manager = new DownloadManager({
    fetchImpl: async (url, options) => {
      calls.push({ url, options });
      return zipResponse(payload);
    },
    getCsrfToken: () => "csrf-test",
    save: async (blob, name) => {
      saved.push({ blob, name });
    },
  });

  const id = manager.enqueueZip({
    paths: ["/hello.txt", "/docs/notes.txt", "/hello.txt"],
    folder: "/docs",
  });

  await settle();

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/zip");
  assert.equal(calls[0].options.method, "POST");
  assert.equal(calls[0].options.headers["X-CSRF-Token"], "csrf-test");
  assert.equal(calls[0].options.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    paths: ["/hello.txt", "/docs/notes.txt"],
    folder: "/docs",
  });

  assert.equal(saved.length, 1);
  assert.equal(saved[0].name, "docs.zip");
  assert.deepEqual(
    Buffer.from(await saved[0].blob.arrayBuffer()),
    payload,
  );

  const [item] = manager.snapshot();
  assert.equal(item.queueId, id);
  assert.equal(item.state, "done");
  assert.equal(item.percent, 1);
  assert.equal(item.fileCount, 2);
  assert.equal(item.size, 10);
  assert.equal(item.offset, 10);
});

test("an expired session asks for the PIN and can retry", async () => {
  let authenticated = false;
  let calls = 0;
  let authRequests = 0;
  const saved = [];
  const manager = new DownloadManager({
    fetchImpl: async () => {
      calls += 1;
      if (!authenticated) {
        return jsonResponse(401, { error: "authentication required" });
      }
      return zipResponse(Buffer.from("zip"));
    },
    onAuthRequired: () => {
      authRequests += 1;
    },
    save: async (blob, name) => {
      saved.push(name);
    },
  });

  manager.enqueueZip({ paths: ["/hello.txt"] });
  await settle();

  assert.equal(authRequests, 1);
  assert.equal(manager.snapshot()[0].state, "failed");
  assert.equal(manager.snapshot()[0].authRequired, true);

  authenticated = true;
  manager.retryAuthFailures();
  await settle();

  assert.equal(calls, 2);
  assert.equal(saved.length, 1);
  assert.equal(manager.snapshot()[0].state, "done");
});

test("cancelling an active download aborts it", async () => {
  const manager = new DownloadManager({
    fetchImpl: (url, options) =>
      new Promise((resolve, reject) => {
        options.signal.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      }),
    save: async () => {},
  });

  const id = manager.enqueueZip({ paths: ["/hello.txt"] });
  await tick();

  assert.equal(manager.snapshot()[0].state, "active");
  assert.equal(manager.cancel(id), true);
  await settle();

  assert.equal(manager.snapshot()[0].state, "cancelled");
});

test("a busy server is retried before failing", async () => {
  let calls = 0;
  const manager = new DownloadManager({
    fetchImpl: async () => {
      calls += 1;
      if (calls === 1) {
        return jsonResponse(
          503,
          { error: "too many transfers" },
          { "Retry-After": "0" },
        );
      }
      return zipResponse(Buffer.from("zip"));
    },
    save: async () => {},
  });

  manager.enqueueZip({ paths: ["/hello.txt"] });
  await settle();

  assert.equal(calls, 2);
  assert.equal(manager.snapshot()[0].state, "done");
});

test("server errors are shown on the transfer", async () => {
  const manager = new DownloadManager({
    fetchImpl: async () =>
      jsonResponse(400, { error: "invalid path" }),
    save: async () => {},
  });

  manager.enqueueZip({ paths: ["/nope.txt"] });
  await settle();

  const [item] = manager.snapshot();
  assert.equal(item.state, "failed");
  assert.equal(item.error, "invalid path");
});

test("downloads share the queue with other transfers", async () => {
  const { TransferQueue } = require("../web/transfers.js");
  const queue = new TransferQueue({ limit: 1 });
  const releases = [];
  const manager = new DownloadManager({
    queue,
    fetchImpl: (url, options) =>
      new Promise((resolve, reject) => {
        releases.push(() => resolve(zipResponse(Buffer.from("zip"))));
        options.signal.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      }),
    save: async () => {},
  });

  queue.add({
    run: () =>
      new Promise((resolve) => {
        releases.push(resolve);
      }),
  });
  manager.enqueueZip({ paths: ["/hello.txt"] });

  await tick();
  assert.equal(queue.activeCount, 1);
  assert.equal(queue.snapshot()[1].state, "queued");

  releases.shift()();
  await settle();

  assert.equal(queue.activeCount, 1);
  assert.equal(manager.snapshot()[0].state, "active");

  releases.shift()();
  await settle();
  assert.equal(manager.snapshot()[0].state, "done");
});

test("filenameFromDisposition understands encoded and quoted names", () => {
  assert.equal(
    filenameFromDisposition(
      "attachment; filename=\"fallback.zip\"; " +
        "filename*=UTF-8''Caf%C3%A9%20files.zip",
    ),
    "Café files.zip",
  );
  assert.equal(
    filenameFromDisposition('attachment; filename="my file.zip"'),
    "my file.zip",
  );
  assert.equal(
    filenameFromDisposition("attachment; filename=plain.zip"),
    "plain.zip",
  );
  assert.equal(filenameFromDisposition(""), "");
  assert.equal(filenameFromDisposition(null), "");
});

test("zipName keeps the download name safe", () => {
  assert.equal(zipName("/"), "lanshelf.zip");
  assert.equal(zipName("/docs/"), "docs.zip");
  assert.equal(zipName("/bad:name"), "bad_name.zip");
  assert.equal(zipName("/.hidden"), "hidden.zip");
  assert.equal(zipName(null), "lanshelf.zip");
});
