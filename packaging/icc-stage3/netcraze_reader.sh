#!/bin/sh
# Fixed read-only command for the Netcraze monitoring key.
PATH=/bin:/sbin:/opt/bin:/opt/sbin
export PATH
set -eu

awk '
/^cpu / {
  total = $2 + $3 + $4 + $5 + $6 + $7 + $8 + $9
  busy = total - $5 - $6
  printf "{\"cpu_total\":%.0f,\"cpu_busy\":%.0f,", total, busy
  exit
}' /proc/stat
awk '
/^MemTotal:/ { total = $2 * 1024 }
/^MemAvailable:/ { available = $2 * 1024 }
END {
  printf "\"mem_total\":%.0f,", total
  if (available) printf "\"mem_available\":%.0f,", available
}' /proc/meminfo
awk '{printf "\"uptime\":%f,", $1}' /proc/uptime
interface=$(awk '$2 == "00000000" && $1 ~ /^[A-Za-z0-9_.-]+$/ {print $1; exit}' /proc/net/route)
printf '"interface":"%s",' "$interface"
printf '"disks":{'
df -Pk / /opt | awk 'NR > 1 && ($NF == "/" || $NF == "/opt") && !done[$NF]++ {
  if (count++) printf ","
  printf "\"%s\":[%.0f,%.0f]", $NF, $2 * 1024, $4 * 1024
}'
printf '},"links":{'
awk -F: 'NR > 2 {
  name = $1
  gsub(/^[[:space:]]+|[[:space:]]+$/, "", name)
  if (name == "lo" || name !~ /^[A-Za-z0-9_.-]+$/) next
  sample = $2
  gsub(/^[[:space:]]+/, "", sample)
  split(sample, c, /[[:space:]]+/)
  if (count++) printf ","
  printf "\"%s\":[%s,%s,%s,%s,%s,%s]", name, c[1], c[9], c[3], c[11], c[4], c[12]
}' /proc/net/dev
xray=inactive
reverse=inactive
if pidof xray >/dev/null; then xray=active; fi
if pidof autossh >/dev/null; then reverse=active; fi
printf '},"services":{"xray.service":"%s","autossh.service":"%s"}}\n' "$xray" "$reverse"
