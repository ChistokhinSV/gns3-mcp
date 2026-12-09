#!/bin/bash
set -e

# Create TFTP directory if it doesn't exist (handles mounted volumes)
mkdir -p /opt/gns3-ssh-proxy/tftp
chmod 777 /opt/gns3-ssh-proxy/tftp

# /local/execute commands run as `runner` (0.7.0): let its group create files in the
# shared folder; the sticky bit keeps it from replacing files of others (widgets.json)
if getent group runner >/dev/null; then
    chgrp runner /opt/gns3-ssh-proxy && chmod 3775 /opt/gns3-ssh-proxy
fi

# Start supervisord
exec /usr/bin/supervisord -c /etc/supervisor/conf.d/supervisord.conf
