# syntax=docker/dockerfile:1
ARG NODE=22
ARG REG=registry.corp.example:5000
FROM --platform=$BUILDPLATFORM node:${NODE}-alpine AS build
ARG NODE=18
RUN echo \
  FROM not-an-image
COPY --from=ghcr.io/astral-sh/uv:0.5.1 /uv /bin/
FROM ${REG}/team/base:1.0 AS base
FROM scratch AS empty
FROM docker.io/library/nginx@sha256:0123456789abcdef AS web
COPY --from=build /app /app
COPY --from=0 /x /x
FROM base
