#!/bin/sh
set -eu
has_credentials=0
for name in CF_API_TOKEN ALIYUN_ACCESS_KEY_ID ALIYUN_ACCESS_KEY_SECRET TENCENTCLOUD_SECRET_ID TENCENTCLOUD_SECRET_KEY HUAWEICLOUD_ACCESS_KEY_ID HUAWEICLOUD_SECRET_ACCESS_KEY; do
    if [ -f "/etc/mediadock/secrets/$name" ]; then
        value=$(cat "/etc/mediadock/secrets/$name")
        export "$name=$value"
        has_credentials=1
    fi
done
# Some DNS plugins include the supplied value in validation errors. Run the
# check privately, including on container restart outside the installer.
if [ "$has_credentials" = 1 ]; then
    case "$1" in
        run|validate)
            if ! caddy validate --config /etc/mediadock/Caddyfile --adapter caddyfile >/dev/null 2>&1; then
                echo 'DNS 配置验证失败，请检查服务商、密钥格式和 Caddyfile。为保护密钥，已隐藏插件报错。' >&2
                exit 1
            fi
            if [ "$1" = validate ]; then exit 0; fi
            ;;
    esac
fi
exec caddy "$@"
