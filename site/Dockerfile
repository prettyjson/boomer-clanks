# The website. Build it from the top of the repo, because the pictures and demos are in docs/:
#   docker build -f site/Dockerfile -t boomer-site . && docker run -p 8080:8080 boomer-site
# On Railway, point a new service at this repo. railway.json finds this file.
#
# index.html asks for ../docs/..., which works from a checkout and, at the top of a domain, means /docs/...
FROM caddy:2-alpine
COPY site/Caddyfile /etc/caddy/Caddyfile
COPY site/index.html site/*.png /srv/
COPY docs/*.html /srv/docs/
COPY docs/img /srv/docs/img
