import { describe, expect, it } from "vitest";

// Static scan: no API keys, secrets, credentials or database URLs in the source or the built bundle.
const source = import.meta.glob(
  ["../src/**/*.{ts,tsx,css}", "../index.html", "../vite.config.ts"],
  {
    query: "?raw",
    import: "default",
    eager: true,
  },
) as Record<string, string>;
const bundle = import.meta.glob(["../dist/**/*.{js,css,html}"], {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

const FORBIDDEN: [string, RegExp][] = [
  ["apikey", /api[_-]?key/i],
  ["secret", /secret/i],
  ["password assignment", /password\s*[:=]\s*["'`][^"'`]+["'`]/i],
  ["DATABASE_URL", /DATABASE_URL/],
  ["database URL", /(postgres(ql)?|mysql|redis):\/\//i],
  ["bearer token", /Bearer\s+[A-Za-z0-9._-]{8,}/],
  [
    "token storage",
    /(localStorage|sessionStorage)\.setItem\(\s*["'`][^"'`]*token/i,
  ],
];

function scan(files: Record<string, string>): string[] {
  const hits: string[] = [];
  for (const [file, text] of Object.entries(files)) {
    for (const [name, re] of FORBIDDEN)
      if (re.test(text)) hits.push(`${file}: ${name}`);
  }
  return hits;
}

describe("no secrets in the frontend", () => {
  it("scans the source", () => {
    expect(Object.keys(source).length).toBeGreaterThan(10);
    expect(scan(source)).toEqual([]);
  });

  it.skipIf(Object.keys(bundle).length === 0)(
    "scans the built bundle (dist/)",
    () => {
      expect(Object.keys(bundle).some((f) => f.endsWith(".js"))).toBe(true);
      expect(scan(bundle)).toEqual([]);
    },
  );

  it("the scanner itself detects violations", () => {
    expect(scan({ f: 'const API_KEY = "x"' })).toEqual(["f: apikey"]);
    expect(scan({ f: 'password = "hunter2"' })).toEqual([
      "f: password assignment",
    ]);
    expect(scan({ f: "DATABASE_URL" })).toEqual(["f: DATABASE_URL"]);
  });
});
