#!/bin/sh
set -eu
umask 077
case "${ADMIN_PASSWORD:-}" in
  ''|*[!a-zA-Z0-9_-]*) echo 'Use a nonempty alphanumeric, underscore or hyphen Fuseki password.' >&2; exit 1 ;;
esac
# Use a private runtime configuration. Never put the password in the image.
# Keep the existing 5.x configuration available for rollback.
if [ -f /fuseki/shiro.ini ] && ! grep -q '^# Managed by Aegis$' /fuseki/shiro.ini; then
    if [ -e /fuseki/shiro.ini.original ]; then
        echo 'Save the custom shiro.ini and its original before upgrading.' >&2
        exit 1
    fi
    cp /fuseki/shiro.ini /fuseki/shiro.ini.original
fi
tmp=$(mktemp /fuseki/.shiro.XXXXXX)
cat > "$tmp" <<EOF
# Managed by Aegis
[main]
ssl.enabled = false

[users]
admin = $ADMIN_PASSWORD,admin

[urls]
/$/ping = anon
/** = authcBasic,roles[admin]
EOF
mv "$tmp" /fuseki/shiro.ini
unset ADMIN_PASSWORD
exec /opt/fuseki/fuseki-server
