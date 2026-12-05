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