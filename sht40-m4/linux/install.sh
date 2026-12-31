#!/bin/sh
# Run on the board as root, from the directory holding these files.
# Installs the display program and starts its window at boot.
set -e
cd "$(dirname "$0")"
cp sht40_display.py /usr/bin/sht40_display.py
chmod 755 /usr/bin/sht40_display.py
cp sht40-display.service /etc/systemd/system/sht40-display.service
systemctl daemon-reload
systemctl enable sht40-display.service
systemctl restart sht40-display.service
echo "Installed. Run 'sht40_display.py' for terminal output."
