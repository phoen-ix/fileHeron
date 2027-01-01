# tusd, the server for resumable uploads, built here from its unchanged source: upstream's image trails its Go and
# Alpine releases (on 2027-01-01 v2.10.4, the newest, still had OpenSSL 3.5.9, busybox 1.37.0-r31 and Go 1.27.4, 13
# high findings with a fix out for 30 days). .github/workflows/tusd-image.yml builds and publishes it;
# docker-compose.yml pins the result by digest. To take fixes: raise the versions below and IMAGE_REVISION, push,
# then pin the new digest. A new tusd release: TUSD_VERSION and its commit, IMAGE_REVISION back to 1.
FROM golang:1.27.5-alpine3.25 AS build
ARG TUSD_VERSION=v2.10.4
ARG TUSD_COMMIT=773a31ce8c7a14275044713f2022b96cdb7a5be1
ADD https://github.com/tus/tusd.git#${TUSD_COMMIT} /src
WORKDIR /src
# golang.org/x/net: GO-2026-7051. Drop `go get` once tusd's go.mod asks for 0.64.0 itself.
RUN go get golang.org/x/net@v0.64.0 \
    && CGO_ENABLED=0 go build -trimpath -o /tusd \
    -ldflags="-s -w -X github.com/tus/tusd/v2/cmd/tusd/cli.VersionName=${TUSD_VERSION} -X github.com/tus/tusd/v2/cmd/tusd/cli.GitCommit=${TUSD_COMMIT}" \
    ./cmd/tusd

FROM alpine:3.25.1
# Read by the workflow: the image's tag is <TUSD_VERSION>-<IMAGE_REVISION>.
ARG IMAGE_REVISION=1
LABEL org.opencontainers.image.source="https://github.com/phoen-ix/fileHeron" \
      org.opencontainers.image.description="tusd (github.com/tus/tusd, MIT) built from its source for file:Heron" \
      org.opencontainers.image.licenses="MIT"
# uid 1000 as in upstream's image: it owns data/uploads on the host.
# hadolint ignore=DL3018
RUN apk upgrade --no-cache \
    && apk add --no-cache ca-certificates \
    && adduser -u 1000 -D tusd
COPY --from=build /src/LICENSE.txt /usr/share/licenses/tusd/LICENSE.txt
COPY --from=build /tusd /usr/local/bin/tusd
USER tusd
EXPOSE 8080
ENTRYPOINT ["tusd"]
