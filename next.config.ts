import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  async redirects() {
    return [{
      source: "/downloads/:archive.tar.gz",
      destination: "/thanks",
      permanent: false,
    }];
  },
};

export default nextConfig;
