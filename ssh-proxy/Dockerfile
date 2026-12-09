FROM python:3.13-slim

# Build argument to control ansible installation
ARG INSTALL_ANSIBLE=false

WORKDIR /app

# Install system packages and create directories in one layer
RUN apt-get update && apt-get install -y --no-install-recommends \
    iputils-ping \
    traceroute \
    iproute2 \
    net-tools \
    dnsutils \
    curl \
    openssh-client \
    tftpd-hpa \
    nginx \
    openssl \
    supervisor \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /opt/gns3-ssh-proxy && chmod 755 /opt/gns3-ssh-proxy \
    && mkdir -p /opt/gns3-ssh-proxy/tftp && chmod 777 /opt/gns3-ssh-proxy/tftp \
    && openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
       -keyout /etc/nginx/proxy.key -out /etc/nginx/proxy.crt \
       -subj "/CN=gns3-ssh-proxy" \
    && mkdir -p /var/log/supervisor && chmod 700 /var/log/supervisor

# 0.7.0 (GM-139):
# - /local/execute runs commands as `runner`, not root (PROXY_EXEC_USER)
# - ping must work for runner: the main proxy's host network may not allow ICMP sockets
# - /run/gns3-proxy holds the ubridge port file of the gns3-ssh-proxy-ubridge container
#   (user nobody); a new volume mounted there copies this owner
RUN groupadd --system --gid 10001 runner \
    && useradd --system --uid 10001 --gid runner --create-home --home-dir /home/runner \
       --shell /bin/bash runner \
    && chmod u+s /usr/bin/ping \
    && mkdir -p /run/gns3-proxy && chown 65534:65534 /run/gns3-proxy

# Copy and install base Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code (most frequently changing layer)
COPY server/ ./server/

# Copy static files for web UI (v0.4.0)
COPY static/ ./static/

# Copy nginx and supervisor configurations
COPY config/nginx.conf /etc/nginx/sites-available/default
COPY config/supervisord.conf /etc/supervisor/conf.d/supervisord.conf

# Copy entrypoint script
COPY docker-entrypoint.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# Expose ports
# Port 8022: Unified nginx port (FastAPI + device reverse proxy)
# Port 69/udp: TFTP server
EXPOSE 8022 69/udp

# Environment variables (can be overridden)
ENV API_PORT=8022
ENV LOG_LEVEL=INFO
ENV MAX_BUFFER_SIZE=10485760
ENV TRIM_BUFFER_SIZE=5242880
ENV MAX_HISTORY_JOBS=1000

# Run entrypoint script which ensures TFTP directory exists and starts supervisor
CMD ["/usr/local/bin/docker-entrypoint.sh"]
