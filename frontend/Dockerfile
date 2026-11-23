# FileFlow frontend — Next.js (production build, standalone runner)
#
# Build-time arg NEXT_PUBLIC_API_URL is the BROWSER's address for the
# backend (e.g. http://localhost:8000 on a dev machine). NEXT_PUBLIC_*
# values are inlined into the client bundle at build time, so this is
# NOT a container-network address: the browser must be able to reach
# it. Compose passes it through as a build arg; see docker-compose.yml.
#
# Multi-stage: dependencies -> build -> slim standalone runner.
# The runner serves the standalone server (node server.js) as a
# non-root user; no source, no dev dependencies, no .next cache.

FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:20-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
ARG NEXT_PUBLIC_API_URL=http://localhost:8000
ENV NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL}
RUN npm run build

FROM node:20-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production PORT=3000 HOSTNAME=0.0.0.0
RUN addgroup -S nodejs && adduser -S nextjs -G nodejs
# Standalone output (next.config.mjs: output 'standalone'): server.js
# plus the minimal node_modules it needs, and the static assets.
COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static
# NOTE: this project has no public/ directory, so there is nothing
# to copy for it. If one is added later, add:
#   COPY --from=builder /app/public ./public
USER nextjs
EXPOSE 3000
HEALTHCHECK --interval=10s --timeout=5s --retries=5 \
  CMD wget -q -O /dev/null http://localhost:3000/ || exit 1
CMD ["node", "server.js"]
