FROM debian:bookworm-20251117-slim
RUN apt-get update && apt-get install -y --no-install-recommends gocryptfs fuse3 && rm -rf /var/lib/apt/lists/* \
    && echo user_allow_other > /etc/fuse.conf && useradd --system --uid 999 --user-group --no-create-home vault
COPY vault.sh /vault.sh
ENTRYPOINT ["/vault.sh"]
