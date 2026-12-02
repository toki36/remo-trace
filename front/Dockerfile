FROM node:24-alpine AS development-dependencies-env
COPY . /app
WORKDIR /app
RUN npm ci

FROM node:24-alpine AS production-dependencies-env
COPY ./package.json package-lock.json /app/
WORKDIR /app
RUN npm ci --omit=dev

FROM node:24-alpine AS build-env
COPY . /app/
COPY --from=development-dependencies-env /app/node_modules /app/node_modules
WORKDIR /app
# API の接続先は実行時の環境変数 BACKEND_PUBLIC_URL で渡す（ビルド時に固定しない）。
RUN npm run build

FROM node:24-alpine
COPY --chown=node:node ./package.json package-lock.json /app/
COPY --from=production-dependencies-env --chown=node:node /app/node_modules /app/node_modules
COPY --from=build-env --chown=node:node /app/build /app/build
WORKDIR /app
# Cloud Run は $PORT を渡してくる。ローカルでは compose が上書きする。
ENV HOST=0.0.0.0 \
    PORT=8080
USER node
CMD ["npm", "run", "start"]
