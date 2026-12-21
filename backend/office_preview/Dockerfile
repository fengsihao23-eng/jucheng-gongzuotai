# 只沿用工作台网关镜像的公共 CA，允许在精简系统上验证 HTTPS 软件源。
FROM nginx:1.27 AS certificates
FROM debian:trixie-slim
COPY --from=certificates /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
ARG APT_MIRROR=
RUN set -eux; \
    if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org/debian|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi; \
    apt-get -o Acquire::https::CaInfo=/etc/ssl/certs/ca-certificates.crt -o Acquire::Retries=3 update; \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::https::CaInfo=/etc/ssl/certs/ca-certificates.crt -o Acquire::Retries=3 install -y --no-install-recommends \
      libreoffice-writer libreoffice-impress libreoffice-calc libreoffice-math \
      ca-certificates fontconfig fonts-noto-cjk fonts-noto-core fonts-liberation2 fonts-crosextra-carlito \
      fonts-crosextra-caladea fonts-wqy-zenhei fonts-opensymbol; \
    rm -rf /var/lib/apt/lists/*
COPY aliases.conf /etc/fonts/conf.d/39-xiaoju-office.conf
RUN fc-cache -f
COPY render.sh /usr/local/bin/render-office
ENV HOME=/tmp LANG=C.UTF-8 SAL_USE_VCLPLUGIN=svp OMP_NUM_THREADS=1
WORKDIR /tmp
USER 10001:10001
ENTRYPOINT ["/bin/sh", "/usr/local/bin/render-office"]
