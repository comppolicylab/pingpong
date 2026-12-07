ARG PINGPONG_LANDING_IMAGE=pingpong-study-landing:prod

########## Import study landing artifact ##########
FROM ${PINGPONG_LANDING_IMAGE} AS study_landing

########## Build pingpong ##########
FROM node:22.23.5-alpine3.24 AS build_pingpong

RUN npm install -g pnpm@10

WORKDIR /app/pingpong
COPY pingpong/package.json pingpong/pnpm-lock.yaml pingpong/pnpm-workspace.yaml ./

RUN pnpm install --frozen-lockfile

ARG node_env=production
ARG host=0.0.0.0
ARG port=3000
ARG origin=https://localhost

COPY pingpong/src ./src
COPY pingpong/static ./static
COPY pingpong/postcss.config.cjs pingpong/svelte.config.js pingpong/tailwind.config.js pingpong/tsconfig.json pingpong/vite.config.ts ./
ENV VITE_SENTRY_DSN=$sentry_dsn
ENV NODE_ENV=$node_env
ENV HOST=$host
ENV PORT=$port
ENV ORIGIN=$origin
ENV PROTOCOL_HEADER=x-forwarded-proto
ENV HOST_HEADER=x-forwarded-host
ENV BODY_SIZE_LIMIT=512000000
RUN pnpm build -d

########## Final Nginx image ##########
FROM nginx:1.31.10

RUN apt-get update && apt-get install ca-certificates -y && update-ca-certificates

ARG host=0.0.0.0
ARG port=3000
ARG ssl_port=3001

RUN openssl req -x509 -newkey rsa:4096 -sha256 -nodes \
    -keyout /etc/ssl/private/pingpong-self-signed.key \
    -out /etc/ssl/certs/pingpong-self-signed.crt \
    -days 3650 \
    -subj "/C=US/ST=MA/L=Cambridge/O=Harvard Kennedy School/OU=CPL/CN=pingpong-web.private"

ENV NGINX_LISTEN=$host:$port
ENV NGINX_LISTEN_SSL=$host:$ssl_port
ENV NGINX_SSL_CERT=/etc/ssl/certs/pingpong-self-signed.crt
ENV NGINX_SSL_CERT_KEY=/etc/ssl/private/pingpong-self-signed.key
ENV OA_FRAME_ANCESTORS="'none'"

# Use the nginx template stored at repo web/ level
COPY default.conf.template /etc/nginx/templates/

# Import the study host configuration and rendered landing site from its image.
COPY --from=study_landing /etc/nginx/templates/default.conf.template /etc/nginx/templates/study.conf.template
COPY --from=study_landing /usr/share/nginx/html/study /usr/share/nginx/html/study

# Copy the main application build.
COPY --from=build_pingpong /app/pingpong/build /usr/share/nginx/html/pingpong
