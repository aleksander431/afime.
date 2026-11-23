FROM --platform=$BUILDPLATFORM node:22-bookworm-slim AS node

FROM --platform=$BUILDPLATFORM golang:1.25.7-bookworm AS build

ARG TARGETARCH
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /opt/yarn-v1.22.22 /opt/yarn-v1.22.22
ENV PATH="/opt/yarn-v1.22.22/bin:${PATH}"
WORKDIR /src
ADD https://github.com/YouROK/TorrServer.git#d8ff8c76984e9998b7b1b22ee2280ca2a23ee76d /src
RUN cd web && yarn install --frozen-lockfile && NODE_OPTIONS=--openssl-legacy-provider yarn build
RUN go run gen_web.go
COPY scripts/torrserver-external-mka.patch /tmp/torrserver-external-mka.patch
COPY scripts/torrserver-seek-recovery.patch /tmp/torrserver-seek-recovery.patch
RUN git apply /tmp/torrserver-external-mka.patch \
    && git apply /tmp/torrserver-seek-recovery.patch \
    && gofmt -w server/gstreamer/handlers.go server/gstreamer/service.go server/gstreamer/task.go \
        server/gstreamer/pipeline_gst.go server/gstreamer/video_probe_gst.go
WORKDIR /src/server
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 GOOS=linux GOARCH="$TARGETARCH" go build -tags='nosqlite gst' -trimpath \
        -ldflags='-s -w -checklinkname=0 -X server/version.Version=MatriX.151' -o /torrserver ./cmd

FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
        gstreamer1.0-tools gstreamer1.0-plugins-base-apps gstreamer1.0-plugins-good \
        gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-libav \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /torrserver /usr/local/bin/torrserver

EXPOSE 8090
ENTRYPOINT ["/bin/sh", "-ec", "mkdir -p /opt/ts/config /opt/ts/torrents; touch /opt/ts/log; exec torrserver --path /opt/ts/config --logpath /opt/ts/log --torrentsdir /opt/ts/torrents --port 8090"]
