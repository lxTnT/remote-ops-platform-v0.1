#!/bin/sh
# Ubuntu host-side test proxies only. Never run a fixture against the host's
# compiled-in Nginx cache paths, even for -t/-T or signalling.
set -eu
[ "$#" -ge 2 ] && [ "$1" = "-c" ] && [ -f "$2" ] || exit 64
case "$2" in /*) ;; *) exit 64 ;; esac
case "$#:${3-}:${4-}" in 2::|3:-t:|3:-T:|4:-s:quit) ;; *) exit 64 ;; esac
# Fail closed if another distribution stores a cache elsewhere.
build=$(/usr/sbin/nginx -V 2>&1)
for pair in client-body:body proxy:proxy fastcgi:fastcgi uwsgi:uwsgi scgi:scgi; do
    case "$build " in
        *" --http-${pair%:*}-temp-path=/var/lib/nginx/${pair#*:} "*) ;;
        *) exit 65 ;;
    esac
done
# A trusted fixture supplies its own pid, logs and loopback listener.
exec unshare --mount --propagation private -- sh -eu -c '
    [ "$(readlink -f /var/lib/nginx)" = /var/lib/nginx ]
    mount -t tmpfs -o size=96m,mode=0755,nodev,nosuid,noexec tmpfs /var/lib/nginx
    exec /usr/sbin/nginx -e stderr "$@"
' fixture-nginx "$@"
