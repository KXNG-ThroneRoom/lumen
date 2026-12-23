import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const appRoot = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(appRoot, '../..');

// The browser only ever calls same-origin /api/*; Next.js forwards it to the local Lumen API.
const apiOrigin = (process.env.LUMEN_API_URL ?? 'http://127.0.0.1:8000').replace(/\/+$/, '');

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: 'standalone',
  turbopack: {
    root: repoRoot,
  },
  experimental: {
    // Claim extraction calls a model and can take up to a minute; the default proxy wait is 30 s.
    proxyTimeout: 120_000,
  },
  async rewrites() {
    return [
      {
        source: '/api/:path*',
        destination: `${apiOrigin}/:path*`,
      },
    ];
  },
};

export default nextConfig;
