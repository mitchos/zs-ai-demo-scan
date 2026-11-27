#!/bin/sh
# dmidecode shim: answers the identity queries ZCC makes (-s system-uuid / system-serial-number /
# baseboard-serial-number / system-product-name / ...) from this container's simulated hardware profile.
# Anything else is passed to the real dmidecode.
[ -r /etc/zcc-hw.env ] && . /etc/zcc-hw.env
if [ "$1" = "-s" ] && [ -n "$2" ] && [ -n "$HW_UUID" ]; then
  case "$2" in
    system-uuid)               echo "$HW_UUID"; exit 0 ;;
    system-serial-number)      echo "$HW_SERIAL"; exit 0 ;;
    baseboard-serial-number)   echo "$HW_BOARD_SERIAL"; exit 0 ;;
    system-manufacturer|baseboard-manufacturer) echo "$HW_VENDOR"; exit 0 ;;
    system-product-name)       echo "$HW_MODEL"; exit 0 ;;
    baseboard-product-name)    echo "$HW_BOARD"; exit 0 ;;
  esac
fi
exec /usr/sbin/dmidecode.real "$@"
