# Keep Caddy on patched networking, compression and JOSE dependencies.
FROM --platform=$BUILDPLATFORM golang:1.27-alpine AS build
WORKDIR /build
RUN go mod init local/proxy \
    && go get github.com/caddyserver/caddy/v2/cmd/caddy@v2.11.9 \
    && go get golang.org/x/net@v0.65.0 go.step.sm/crypto@v0.96.0 github.com/klauspost/compress@v1.20.2
# Smallstep 0.30.2 still requires the unpatched JOSE v3 API.
# Pin the upstream v4 migration until it ships in a tagged release.
RUN go get github.com/smallstep/certificates/acme@cddde30af36e238f156bb557bfd1f11a05ffe6f9
RUN go get go.opentelemetry.io/otel/sdk/log@v1.48.0
ARG TARGETOS
ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -trimpath -o /caddy github.com/caddyserver/caddy/v2/cmd/caddy

FROM caddy:2.11.9-alpine
RUN apk upgrade --no-cache
COPY --from=build /caddy /usr/bin/caddy
