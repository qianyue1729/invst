import type { NextConfig } from "next";

const backendUrl =
  process.env.INVST_DEMO_BACKEND_URL ?? "http://127.0.0.1:2024";
const allowedDevOrigins = (process.env.INVST_DEMO_ALLOWED_DEV_ORIGINS ?? "")
  .split(",")
  .map((origin) => origin.trim())
  .filter(Boolean);

const nextConfig: NextConfig = {
  ...(allowedDevOrigins.length > 0 ? { allowedDevOrigins } : {}),
  async rewrites() {
    return [
      {
        source: "/langgraph/:path*",
        destination: `${backendUrl}/:path*`,
      },
    ];
  },
};

export default nextConfig;
