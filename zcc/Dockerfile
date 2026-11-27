# Zscaler Client Connector (Linux) in a systemd container: one container = one enrolled device.
# Enrollment is headless: entrypoint writes /opt/zscaler/.config.ini (cloud, domain, device token, username)
# before systemd starts zsaservice / zstunnel.
FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive container=docker
RUN apt-get update && apt-get install -y --no-install-recommends \
      systemd systemd-sysv dbus ca-certificates curl jq iproute2 iputils-ping procps \
      sudo dmidecode lsb-release kmod libpam-systemd dbus-user-session \
      xvfb xauth \
    && rm -rf /var/lib/apt/lists/*
COPY zscaler-client_*.deb /tmp/zcc.deb
# Postinst expects a real host (sudo, running systemd). Install normally; if postinst still fails in the
# build sandbox, record it as configured and re-run the package's own post-install step tolerantly.
RUN apt-get update \
    && (apt-get install -y --no-install-recommends /tmp/zcc.deb \
        || (echo ">> postinst failed in build; continuing" \
            && printf '#!/bin/sh\nexit 0\n' > /var/lib/dpkg/info/zscaler-client.postinst \
            && dpkg --configure -a \
            && (/opt/zscaler/scripts/install.sh --postInstall > /var/log/zcc-postinstall.log 2>&1 || echo ">> install.sh --postInstall returned non-zero, see /var/log/zcc-postinstall.log"))) \
    && rm -rf /var/lib/apt/lists/* \
    && test -x /opt/zscaler/bin/zsaservice && test -x /opt/zscaler/bin/zstunnel \
    && dpkg -s zscaler-client | grep -q "Status: install ok installed"
# The tray ships as ZSTray.Deb (Qt5) / ZSTray6.Deb (Qt6); the GUI installer normally copies the right one to
# /opt/zscaler/bin/ZSTray. Ubuntu 22.04 has no Qt6 WebEngine and the installer
# deletes the Qt5 build, so pull ZSTray.Deb back out of the package and
# update the tray checksum the installer recorded (zsaservice kills a tray that doesn't match). Fail the build if its libraries are missing.
RUN dpkg-deb --fsys-tarfile /tmp/zcc.deb | tar -x -C / ./opt/zscaler/bin/ZSTray.Deb \
    && rm -f /opt/zscaler/bin/ZSTray && install -m 755 /opt/zscaler/bin/ZSTray.Deb /opt/zscaler/bin/ZSTray \
    && rm -f /tmp/zcc.deb \
    && sum=$(md5sum /opt/zscaler/bin/ZSTray | awk '{print $1}') \
    && sed -i "s/^ZSTray_CHECKSUM=.*/ZSTray_CHECKSUM=\"$sum\"/" /opt/zscaler/.config/.ZCCVersion \
    && grep ZSTray_CHECKSUM /opt/zscaler/.config/.ZCCVersion \
    && missing=$(ldd /opt/zscaler/bin/ZSTray | grep "not found" || true) \
    && if [ -n "$missing" ]; then echo "ZSTray missing libs:"; echo "$missing"; exit 1; fi
# ZCC needs what a desktop has: logind, a logged-in user, a user D-Bus and a display for the tray app.
RUN find /etc/systemd/system /lib/systemd/system \( -name 'systemd-udev*' -o -path '*getty.target.wants/getty@*' \) -delete 2>/dev/null || true \
    && mkdir -p /var/crash \
    && echo 'LANG=C.UTF-8' > /etc/default/locale \
    && (grep -q pam_systemd /etc/pam.d/common-session || echo 'session optional pam_systemd.so' >> /etc/pam.d/common-session) \
    && systemctl unmask systemd-logind.service 2>/dev/null; systemctl enable systemd-logind.service 2>/dev/null; true \
    && useradd -m -u 1000 -s /bin/bash acme
COPY rootfs/ /
# The privileged container can see host VTs. Never let logind start a login
# prompt on them; zcc-session.service provides the simulated user session.
RUN systemctl mask getty@.service console-getty.service container-getty@.service
RUN systemctl enable xvfb.service zcc-session.service
# Simulated hardware identity: dmidecode -s answers come from /etc/zcc-hw.env (written by the entrypoint)
COPY dmidecode-shim.sh /tmp/dmidecode-shim.sh
RUN mv /usr/sbin/dmidecode /usr/sbin/dmidecode.real && install -m 755 /tmp/dmidecode-shim.sh /usr/sbin/dmidecode && rm /tmp/dmidecode-shim.sh
COPY entrypoint.sh /usr/local/bin/zcc-entrypoint
COPY genai-traffic.sh /usr/local/bin/genai-traffic
COPY genai-traffic.service /etc/systemd/system/genai-traffic.service
RUN chmod +x /usr/local/bin/zcc-entrypoint /usr/local/bin/genai-traffic \
    && systemctl enable zsaservice zstunnel genai-traffic 2>/dev/null || true
STOPSIGNAL SIGRTMIN+3
ENTRYPOINT ["/usr/local/bin/zcc-entrypoint"]
