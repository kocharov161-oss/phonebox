# Infrastructure Control Center

New Oracle runs the collector and Prometheus as separate services. The collector exposes
`127.0.0.1:9185` and writes a display-only projection under `/run/icc-view`. The Remote agent
reads that file and serves existing PhoneBox page and pushed-value formats to paired devices.
Keep the registry root-owned. The collector has no control endpoints.

The registry at (/etc/icc/registry.json) is the authority. Each target has a stable `id`,
`name`, `role`, `kind`, `lifecycle` and `interval`. SSH targets also need host, port, account
and a credential reference. Enable only after checking the host key and remote reader.
Use an atomic rename when applying an edit and validate first with
`python3 /opt/icc/collector.py --check /path/to/new-registry.json`. An active target is polled,
a pending target is shown with its provision status and a disabled target is hidden and no
longer polled. Prometheus history is retained under the original node ID until retention.
Use a new ID for a replacement machine if its data series should remain distinct.

Install `collector.py` and `linux_reader.py` in `/opt/icc`. Install the sysusers file under
`/etc/sysusers.d`, the registry and Prometheus configuration in `/etc/icc`, and both units
under `/etc/systemd/system`. Use the ARM64 binaries from the signed Ubuntu package index and
check the package SHA-256 before extracting Prometheus and promtool into `/opt/icc`.
Run `promtool check config` and `systemd-analyze verify` before enabling both units.
Monitor disk use. Prometheus retains 30 days or 4 GB of persistent blocks, with additional space
needed by the WAL and head. Neither HTTP listener is exposed publicly.

Generate the SSH key as the collector on A1. Keep the private key in the collector's state
directory with mode 0600. Maintain a pinned `known_hosts` there. On a Linux target put
the fixed reader under `/usr/local/libexec/icc-linux-reader` with root ownership and use
a password-locked account with exactly one authorized key restricted by source, forced
command and `restrict`. The reader ignores supplied commands and does not use sudo.
Root keeps ownership of the account's home, SSH directory, and authorized_keys.

For Netcraze, use a separate A1 key and pin the router behind the `icc-netcraze` host-key alias.
The dedicated Laboratory account runs only `nc` to the existing loopback reverse SSH listener.
Netcraze's Dropbear key is forced to run `netcraze_reader.sh` and disallows PTY and forwarding.
Back up both authorization files before changing either. The router uses its existing tunnel.

ICEBOOK uses the optional `icc-icebook-health` timer and its root-owned local status file.
NVMe or HDD SMART is checked every 30 minutes with standby detection. The local Restic
repository is read every six hours with cache and locking disabled. The status file contains
the latest observed snapshot time and SMART summaries. It excludes credentials and snapshot lists.

A healthy collector produces `icc_target_up`, resource measurements and a last-success time.
Interface drop counters indicate local drops. Verify VPN paths against tunnel-specific
observations where available. The reader only reports backup or disk-health evidence provided
through an authorized local observation. Keep incomplete series visibly missing.

For rollback, restore the previous verified PhoneBox binary and restart the Remote unit while
retaining its state and keys. Disable and stop `icc-prometheus.service` and
`icc-collector.service` and preserve their state. Disable one target via the registry
before removing its dedicated key. Preserve the original SSH access path on every target.
ICEBOOK's WAN allowlist rollback requires validating the saved configuration before reloading
the separate WAN service. On Netcraze remove only the tagged ICC key and retain the other
Dropbear keys. On Laboratory remove the dedicated relay key when retiring that route.
