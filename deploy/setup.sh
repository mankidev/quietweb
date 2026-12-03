#!/bin/sh
set -eu
REPO=git@github.com:mankidev/quietweb.git
id quietweb >/dev/null 2>&1 || useradd --system --home-dir /var/lib/quietweb --create-home --shell /usr/sbin/nologin quietweb
cd /var/lib/quietweb
[ -f deploy_key ] || sudo -u quietweb ssh-keygen -q -t ed25519 -N "" -C quietweb-crawler -f deploy_key
if [ ! -d repo ]; then
  sudo -u quietweb env GIT_SSH_COMMAND="ssh -i /var/lib/quietweb/deploy_key -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new" git clone -q "$REPO" repo
  sudo -u quietweb git -C repo config user.name quietweb-crawler
  sudo -u quietweb git -C repo config user.email quietweb-crawler@users.noreply.github.com
fi
install -m 644 repo/deploy/quietweb.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now quietweb.service
