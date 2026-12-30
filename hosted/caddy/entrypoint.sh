#!/bin/sh
set -eu
for name in CF_API_TOKEN ALIYUN_ACCESS_KEY_ID ALIYUN_ACCESS_KEY_SECRET TENCENTCLOUD_SECRET_ID TENCENTCLOUD_SECRET_KEY; do
    if [ -f "/etc/mediadock/secrets/$name" ]; then
        value=$(cat "/etc/mediadock/secrets/$name")
        export "$name=$value"
    fi
done
exec caddy "$@"
