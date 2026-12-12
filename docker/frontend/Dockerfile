# Multi-stage: build Vite output, then serve the static SPA from nginx:alpine.
# The backend serves /api on its own container; this image only ships the SPA.

FROM node:26.15.0-alpine3.25 AS build
WORKDIR /build

# No FH_VERSION / FH_GIT_SHA in this stage: the public bundle carries no build
# identifier (anonymous /api/health and /api/config-public withhold it on
# purpose), and a per-release ARG here would also invalidate the `npm ci` layer
# below on every tag. Only the serve stage takes them, for its LABELs.
# Empty default -> the SPA falls back to its built-in 100 MB direct/resumable
# split (see useUpload.ts). e2e sets it to 1 to force the resumable path.
ARG VITE_DIRECT_UPLOAD_THRESHOLD=
ENV VITE_DIRECT_UPLOAD_THRESHOLD=${VITE_DIRECT_UPLOAD_THRESHOLD}

# Copy manifests first for dep cache. The committed lockfile is required (no `*`
# glob): `npm ci` installs the EXACT locked tree and fails loudly if it's missing
# or out of sync with package.json - reproducible, integrity-checked builds
# instead of resolving `^` ranges fresh on every build (audit M11).
#
# The .npmrc comes with them: `ignore-scripts=true` means no dependency's install
# script runs here either. It no longer carries legacy-peer-deps, which only
# covered the app staying on pinia 2 while vue-router 5 declared an optional peer
# on pinia 3 - pinia 4 satisfies that peer, so the flag went, and with it the
# blanket suppression of EVERY peer conflict, not just that one.
COPY frontend/package.json frontend/package-lock.json frontend/.npmrc ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund

# Copy the rest and build.
COPY frontend/ ./
RUN npm run build

# Stage 2: serve.
FROM nginx:1.31.11-alpine3.24
# nginx's image trails its Alpine 3.24 repository (zlib CVE-2026-4738 on 2026-12-12): the packages are
# upgraded at build. Drop the line once the upstream tag ships them.
RUN apk upgrade --no-cache

ARG FH_VERSION=0.0.0-dev
ARG FH_GIT_SHA=unknown
LABEL org.opencontainers.image.version="${FH_VERSION}" \
      org.opencontainers.image.revision="${FH_GIT_SHA}" \
      org.opencontainers.image.source="https://github.com/phoen-ix/fileHeron"

COPY docker/frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY docker/frontend/snippets/ /etc/nginx/snippets/
# Rendered into conf.d at container start by the image's envsubst step (CSP mode). The
# default keeps the variable defined, so the template never reaches nginx unrendered.
ENV FH_CSP_ENFORCE=false
COPY docker/frontend/templates/ /etc/nginx/templates/
COPY --from=build /build/dist /usr/share/nginx/html

# Runs as the image's unprivileged nginx user from the start: it owns the temp
# dirs under /var/cache/nginx and conf.d (the entrypoint renders the CSP
# template there), the pid file moves to /tmp, and Docker lets a non-root
# process bind port 80 in a container (ip_unprivileged_port_start=0). The
# `user` directive goes: it means something only to a root master.
RUN sed -i -e '/^user /d' -e 's,^pid .*,pid /tmp/nginx.pid;,' /etc/nginx/nginx.conf \
    && chown -R nginx:nginx /var/cache/nginx /etc/nginx/conf.d
USER nginx

EXPOSE 80
# 127.0.0.1, not `localhost`: nginx in this image listens on IPv4 only, and
# busybox wget resolves `localhost` to ::1 first - which is exactly why the
# compose healthcheck for this service spells it out. The image's own built-in
# HEALTHCHECK kept the broken form, so anyone running the image outside this
# compose file (or reading it to learn the right invocation) got a container
# that reports unhealthy while serving perfectly (audit 2026-07-30, docker-11).
#
# Exec form, the same argv as the compose healthcheck: BusyBox wget already
# exits 0 or 1 (measured on a 404, a refused port and an unresolvable host), so
# the shell form's `|| exit 1` bought nothing but a shell per probe.
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["wget", "--no-verbose", "--tries=1", "--spider", "http://127.0.0.1/healthz"]
