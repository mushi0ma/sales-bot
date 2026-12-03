# The operator panel: built with Node, served as static files by Caddy on :8080 (the public Caddy routes /panel/ here).
FROM node:24-alpine@sha256:da569d43a16b0fb87cfd57abdbf55e8bf7175a19683ebca4328bbddb68061a4c AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM caddy:2.11.8-alpine@sha256:f6228111e5fafa1a5238258d0858e103f10599b8d1659a146e7726681a002bb9
COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/dist /srv/panel
