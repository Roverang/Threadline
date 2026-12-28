import type { NextConfig } from "next";

const backendUrl = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(/\/$/, "");

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  experimental: {
    // Rewritten requests are cut off at 10 MB by default, which leaves larger uploads hanging.
    // Keep this above the backend's MAX_UPLOAD_MB (25 unless configured).
    proxyClientMaxBodySize: "26mb",
    // Answers can take up to about 50 seconds; the default is 30.
    proxyTimeout: 60_000,
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          {
            key: "Content-Security-Policy",
            value: "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
          },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
        ],
      },
    ];
  },
  // The browser only ever talks to this origin, which keeps the session cookie first-party
  // even though the API is hosted elsewhere. BACKEND_URL is read at build time.
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${backendUrl}/api/:path*` }];
  },
};

export default nextConfig;
