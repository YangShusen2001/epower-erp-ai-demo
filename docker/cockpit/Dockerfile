FROM node:24-alpine AS builder

WORKDIR /app
COPY apps/cockpit/package.json ./
RUN npm install --no-audit --no-fund
COPY apps/cockpit/ ./
RUN npm run build

FROM node:24-alpine AS runner

WORKDIR /app
ENV NODE_ENV=production \
    PORT=3000 \
    HOSTNAME=0.0.0.0

COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static

EXPOSE 3000

CMD ["node", "server.js"]
