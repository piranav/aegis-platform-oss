import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  output: "standalone",
  experimental: {
    devtoolSegmentExplorer: false
  }
};

export default nextConfig;
