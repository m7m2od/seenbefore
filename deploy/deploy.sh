#!/bin/sh
# Deploy the committed code (git HEAD, not the working tree) to the VPS and restart our units.
#
#   git HEAD -> temp folder -> rsync -> vps:/opt/seenbefore/app     (data stays in /opt/seenbefore/data)
#   deploy/*.service -> /etc/systemd/system -> daemon-reload -> restart shop-a, shop-b, agents, chaos, web
#
# Touches only our files and our units. Meko (seenbefore-meko) is not restarted.
# One-time setup on the server, not done here: a user `seenbefore` with home /opt/seenbefore, and Meko installed for it.
# After each restart (45 s apart) it prints the box's health and stops our units if the box looks unwell:
# memory under 120 MB, 5-min load over 3, or a neighbour on a shared box in trouble. The neighbours to
# protect are optional and local: put them in deploy/local.env (not in git), for example
#   HOST=myserver  KEEP_UNIT=some.service  KEEP_LINK=eth1  KEEP_DNS=10.0.0.1
set -eu
cd "$(dirname "$0")/.."
HOST=vps KEEP_UNIT= KEEP_LINK= KEEP_DNS=
[ -f deploy/local.env ] && . deploy/local.env
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git archive HEAD | tar -x -C "$tmp"
echo "deploying commit $(git log -1 --format='%h %s')"

ssh $HOST 'install -d -o seenbefore -g seenbefore -m 750 /opt/seenbefore/app /opt/seenbefore/data'
rsync -a --delete --exclude .env "$tmp"/ $HOST:/opt/seenbefore/app/
scp -q .env $HOST:/opt/seenbefore/app/.env                  # the OpenAI key; never printed
scp -q deploy/seenbefore-*.service deploy/seenbefore.slice $HOST:/etc/systemd/system/

ssh $HOST "KEEP_UNIT='$KEEP_UNIT' KEEP_LINK='$KEEP_LINK' KEEP_DNS='$KEEP_DNS' sh -s" <<'EOF'
set -eu
chown -R seenbefore:seenbefore /opt/seenbefore/app
chmod 600 /opt/seenbefore/app/.env
systemctl daemon-reload
dns() {  # 20 timed queries to the DNS server on this box; prints "answered median_ms"
  for i in $(seq 20); do dig +tries=1 +time=2 @$KEEP_DNS example.com | awk '/Query time/ {print $4}'; done |
    sort -n | awk '{a[NR]=$1} END {print NR, (NR ? a[int((NR+1)/2)] : 0)}'
}
health() {
  avail=$(free -m | awk '/^Mem:/ {print $7}')
  load5=$(cut -d' ' -f2 /proc/loadavg)
  bad=
  [ "$avail" -lt 120 ] && bad="memory low"
  awk -v l="$load5" 'BEGIN {exit !(l > 3.0)}' && bad="load high"
  [ -n "$KEEP_UNIT" ] && ! systemctl is-active -q "$KEEP_UNIT" && bad="$KEEP_UNIT is down"
  [ -n "$KEEP_LINK" ] && ! ip link show "$KEEP_LINK" | grep -q UP && bad="$KEEP_LINK is down"
  if [ -n "$KEEP_DNS" ]; then
    set -- $(dns); base=${base:-$2}
    echo "  DNS $1/20 answered, median $2 ms"
    { [ "$1" -lt 20 ] || { [ "$2" -gt 50 ] && [ "$2" -gt $((3 * base)) ]; }; } && bad="DNS slow"
  fi
  echo "  mem available ${avail} MB, load $(cut -d' ' -f1-3 /proc/loadavg),"\
       "slice $(($(cat /sys/fs/cgroup/seenbefore.slice/memory.current) / 1048576)) MB"
  if [ -n "$bad" ]; then
    echo "  UNHEALTHY ($bad): stopping our units (not Meko)"
    systemctl stop seenbefore-shop-a seenbefore-shop-b seenbefore-agents seenbefore-chaos seenbefore-web
    exit 1
  fi
}
echo "before:"; health
for u in shop-a shop-b agents chaos web; do
  systemctl enable -q seenbefore-$u
  systemctl restart seenbefore-$u
  sleep 45
  echo "seenbefore-$u: $(systemctl is-active seenbefore-$u)"; health
done
ss -tlnp | grep -E ':(7777|8080|8081|8082) '
EOF
