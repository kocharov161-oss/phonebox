#!/bin/sh
set -eu

apply() {
    table_chain=$1
    shift
    if ! /usr/sbin/iptables -w -C "$table_chain" "$@"; then
        /usr/sbin/iptables -w -I "$table_chain" 1 "$@"
    fi
}

remove() {
    table_chain=$1
    shift
    if /usr/sbin/iptables -w -C "$table_chain" "$@"; then
        /usr/sbin/iptables -w -D "$table_chain" "$@"
    fi
}

case "$1" in
    expose) operation=apply ;;
    hide) operation=remove ;;
    block-egress|unblock-egress)
        uid=$(id -u phonebox-remote)
        operation=apply
        [ "$1" = block-egress ] || operation=remove
        set -- OUTPUT ! -o lo -m owner --uid-owner "$uid" -m conntrack --ctstate NEW
        "$operation" "$@" -m comment --comment phonebox-remote-egress -j REJECT
        exit 0
        ;;
    *) exit 2 ;;
esac

set -- INPUT -i "${PHONEBOX_REMOTE_IFACE:?}" -d "${PHONEBOX_REMOTE_BIND:?}" -p tcp
set -- "$@" --dport 8443 --syn -m conntrack --ctstate NEW
"$operation" "$@" -m comment --comment phonebox-remote-8443 -j ACCEPT
