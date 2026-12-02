import { afterEach, describe, expect, test, vi } from "vitest";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

async function load() {
  vi.resetModules();
  return import("./config");
}

describe("API_BASE_URL", () => {
  test("is the configured address", async () => {
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "https://api.example.com");
    expect((await load()).API_BASE_URL).toBe("https://api.example.com");
  });

  test("falls back to localhost outside production", async () => {
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "");
    vi.stubEnv("NODE_ENV", "development");
    expect((await load()).API_BASE_URL).toBe("http://localhost:8000");
  });

  test("a production build without it fails", async () => {
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "");
    vi.stubEnv("NODE_ENV", "production");
    await expect(load()).rejects.toThrow("NEXT_PUBLIC_API_BASE_URL");
  });
});
