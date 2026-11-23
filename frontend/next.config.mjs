/** @type {import('next').NextConfig} */
const nextConfig = {
  // Backend base URL is read at runtime from NEXT_PUBLIC_API_URL.
  // No secrets are ever placed in NEXT_PUBLIC_* variables.
  reactStrictMode: true,
};

export default nextConfig;
