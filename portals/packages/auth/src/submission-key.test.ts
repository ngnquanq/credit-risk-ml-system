import { describe, expect, it, vi } from "vitest";

vi.mock("ioredis", () => ({ Redis: class { async get() { return null; } async set() { return "OK"; } async expire() { return 1; } async del() { return 1; } } }));
vi.mock("next/headers", () => ({ cookies: () => ({}), headers: () => ({}) }));
vi.mock("next/navigation", () => ({ redirect: () => { throw new Error("redirect"); } }));
vi.mock("./config", () => ({
  loadConfig: () => ({ clientSecret: "test-secret", redisUrl: "redis://unused", idleTimeout: 1800, absoluteTimeout: 28800 }),
}));

import { submissionKey } from "./server";

const body = (extra: Record<string, unknown>) => JSON.stringify({ amt_credit: 1000, phone: "0900000000", ...extra });

describe("submissionKey", () => {
  it("is stable when a retry re-uploads the same files under new document ids", () => {
    const first = submissionKey("customers", body({ document_ids: { id_card: "doc-a", income: "doc-b" } }));
    const retry = submissionKey("customers", body({ document_ids: { income: "doc-y", id_card: "doc-x" } }));
    expect(retry).toBe(first);
  });

  it("changes when a document slot is dropped or added", () => {
    const both = submissionKey("customers", body({ document_ids: { id_card: "a", income: "b" } }));
    expect(submissionKey("customers", body({ document_ids: { id_card: "a" } }))).not.toBe(both);
    expect(submissionKey("customers", body({}))).not.toBe(both);
  });

  it("changes when the application data changes", () => {
    const a = submissionKey("customers", body({ document_ids: { id_card: "a" } }));
    const b = submissionKey("customers", JSON.stringify({ amt_credit: 2000, phone: "0900000000", document_ids: { id_card: "a" } }));
    expect(b).not.toBe(a);
  });
});
