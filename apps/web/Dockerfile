# The web image. Build from the repository root so the npm workspaces resolve:
#   docker build -f apps/web/Dockerfile --build-arg NEXT_PUBLIC_API_BASE_URL=https://app.example.com/api -t synapse-web .
# NEXT_PUBLIC_ values are read at build time: the API address is fixed in the image.
FROM node:26-slim AS build
ENV NEXT_TELEMETRY_DISABLED=1 NEXT_STANDALONE=1
WORKDIR /app
COPY package.json package-lock.json ./
COPY apps/web/package.json apps/web/
COPY packages/api-client/package.json packages/api-client/
RUN npm ci
COPY apps/web apps/web
COPY packages/api-client packages/api-client
ARG NEXT_PUBLIC_API_BASE_URL
ARG NEXT_PUBLIC_SENTRY_DSN=""
ARG NEXT_PUBLIC_RELEASE=dev
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL \
    NEXT_PUBLIC_SENTRY_DSN=$NEXT_PUBLIC_SENTRY_DSN \
    NEXT_PUBLIC_RELEASE=$NEXT_PUBLIC_RELEASE
RUN npm run build -w @synapse/web

FROM node:26-slim
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
RUN groupadd --system --gid 10001 synapse && useradd --system --uid 10001 --gid synapse --no-create-home synapse
WORKDIR /app
COPY --from=build --chown=synapse:synapse /app/apps/web/.next/standalone ./
COPY --from=build --chown=synapse:synapse /app/apps/web/.next/static ./apps/web/.next/static
USER synapse
EXPOSE 3000
CMD ["node", "apps/web/server.js"]
