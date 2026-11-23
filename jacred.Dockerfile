# The source revision matches the runtime image. Rebuild only the server binary.
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0-alpine AS build

ARG TARGETARCH
RUN apk add --no-cache bash git
WORKDIR /src
ADD --keep-git-dir=true https://github.com/jacred-fdb/jacred.git#59b87a286dc433792b0c9cd9ed64cd79e94f0c5e /src
COPY scripts/jacred-rutracker-1391.patch /tmp/jacred-rutracker-1391.patch
RUN git apply /tmp/jacred-rutracker-1391.patch
RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) rid=linux-musl-x64 ;; \
        arm64) rid=linux-musl-arm64 ;; \
        arm) rid=linux-musl-arm ;; \
        *) echo "Unsupported JacRed architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    dotnet publish JacRed.csproj \
        --runtime "$rid" \
        --configuration Release \
        --self-contained true \
        --output /dist \
        --verbosity minimal \
        -p:PublishTrimmed=false \
        -p:PublishSingleFile=true \
        -p:DebugType=None

FROM ghcr.io/jacred-fdb/jacred@sha256:459de2c56b1d258387acd46b2c0c19ed0b8156bcf38c304e8d074c6f5007dede
COPY --from=build --chown=1000:1000 --chmod=550 /dist/JacRed /app/JacRed
