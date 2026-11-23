/** @type {import('next').NextConfig} */
const nextConfig = {
  // Backend base URL is read at runtime from NEXT_PUBLIC_API_URL.
  // No secrets are ever placed in NEXT_PUBLIC_* variables.
  reactStrictMode: true,
  // Standalone output (Stage 4 Phase 2): `next build` emits a
  // self-contained server (.next/standalone/server.js) that the
  // production Dockerfile runs without the source tree or dev deps.
  output: "standalone",
};

export default nextConfig;
