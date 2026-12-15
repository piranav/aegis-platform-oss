# syntax=docker/dockerfile:1.7
FROM debian:trixie-slim AS download
ADD --checksum=sha256:0348bd6482c56e989c303a12066d519db124cf8bf916c48b5700058265b63173 https://repo.maven.apache.org/maven2/org/apache/jena/apache-jena-fuseki/6.3.0/apache-jena-fuseki-6.3.0.tar.gz /tmp/server.tar.gz
RUN mkdir /server && tar -xzf /tmp/server.tar.gz -C /server --strip-components=1

FROM alpine:3.24
# Preserve ownership of existing Fuseki data volumes.
RUN apk upgrade --no-cache \
    && apk add --no-cache openjdk21-jre-headless bash ca-certificates \
    && mkdir /fuseki && chown 100:101 /fuseki
COPY --from=download /server /opt/fuseki
COPY --chmod=755 start.sh /usr/local/bin/start-fuseki
ENV FUSEKI_HOME=/opt/fuseki FUSEKI_BASE=/fuseki
WORKDIR /fuseki
USER 100:101
EXPOSE 3030
ENTRYPOINT ["/usr/local/bin/start-fuseki"]
