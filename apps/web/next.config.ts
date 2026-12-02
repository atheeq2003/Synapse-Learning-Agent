import path from "node:path";
import { withSentryConfig } from "@sentry/nextjs/config";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The workspace root, where package-lock.json lives. npm scripts run in apps/web.
  turbopack: { root: path.resolve(process.cwd(), "../..") },
  // The generated client is TypeScript source in the workspace.
  transpilePackages: ["@synapse/api-client"],
  // A confirm link carries a token in its URL; keep it out of Referer headers.
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [{ key: "Referrer-Policy", value: "strict-origin-when-cross-origin" }],
      },
    ];
  },
};

export default withSentryConfig(nextConfig, {
  silent: true,
  telemetry: false,
  // Source maps upload only when a token is set (CI deploy); a local build needs none.
  sourcemaps: { disable: !process.env.SENTRY_AUTH_TOKEN },
});
