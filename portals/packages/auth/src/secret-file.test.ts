import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readSecret, resetSecretWarnings } from "./config";

let dir: string;
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "crs-secret-"));
  resetSecretWarnings();
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  rmSync(dir, { recursive: true, force: true });
});

describe("readSecret", () => {
  it("reads the file and drops one trailing newline", () => {
    const path = join(dir, "s");
    writeFileSync(path, "from-file\n");
    vi.stubEnv("X_SECRET_FILE", path);
    vi.stubEnv("X_SECRET", "from-env");
    expect(readSecret("X_SECRET")).toBe("from-file");
  });

  it("falls back to the environment with a warning that never carries the value", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.stubEnv("X_SECRET", "env-value");
    expect(readSecret("X_SECRET")).toBe("env-value");
    readSecret("X_SECRET");
    expect(warn).toHaveBeenCalledTimes(1);
    expect(String(warn.mock.calls[0]?.[0])).not.toContain("env-value");
  });

  it("does not warn when the file is used", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const path = join(dir, "s");
    writeFileSync(path, "v");
    vi.stubEnv("X_SECRET_FILE", path);
    readSecret("X_SECRET");
    expect(warn).not.toHaveBeenCalled();
  });

  it("fails on a missing file, an empty file, and when nothing is set", () => {
    vi.stubEnv("X_SECRET_FILE", join(dir, "missing"));
    expect(() => readSecret("X_SECRET")).toThrow(/cannot be read/);
    const empty = join(dir, "empty");
    writeFileSync(empty, "");
    vi.stubEnv("X_SECRET_FILE", empty);
    expect(() => readSecret("X_SECRET")).toThrow(/empty/);
    vi.stubEnv("X_SECRET_FILE", "");
    expect(() => readSecret("X_SECRET")).toThrow(/not set/);
  });
});
