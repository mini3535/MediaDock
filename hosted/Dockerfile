FROM python:3.12-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN mkdir /data && chown 10001:10001 /data && chmod 0700 /data

FROM base AS pocketbase-fetch
ARG TARGETARCH
WORKDIR /build
COPY pocketbase/fetch.py ./fetch.py
RUN python fetch.py "$TARGETARCH"

FROM base AS pocketbase
COPY --from=pocketbase-fetch /build/pocketbase /usr/local/bin/pocketbase
WORKDIR /app
COPY pocketbase/hooks/members.pb.js ./hooks/members.pb.js
COPY pocketbase/migrations/[0-9]*.js ./migrations/
COPY pocketbase/serve.py .
COPY pocketbase/accounts.py .
COPY deployment/database.py .
RUN chmod -R a+rX /app
USER 10001:10001
CMD ["python", "serve.py"]

FROM base AS mediadock
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg openssl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY mediadock ./mediadock
RUN chmod -R a+rX /app
USER 10001:10001
CMD ["python", "-m", "uvicorn", "mediadock.app:app", "--host", "0.0.0.0", "--port", "18115", "--workers", "1", "--limit-concurrency", "80", "--timeout-graceful-shutdown", "20", "--no-proxy-headers", "--no-access-log"]

FROM caddy:2.11.9-builder AS caddy-build
# Docker publishes the external ports. Caddy listens on 8080/8443, so it
# can run under cap_drop: ALL without the low-port capability set by xcaddy.
COPY caddy/webroot /tmp/mediadock-webroot
RUN cd /tmp/mediadock-webroot && go test -mod=readonly ./... && cd /usr/bin && \
    xcaddy build v2.11.9 \
    --with github.com/mini3535/MediaDock/hosted/caddy/webroot=/tmp/mediadock-webroot \
    --with github.com/caddy-dns/cloudflare@v0.2.4 \
    --with github.com/caddy-dns/alidns@v1.0.29 \
    --with github.com/caddy-dns/huaweicloud@v1.0.1 \
    --with github.com/caddy-dns/tencentcloud@v0.4.3 && \
    setcap -r /usr/bin/caddy && test -z "$(getcap /usr/bin/caddy)"

FROM caddy:2.11.9-alpine AS autohttps
COPY --from=caddy-build /usr/bin/caddy /usr/bin/caddy
COPY caddy/entrypoint.sh /usr/local/bin/mediadock-caddy
RUN chmod 0755 /usr/local/bin/mediadock-caddy && chmod 1777 /data /config
ENTRYPOINT ["/usr/local/bin/mediadock-caddy"]
CMD ["run", "--config", "/etc/mediadock/Caddyfile", "--adapter", "caddyfile"]
