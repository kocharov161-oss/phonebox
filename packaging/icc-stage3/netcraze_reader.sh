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
printf '},"temperatures":{'
comma=''
for zone in /sys/class/thermal/thermal_zone*; do
  [ -r "$zone/type" ] && [ -r "$zone/temp" ] || continue
  read -r ident < "$zone/type" || continue
  read -r milli < "$zone/temp" || continue
  case "$ident" in ''|*[!A-Za-z0-9_]*) continue;; esac
  case "$milli" in ''|*[!0-9]*) continue;; esac
  [ "$milli" -le 150000 ] || continue
  awk -v key="$ident" -v value="$milli" -v comma="$comma" 'BEGIN {printf "%s\"%s\":%.3f",comma,key,value/1000}'
  comma=','
done
printf '},"interface_meta":{'
comma=''
for iface in /sys/class/net/*; do
  name=${iface##*/}
  case "$name" in ''|*[!A-Za-z0-9_.-]*) continue;; esac
  read -r state < "$iface/operstate" || continue
  case "$state" in ''|*[!a-z]*) continue;; esac
  speed=null
  if [ -r "$iface/speed" ] && read -r mbps < "$iface/speed" 2>/dev/null; then
    case "$mbps" in ''|0|*[!0-9]*) :;; *) speed=$mbps;; esac
  fi
  printf '%s"%s":{"state":"%s","speed":%s}' "$comma" "$name" "$state" "$speed"
  comma=','
done
printf '},"services":{"xray.service":"%s","autossh.service":"%s"}}\n' "$xray" "$reverse"
