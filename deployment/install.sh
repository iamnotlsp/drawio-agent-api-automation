#!/bin/bash
# Run once as root with the PUBLIC deployment key. Does not restart services.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
if [[ $EUID != 0 || $# != 1 ]]; then
  echo "Usage: sudo bash install.sh /absolute/path/to/drawio_cd.pub" >&2
  exit 1
fi
test -x /usr/bin/python3
/usr/bin/python3 -I -c 'import sys; assert sys.version_info >= (3, 6, 8), "Python 3.6.8+ required"'
/usr/bin/python3 -I -B -c 'import runpy; runpy.run_path("activate.py")'
command -v sudo >/dev/null
command -v visudo >/dev/null
docker compose version
test -s /www/wwwroot/drawio-agent/docker-compose.override.yml
test -s /www/wwwroot/drawio-web/index.html
key=$(tr -d '\r' < "$1")
[[ "$key" =~ ^ssh-ed25519[[:space:]][a-zA-Z0-9+/=]+([[:space:]][a-zA-Z0-9@._-]+)?$ ]]
ssh-keygen -lf "$1"
user=drawio-deploy
home=/var/lib/drawio-deploy
if id "$user" >/dev/null 2>&1; then
  [[ "$(getent passwd "$user" | cut -d: -f6)" == "$home" && -f "$home/.managed-by-drawio-cd" ]] ||
    { echo "Refusing to replace an existing account" >&2; exit 1; }
else
  test ! -e "$home"
  useradd -r -M -d "$home" -s /bin/sh "$user"
  install -d -m 755 -o root -g root "$home"
  touch "$home/.managed-by-drawio-cd"
fi
install -d -o root -g root -m 755 "$home/.ssh"
install -d -o root -g root -m 700 /var/lib/drawio-cd
install -o root -g root -m 755 activate.py /usr/local/sbin/drawio-deploy
rule=$(mktemp)
trap 'rm -f "$rule"' EXIT
printf '%s\n' 'Defaults:drawio-deploy !requiretty' \
  'drawio-deploy ALL=(root) NOPASSWD: /usr/local/sbin/drawio-deploy ""' > "$rule"
visudo -cf "$rule"
install -o root -g root -m 440 "$rule" /etc/sudoers.d/drawio-deploy
printf 'restrict,command="sudo -n /usr/local/sbin/drawio-deploy" %s\n' "$key" > "$home/.ssh/authorized_keys"
chmod 644 "$home/.ssh/authorized_keys"
if command -v restorecon >/dev/null; then
  restorecon -R "$home/.ssh" /usr/local/sbin/drawio-deploy
fi
echo "Receiver installed. No live service was changed."
