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
# API の接続先。ビルド時に埋め込むので、compose などから --build-arg で差し替えられる。
ARG VITE_API_BASE_URL=http://localhost:8080
RUN npm run build

FROM node:24-alpine
COPY --chown=node:node ./package.json package-lock.json /app/
COPY --from=production-dependencies-env --chown=node:node /app/node_modules /app/node_modules
COPY --from=build-env --chown=node:node /app/build /app/build
WORKDIR /app
USER node
CMD ["npm", "run", "start"]
