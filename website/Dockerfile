FROM nginxinc/nginx-unprivileged:stable-alpine-slim AS nginx

# Keep full-size images at both URLs without shipping unchanged screenshots twice.
FROM nginx AS assets
COPY --chown=nginx:nginx build/ /site/
RUN set -eu; cd /site/shots; \
    if [ -d stable ]; then \
        rm -rf v1.0.39; \
        for file in stable/*.png; do \
            name=${file##*/}; \
            if [ -f "preview/$name" ] && cmp -s "$file" "preview/$name"; then \
                ln -sf "../preview/$name" "$file"; \
            fi; \
        done; \
    fi

FROM nginx
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=assets /site/ /usr/share/nginx/html/
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
