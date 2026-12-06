const test = require("node:test");
const assert = require("node:assert/strict");
const { TransferQueue } = require("../web/transfers.js");

const tick = () => new Promise((resolve) => setImmediate(resolve));
const settle = async () => {
  for (let index = 0; index < 6; index += 1) {
    await tick();
  }
};
const countState = (queue, state) =>
  queue.snapshot().filter((item) => item.state === state).length;

test("runs five transfers and queues the rest", async () => {
  const releases = [];
  const queue = new TransferQueue({ limit: 5 });

  for (let index = 0; index < 7; index += 1) {
    queue.add({
      label: `file-${index}`,
      run: () =>
        new Promise((resolve) => {
          releases.push(resolve);
        }),
    });
  }

  await tick();

  assert.equal(queue.activeCount, 5);
  assert.equal(releases.length, 5);
  assert.equal(countState(queue, "queued"), 2);

  releases.shift()();
  await tick();
  await tick();

  assert.equal(queue.activeCount, 5);
  assert.equal(releases.length, 5);
  assert.equal(countState(queue, "queued"), 1);
});

test("a failure frees the slot for the next transfer", async () => {
  const queue = new TransferQueue({ limit: 1 });
  let secondRan = false;

  queue.add({
    label: "bad",
    run: () => Promise.reject(new Error("boom")),
  });
  queue.add({
    label: "good",
    run: () => {
      secondRan = true;
    },
  });

  await settle();

  assert.equal(secondRan, true);
  assert.deepEqual(
    queue.snapshot().map((item) => item.state),
    ["failed", "done"],
  );
  assert.equal(queue.snapshot()[0].error, "boom");
});

test("cancelling active and queued transfers works", async () => {
  const queue = new TransferQueue({ limit: 1 });

  const active = queue.add({
    label: "active",
    run: ({ signal }) =>
      new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      }),
  });
  const queued = queue.add({
    label: "queued",
    run: () => Promise.resolve(),
  });

  await tick();

  assert.equal(queue.cancel(queued), true);
  assert.equal(queue.snapshot()[1].state, "cancelled");

  assert.equal(queue.cancel(active), true);
  await settle();

  assert.equal(queue.snapshot()[0].state, "cancelled");
  assert.equal(queue.activeCount, 0);
});

test("a paused transfer frees its slot and can resume", async () => {
  const queue = new TransferQueue({ limit: 1 });
  const runs = [];
  let secondRan = false;

  const id = queue.add({
    label: "pausable",
    run: ({ signal }) =>
      new Promise((resolve, reject) => {
        runs.push({ resolve, signal });
        signal.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      }),
  });
  queue.add({
    label: "next",
    run: () => {
      secondRan = true;
    },
  });

  await tick();
  assert.equal(runs.length, 1);

  assert.equal(queue.pause(id), true);
  await settle();

  assert.equal(queue.snapshot()[0].state, "paused");
  assert.equal(queue.activeCount, 0);
  assert.equal(secondRan, true);

  assert.equal(queue.resume(id), true);
  await tick();
  assert.equal(queue.activeCount, 1);
  assert.equal(runs.length, 2);

  runs[1].resolve();
  await settle();
  assert.equal(queue.snapshot()[0].state, "done");
});

test("the transfer limit can be changed at runtime", async () => {
  const queue = new TransferQueue({ limit: 1 });
  const releases = [];

  for (let index = 0; index < 3; index += 1) {
    queue.add({
      run: () =>
        new Promise((resolve) => {
          releases.push(resolve);
        }),
    });
  }

  await tick();
  assert.equal(releases.length, 1);

  queue.setLimit(3);
  await tick();
  assert.equal(releases.length, 3);
  assert.throws(() => queue.setLimit(0), RangeError);
});

test("failed transfers can be retried", async () => {
  let attempts = 0;
  const queue = new TransferQueue({ limit: 1 });
  const id = queue.add({
    run: () => {
      attempts += 1;
      if (attempts === 1) {
        throw new Error("first failure");
      }
    },
  });

  await settle();
  assert.equal(queue.snapshot()[0].state, "failed");

  assert.equal(queue.retry(id), true);
  await settle();

  assert.equal(queue.snapshot()[0].state, "done");
  assert.equal(attempts, 2);
});

test("the queue recovers from a stale active count", async () => {
  const queue = new TransferQueue({ limit: 5 });
  let ran = false;

  queue.activeCount = 5;
  queue.add({
    run: () => {
      ran = true;
    },
  });

  await settle();

  assert.equal(ran, true);
  assert.equal(queue.snapshot()[0].state, "done");
  assert.equal(queue.activeCount, 0);
});

test("a quick pause and resume does not cancel the new run", async () => {
  const queue = new TransferQueue({ limit: 1 });
  const releases = [];
  const id = queue.add({
    run: ({ signal }) =>
      new Promise((resolve, reject) => {
        releases.push(resolve);
        signal.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      }),
  });

  await tick();
  assert.equal(queue.pause(id), true);
  assert.equal(queue.resume(id), true);
  await tick();

  assert.equal(queue.snapshot()[0].state, "active");
  assert.equal(releases.length, 2);

  releases[1]();
  await settle();

  assert.equal(queue.snapshot()[0].state, "done");
  assert.equal(queue.activeCount, 0);
});

test("subscribers receive changes until they unsubscribe", async () => {
  const countsA = [];
  const countsB = [];
  const queue = new TransferQueue({ limit: 1 });
  const unsubscribe = queue.subscribe((items) =>
    countsA.push(items.length),
  );
  queue.subscribe((items) => countsB.push(items.length));

  queue.add({ run: () => Promise.resolve() });
  await settle();

  assert.ok(countsA.length > 0);
  assert.equal(countsA.length, countsB.length);

  unsubscribe();
  const before = countsA.length;
  queue.add({ run: () => Promise.resolve() });
  await settle();

  assert.equal(countsA.length, before);
  assert.ok(countsB.length > before);
  assert.deepEqual(
    queue.snapshot().map((item) => item.state),
    ["done", "done"],
  );
});