FROM golang:1.25-alpine AS build

WORKDIR /src
COPY go.mod ./
COPY main.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /mock-ir .

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /mock-ir /mock-ir
EXPOSE 8080
ENTRYPOINT ["/mock-ir"]
