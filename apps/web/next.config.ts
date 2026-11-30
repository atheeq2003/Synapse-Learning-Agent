import path from "node:path";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The workspace root, where package-lock.json lives. npm scripts run in apps/web.
  turbopack: { root: path.resolve(process.cwd(), "../..") },
};

export default nextConfig;
