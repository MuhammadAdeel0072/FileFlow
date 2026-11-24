/** @type {import('next').NextConfig} */
const nextConfig = {
  // Backend base URL is read at runtime from NEXT_PUBLIC_API_URL.
  // No secrets are ever placed in NEXT_PUBLIC_* variables.
  reactStrictMode: true,
  // Standalone output (Stage 4 Phase 2): `next build` emits a
  // self-contained server (.next/standalone/server.js) that the
  // production Dockerfile runs without the source tree or dev deps.
  output: "standalone",
  // Security headers (frontend half). The backend sets its own headers
  // on API responses; these cover the pages Next.js serves.
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          {
            key: "Strict-Transport-Security",
            value: "max-age=31536000; includeSubDomains",
          },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          {
            key: "Referrer-Policy",
            value: "strict-origin-when-cross-origin",
          },
        ],
      },
    ];
  },
};

export default nextConfig;
