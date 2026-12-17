import path from "node:path";
import { withSentryConfig } from "@sentry/nextjs/config";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The web image (apps/web/Dockerfile) sets this: a self-contained server folder, so the image
  // needs no source tree at run time. Other builds keep the default output that `next start` reads.
  ...(process.env.NEXT_STANDALONE === "1" ? { output: "standalone" as const } : {}),
  // The workspace root, where package-lock.json lives. npm scripts run in apps/web.
  turbopack: { root: path.resolve(process.cwd(), "../..") },
  // The generated client is TypeScript source in the workspace.
  transpilePackages: ["@synapse/api-client"],
  // A confirm link carries a token in its URL; keep it out of Referer headers.
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          // The directives that never break a page: no framing, no plugins, no foreign base or
          // form target. A script and style policy needs a nonce per request and comes later.
          {
            key: "Content-Security-Policy",
            value: "frame-ancestors 'none'; base-uri 'self'; object-src 'none'; form-action 'self'",
          },
          {
            key: "Permissions-Policy",
            value: "camera=(), microphone=(), geolocation=(), payment=()",
          },
        ],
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
