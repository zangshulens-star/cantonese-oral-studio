import { describe, expect, it, vi } from "vitest";
import { SaveCoordinator, resolveTtsExpanded } from "./saveCoordinator";

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (err: unknown) => void;
}

function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("SaveCoordinator", () => {
  it("flush() awaits an already in-flight save before returning and persists newer queued edits", async () => {
    const calls: string[] = [];
    const first = createDeferred<string>();
    const second = createDeferred<string>();
    const applied: string[] = [];

    const coordinator = new SaveCoordinator<string>({
      initialValue: "init",
      saveFn: (val) => {
        calls.push(val);
        return calls.length === 1 ? first.promise : second.promise;
      },
      onServerApplied: (val) => applied.push(val),
    });

    coordinator.markLocalChange("v1", { immediate: true });
    expect(calls).toEqual(["v1"]);
    expect(coordinator.isSaving()).toBe(true);

    coordinator.markLocalChange("v2", { immediate: false, debounceMs: 5000 });
    expect(coordinator.isDirty()).toBe(true);

    let flushResolved = false;
    const flushPromise = coordinator.flush({ rethrow: true }).then(() => {
      flushResolved = true;
    });

    await Promise.resolve();
    expect(flushResolved).toBe(false);
    expect(calls).toEqual(["v1"]);

    first.resolve("server-v1");
    await Promise.resolve();
    await Promise.resolve();
    expect(applied).toEqual([]);
    expect(calls).toEqual(["v1", "v2"]);
    expect(flushResolved).toBe(false);

    second.resolve("server-v2");
    await flushPromise;
    expect(flushResolved).toBe(true);
    expect(applied).toEqual(["server-v2"]);
    expect(coordinator.getValue()).toBe("server-v2");
    expect(coordinator.isDirty()).toBe(false);

    coordinator.dispose();
  });

  it("retains dirty state after a failed save so subsequent flush() retries cleanly", async () => {
    const errors: unknown[] = [];
    const applied: string[] = [];
    let attempt = 0;

    const coordinator = new SaveCoordinator<string>({
      initialValue: "init",
      saveFn: async (val) => {
        attempt += 1;
        if (attempt === 1) {
          throw new Error("network down");
        }
        return `saved:${val}`;
      },
      onServerApplied: (val) => applied.push(val),
      onError: (err) => errors.push(err),
    });

    coordinator.markLocalChange("edited", { immediate: false, debounceMs: 5000 });

    await expect(coordinator.flush({ rethrow: true })).rejects.toThrow("network down");
    expect(errors).toHaveLength(1);
    expect(coordinator.isDirty()).toBe(true);
    expect(applied).toEqual([]);

    await coordinator.flush({ rethrow: true });
    expect(attempt).toBe(2);
    expect(coordinator.isDirty()).toBe(false);
    expect(applied).toEqual(["saved:edited"]);
    expect(coordinator.getValue()).toBe("saved:edited");

    coordinator.dispose();
  });

  it("suppresses stale out-of-order response after newer local edit or server override", async () => {
    const deferred = createDeferred<string[]>();
    const applied: string[][] = [];

    const coordinator = new SaveCoordinator<string[]>({
      initialValue: ["a"],
      saveFn: () => deferred.promise,
      onServerApplied: (val) => applied.push(val),
    });

    coordinator.markLocalChange(["a", "b"], { immediate: true });
    expect(coordinator.isSaving()).toBe(true);

    coordinator.applyServerState(["sample-1", "sample-2"]);
    expect(coordinator.isDirty()).toBe(false);

    deferred.resolve(["stale-server-a-b"]);
    await Promise.resolve();
    await Promise.resolve();

    expect(applied).toEqual([]);
    expect(coordinator.getValue()).toEqual(["sample-1", "sample-2"]);

    coordinator.dispose();
  });

  it("cancelPendingAndWait() cancels debounced timer and waits for active in-flight save", async () => {
    const first = createDeferred<string>();
    const saveFn = vi.fn(() => first.promise);
    const applied: string[] = [];

    const coordinator = new SaveCoordinator<string>({
      initialValue: "start",
      saveFn,
      onServerApplied: (val) => applied.push(val),
    });

    coordinator.markLocalChange("v1", { immediate: true });
    coordinator.markLocalChange("v2", { immediate: false, debounceMs: 50 });

    let waited = false;
    const cancelPromise = coordinator.cancelPendingAndWait().then(() => {
      waited = true;
    });

    await Promise.resolve();
    expect(waited).toBe(false);

    first.resolve("server-v1");
    await cancelPromise;

    expect(waited).toBe(true);
    expect(saveFn).toHaveBeenCalledTimes(1);
    expect(applied).toEqual([]);
    expect(coordinator.isDirty()).toBe(false);

    coordinator.dispose();
  });

  it("supports dispose() followed by activate() safely for React StrictMode remounts", async () => {
    const applied: string[] = [];
    const coordinator = new SaveCoordinator<string>({
      initialValue: "init",
      saveFn: async (val) => `ok:${val}`,
      onServerApplied: (val) => applied.push(val),
    });

    coordinator.dispose();
    coordinator.markLocalChange("ignored-while-disposed", { immediate: true });
    expect(coordinator.isDirty()).toBe(false);

    coordinator.activate();
    coordinator.markLocalChange("after-remount", { immediate: false, debounceMs: 5000 });
    expect(coordinator.isDirty()).toBe(true);
    await coordinator.flush({ rethrow: true });
    expect(applied).toEqual(["ok:after-remount"]);
    expect(coordinator.isDirty()).toBe(false);

    coordinator.dispose();
  });
});

describe("resolveTtsExpanded", () => {
  it("honors explicit collapse even when tts_text is populated and keeps pinned input open", () => {
    expect(resolveTtsExpanded({}, "row-1", "咁，我哋聽日再傾啦！")).toBe(true);
    expect(resolveTtsExpanded({ "row-1": false }, "row-1", "咁，我哋聽日再傾啦！")).toBe(false);
    expect(resolveTtsExpanded({ "row-1": true }, "row-1", null)).toBe(true);
    expect(resolveTtsExpanded({ "row-1": true }, "row-1", "")).toBe(true);
    expect(resolveTtsExpanded({}, "row-2", null)).toBe(false);
  });
});
