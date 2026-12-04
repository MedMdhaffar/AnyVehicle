import assert from "node:assert/strict";
import test from "node:test";
import { cleanupLabel } from "./runLifecycle.js";

const shared = {
  runtime_version: "waycon-inference-v4", source_kind: "mp4", status: "completed",
  cleanup: { preview: true, decoder: true, models: true, redis_connection: true, gpu_lease: true },
};

test("shared MP4 cleanup releases its connection while retaining the Redis server", () => {
  assert.equal(cleanupLabel(shared), "Resources released ✓");
});

test("failed or missing shared cleanup remains visible", () => {
  for (const key of Object.keys(shared.cleanup)) {
    assert.equal(cleanupLabel({ ...shared, cleanup: { ...shared.cleanup, [key]: false } }), "Cleanup needs attention");
    assert.equal(cleanupLabel({ ...shared, cleanup: { ...shared.cleanup, [key]: undefined } }), "Cleanup needs attention");
  }
});

test("shared RTSP also requires removal of its private camera file", () => {
  const run = { ...shared, source_kind: "rtsp" };
  assert.equal(cleanupLabel(run), "Cleanup needs attention");
  assert.equal(cleanupLabel({ ...run, cleanup: { ...run.cleanup, private_camera: true } }), "Resources released ✓");
});

test("historical cleanup still uses the original fields", () => {
  assert.equal(cleanupLabel({ status: "completed", cleanup: {
    decoder_closed: true, models_closed: true, redis_removed: true,
    private_camera_removed: true, native_children_exited: true,
  } }), "Resources released ✓");
  assert.equal(cleanupLabel({ status: "completed", cleanup: {} }), "Cleanup needs attention");
});
