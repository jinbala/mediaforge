import type { NextConfig } from 'next'

const nextConfig: NextConfig = {
  distDir: 'dist',
  outputFileTracingRoot: __dirname,
  turbopack: {
    root: __dirname,
  },
  images: {
    unoptimized: true,
  },
  env: {
    NEXT_PUBLIC_API_URL: process.env.NEXT_PUBLIC_API_URL || '/api',
  },
  // Extend socket timeout for long-running SSE streams (image gen can take 60-90s)
  httpAgentOptions: {
    keepAlive: true,
  },
  async rewrites() {
    const backend = process.env.BACKEND_URL || 'http://127.0.0.1:8100'
    return [
      {
        source: '/api/:path*',
        destination: `${backend}/api/:path*`,
      },
    ]
  },
  async headers() {
    const noStore = [
      { key: 'Cache-Control', value: 'no-store, no-cache, must-revalidate' },
    ]
    const pages = [
      '/',
      '/login',
      '/signup',
      '/dashboard',
      '/agent',
      '/batch',
      '/tasks',
      '/asset',
      '/products',
      '/research',
      '/settings/:path*',
    ].map((source) => ({ source, headers: noStore }))
    return [
      ...pages,
      ...['/api/v1/recolor/jobs', '/api/v1/recolor/jobs/:jobId'].map((source) => ({
        source,
        headers: [{ key: 'Cache-Control', value: 'private, no-store' }],
      })),
    ]
  },
}

export default nextConfig
