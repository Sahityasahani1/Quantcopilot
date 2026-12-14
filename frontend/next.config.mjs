/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  reactStrictMode: true,
  poweredByHeader: false,
  // The dev server blocks cross-origin /_next/* requests by default (Next 16),
  // which silently breaks client hydration when the app is opened via 127.0.0.1
  // instead of localhost. Allow the loopback IP used by run.ps1 and Playwright.
  allowedDevOrigins: ["127.0.0.1", "localhost"],
};

export default nextConfig;
