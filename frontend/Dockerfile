# FE-004 production image.  The build host creates frontend/dist from the
# frozen source tree before invoking this Dockerfile; Ubuntu never runs npm.
FROM nginx:1.27-alpine

ARG SOURCE_COMMIT
ARG BUILD_MODE=online
LABEL org.opencontainers.image.title="RemoteOps frontend" \
      org.opencontainers.image.description="Frozen Vue production frontend" \
      org.opencontainers.image.revision="$SOURCE_COMMIT" \
      com.remoteops.build.mode="$BUILD_MODE"

RUN rm -f /etc/nginx/conf.d/default.conf
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY dist/ /usr/share/nginx/html/

# Public assets must be readable by the default Nginx worker even when the
# frozen build context was produced with a restrictive umask. Find's default
# physical walk skips symlinks; chmod preserves COPY's root ownership.
RUN test -d /usr/share/nginx/html && test ! -L /usr/share/nginx/html \
    && find /usr/share/nginx/html -type d -exec chmod 0755 {} + \
    && find /usr/share/nginx/html -type f -exec chmod 0644 {} +

EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=12 CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1
