# Keep the server and the tracker schedule on the same JacRed revision.
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0-alpine AS jacred-source
RUN apk add --no-cache bash git
WORKDIR /src
ADD --keep-git-dir=true https://github.com/jacred-fdb/jacred.git#f79acac55b691d66255945ed2b71749ecba98248 /src

FROM jacred-source AS build
ARG TARGETARCH
COPY scripts/jacred-rutracker-1391.patch /tmp/jacred-rutracker-1391.patch
RUN apk add --no-cache nodejs npm
RUN git apply --check /tmp/jacred-rutracker-1391.patch && git apply /tmp/jacred-rutracker-1391.patch
COPY scripts/JacredLog.cs /src/JacredLog.cs
RUN set -eu; \
    writers="Infrastructure/Parsing/ParserLog.cs Infrastructure/Persistence/FileDB/FileDB.cs"; \
    sed -i 's/File\.AppendAllText(logPath,/global::JacredLog.Append(logPath,/g' $writers; \
    test "$(grep -h -c 'global::JacredLog.Append' $writers | awk '{s+=$1} END {print s}')" = 3
RUN bash ./scripts/build-web-ui.sh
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

FROM alpine:3.23.3 AS refresh
RUN apk add --no-cache bash curl jq flock
COPY --from=jacred-source /src/Data/crontab /opt/jacred/Data/upstream.crontab
COPY --from=jacred-source --chmod=755 /src/Data/run-job.sh /opt/jacred/Data/run-job.sh
COPY --from=jacred-source /src/LICENSE /opt/jacred/LICENSE
COPY --chmod=755 scripts/jacred-cron-job.sh /opt/afime/jacred-cron-job
# RuTracker already has its own schedule. Enable Knaben and add Baibako,
# which has a parser but no scheduled job in the upstream crontab.
RUN sed -i 's/\r$//' /opt/afime/jacred-cron-job \
    && sed -nE \
      -e 's@^# ([0-9].*run-job\.sh knaben-)@\1@' \
      -e '/run-job\.sh (rutracker-|cloudflare-|maintenance-check |parseall-resume )/d' \
      -e 's@/opt/jacred/Data/run-job\.sh@/opt/afime/jacred-cron-job@' \
      -e 's@http://127\.0\.0\.1:9117@@g' \
      -e '/^[0-9*].*\/opt\/afime\/jacred-cron-job /p' \
      /opt/jacred/Data/upstream.crontab > /etc/crontabs/root \
    && printf '%s\n' '5 7 * * * /opt/afime/jacred-cron-job baibako-parse /cron/baibako/parse 900' >> /etc/crontabs/root \
    && chmod 600 /etc/crontabs/root
COPY --chmod=755 scripts/jacred-schedule.sh /opt/afime/schedule
RUN sed -i 's/\r$//' /opt/afime/schedule
CMD ["/opt/afime/schedule", "crond", "-f", "-l", "8", "-L", "/dev/stdout", "-c", "/etc/crontabs"]

# Build the runtime locally as well. Keep upstream's UID and persistent paths.
FROM alpine:3.23.3
RUN apk add --no-cache ca-certificates curl dumb-init icu-libs libgcc libintl libstdc++ tzdata && \
    addgroup -g 1000 -S jacred && adduser -u 1000 -S jacred -G jacred -s /sbin/nologin -h /app && \
    mkdir -p /app/Data/fdb /app/Data/temp /app/Data/tracks /app/config /app/defaults && \
    touch /app/Data/temp/stats.json && chown -R 1000:1000 /app && chmod -R 750 /app
WORKDIR /app
COPY --from=build --chown=1000:1000 --chmod=550 /dist/JacRed /app/JacRed
COPY --from=build --chown=1000:1000 --chmod=750 /dist/wwwroot /app/wwwroot
COPY --from=build --chown=1000:1000 --chmod=750 /dist/Data /app/Data
COPY --from=build --chown=1000:1000 /dist/Data/init.conf /dist/Data/init.yaml /app/defaults/
COPY --from=build --chown=1000:1000 --chmod=550 /src/entrypoint.sh /entrypoint.sh
COPY --from=build /src/LICENSE /app/LICENSE
ENV JACRED_VERSION=f79acac-afime DOTNET_EnableDiagnostics=0 DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=0 \
    DOTNET_USE_POLLING_FILE_WATCHER=1 ASPNETCORE_URLS=http://0.0.0.0:9117 \
    ASPNETCORE_ENVIRONMENT=Production TZ=UTC UMASK=0027
USER jacred:jacred
VOLUME ["/app/Data", "/app/config"]
EXPOSE 9117
HEALTHCHECK --interval=30s --timeout=15s --start-period=45s --retries=3 --start-interval=5s \
    CMD curl -fsS --max-time 10 http://127.0.0.1:9117/health || exit 1
ENTRYPOINT ["dumb-init", "--", "/entrypoint.sh"]
CMD ["./JacRed"]
