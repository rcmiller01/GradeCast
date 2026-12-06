# Frontend Dockerfile for production
# Use ECR Public Gallery mirror to avoid Docker Hub rate limits in CodeBuild
FROM public.ecr.aws/docker/library/node:20-alpine AS builder

# Build arguments. The four sign-in settings have no defaults on purpose: `npm run build` refuses a
# build that does not say what it is for (vite.config.ts, alpha plan M1.7), so an image built
# without them fails instead of shipping with development sign-in. A deployed image needs
# VITE_APP_ENV=beta or production, VITE_BETA_AUTH_STRICT=true, VITE_ALLOW_DEV_AUTH_FALLBACKS=false
# and VITE_ALLOW_X_USER_ID_AUTH=false.
ARG VITE_API_URL=http://localhost:5031
ARG VITE_APP_ENV
ARG VITE_BETA_AUTH_STRICT
ARG VITE_ALLOW_DEV_AUTH_FALLBACKS
ARG VITE_ALLOW_X_USER_ID_AUTH

WORKDIR /workspace/impressable-pwa

# Copy package files
COPY impressable-pwa/package*.json ./
RUN npm ci

# Copy the PWA plus the shared family policy consumed by AuditPage. Keeping
# the repository layout here preserves the same ../../../config import used
# by local development while retaining one canonical policy file.
COPY impressable-pwa/ ./
COPY config/audit_family_policy.json /workspace/config/audit_family_policy.json
ENV VITE_API_BASE_URL=${VITE_API_URL}
ENV VITE_API_URL=${VITE_API_URL}
ENV VITE_APP_ENV=${VITE_APP_ENV}
ENV VITE_BETA_AUTH_STRICT=${VITE_BETA_AUTH_STRICT}
ENV VITE_ALLOW_DEV_AUTH_FALLBACKS=${VITE_ALLOW_DEV_AUTH_FALLBACKS}
ENV VITE_ALLOW_X_USER_ID_AUTH=${VITE_ALLOW_X_USER_ID_AUTH}
RUN npm run build

# Production nginx image
FROM public.ecr.aws/docker/library/nginx:alpine

# Copy built assets
COPY --from=builder /workspace/impressable-pwa/dist /usr/share/nginx/html

# Files under public/ are copied verbatim and keep their source permissions,
# which are 0700 in this repo. nginx workers run as the unprivileged `nginx`
# user, so without this every public/ asset (images/, audit-imports/) 403s.
RUN chmod -R a+rX /usr/share/nginx/html

# Copy nginx config
COPY impressable-pwa/nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
