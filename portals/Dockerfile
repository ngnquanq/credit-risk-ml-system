# Builds one portal: docker build --build-arg APP=staff-portal -t crs-staff-portal:<git-sha> portals/
ARG NODE_IMAGE=node:22.23.5-alpine

#checkov:skip=CKV_DOCKER_7:NODE_IMAGE defaults to a pinned tag; checkov does not resolve ARG defaults
FROM ${NODE_IMAGE} AS build
ARG APP
WORKDIR /repo
RUN npm install --global pnpm@9.12.3
COPY . .
RUN pnpm install --frozen-lockfile && pnpm --filter ${APP} build

#checkov:skip=CKV_DOCKER_7:NODE_IMAGE defaults to a pinned tag; checkov does not resolve ARG defaults
FROM ${NODE_IMAGE} AS runtime
ARG APP
ENV NODE_ENV=production PORT=3000 HOSTNAME=0.0.0.0
WORKDIR /app
RUN addgroup -S -g 1001 app && adduser -S -u 1001 -G app app
# The runtime only runs node: drop the npm and corepack that ship in the base image (their bundled
# cross-spawn carries CVE-2026-137199 and nothing here can use a package manager).
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
    /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack
COPY --from=build --chown=app:app /repo/apps/${APP}/.next/standalone ./
COPY --from=build --chown=app:app /repo/apps/${APP}/.next/static ./apps/${APP}/.next/static
USER 1001:1001
EXPOSE 3000
ENV APP_DIR=apps/${APP}
CMD ["sh", "-c", "node ${APP_DIR}/server.js"]
