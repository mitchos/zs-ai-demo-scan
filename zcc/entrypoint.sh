#!/bin/bash
# Runs before systemd: unique device identity + headless enrollment config, then hands over to systemd.
set -e
: "${ZCC_CLOUD:?set ZCC_CLOUD (e.g. zscalertwo)}"
: "${ZCC_USER_DOMAIN:?set ZCC_USER_DOMAIN (e.g. example.com)}"
: "${ZCC_DEVICE_TOKEN:?set ZCC_DEVICE_TOKEN in .env}"
: "${ZCC_USERNAME:?set ZCC_USERNAME per container}"

# Each container must look like a different device
if [ ! -s /etc/machine-id ] || [ "$(cat /etc/machine-id)" = "uninitialized" ]; then
  cat /proc/sys/kernel/random/uuid | tr -d '-' > /etc/machine-id
fi
cp /etc/machine-id /var/lib/dbus/machine-id 2>/dev/null || true

# Simulated hardware identity (vendor/model/serials/UUID), stable per hostname so restarts don't
# register a new device. ZCC reads /sys/devices/virtual/dmi/id/* (tray: model, vendor; service: UUID)
# and dmidecode -s (UUID, serials); both are answered from this profile.
H=$(printf '%s-zs-ai-demo' "$(hostname)" | md5sum | cut -c1-32)
HW_VENDOR=${ZCC_HW_VENDOR:-LENOVO}
HW_MODEL=${ZCC_HW_MODEL:-ThinkPad X1 Carbon Gen 11}
HW_BOARD=${ZCC_HW_BOARD:-$HW_MODEL}
HW_UUID=${ZCC_HW_UUID:-$(echo "$H" | sed -E 's/(.{8})(.{4})(.{4})(.{4})(.{12})/\1-\2-\3-\4-\5/' | tr a-f A-F)}
HW_SERIAL=${ZCC_HW_SERIAL:-$(echo "$H" | cut -c1-8 | tr a-f A-F)}
HW_BOARD_SERIAL=${ZCC_HW_BOARD_SERIAL:-L1HF$(echo "$H" | cut -c9-18 | tr a-f A-F)}
cat > /etc/zcc-hw.env <<EOV
HW_VENDOR="$HW_VENDOR"
HW_MODEL="$HW_MODEL"
HW_BOARD="$HW_BOARD"
HW_UUID="$HW_UUID"
HW_SERIAL="$HW_SERIAL"
HW_BOARD_SERIAL="$HW_BOARD_SERIAL"
EOV
chmod 644 /etc/zcc-hw.env
mkdir -p /var/lib/zcc-hw
dmi=/sys/devices/virtual/dmi/id
for kv in "sys_vendor=$HW_VENDOR" "product_name=$HW_MODEL" "product_version=$HW_MODEL" \
          "board_vendor=$HW_VENDOR" "board_name=$HW_BOARD" "product_uuid=$HW_UUID" \
          "product_serial=$HW_SERIAL" "board_serial=$HW_BOARD_SERIAL"; do
  f=${kv%%=*}; v=${kv#*=}
  printf '%s\n' "$v" > /var/lib/zcc-hw/$f; chmod 444 /var/lib/zcc-hw/$f
  if [ -e "$dmi/$f" ]; then mount --bind /var/lib/zcc-hw/$f "$dmi/$f" || echo "WARN: could not override $f"; fi
done
# Installer's cached hardware info (written at build with blanks because /dev/mem isn't available)
mkdir -p /opt/zscaler/.config
printf 'system-uuid : %s\nbaseboard-serial-number : %s\nsystem-serial-number : %s\n' \
  "$HW_UUID" "$HW_BOARD_SERIAL" "$HW_SERIAL" > /opt/zscaler/.config/.HWInfo
chmod 600 /opt/zscaler/.config/.HWInfo
echo "Simulated hardware: $HW_VENDOR $HW_MODEL (serial $HW_SERIAL)"

# Optional: trust the Zscaler root CA for inspected HTTPS (drop .crt files in ./zcc/ca)
if ls /zcc-ca/*.crt >/dev/null 2>&1; then cp /zcc-ca/*.crt /usr/local/share/ca-certificates/ && update-ca-certificates >/dev/null; fi

# Same line the package's debconf script writes (zscaler.config)
mkdir -p /opt/zscaler
echo "hideAppUIOnLaunch=1&deviceToken=${ZCC_DEVICE_TOKEN}&wait=false&cloud=${ZCC_CLOUD}&token=&userName=${ZCC_USERNAME}&externalRedirect=&strictEnforcement=0&userDomain=${ZCC_USER_DOMAIN}&fips=0&mode=0&MAapiEncPubKey=" > /opt/zscaler/.config.ini
# Installer (zscaler.config) leaves this at the default 644: ZSTray runs as the user and must read it.
# With 600 the tray cannot read it, its memory runs away (~10 GiB in 5 s) and the host OOM killer takes it.
chmod 644 /opt/zscaler/.config.ini

# Pass persona settings to the traffic unit
env | grep -E '^(GENAI_|ZCC_USERNAME)' > /etc/genai-traffic.env || true
exec /sbin/init
