# PhoneBox Remote on New Oracle

This opt-in mode serves one monitoring panel over direct HTTPS. Its four public operations are `POST /api/pair/claim`, `GET /api/config`, `GET /api/state` and `GET /api/stream`. It runs alongside the normal PhoneBox agent. The editor and QR actions listen on loopback.

Use the signed PhoneBox Remote build from the same workflow as the ARM64 agent. It installs as `net.oxog.phonebox.deskpanel.remote`. The release job verifies the signing certificate. The fork key is separate from upstream, so the new application installs alongside an existing upstream APK.

The server accepts an explicit IPv4 bind address and either a canonical IPv4 address or an ASCII DNS name as its advertised host. DNS must resolve to the public endpoint. The HTTPS certificate is pinned from the local pairing QR. Mobile claims cannot change the pinned host or port. Pairing codes are single-use for five minutes. The server stores hashes of device tokens and the editor can revoke them.

For A1, install the published agent and the seed configuration in `/opt/phonebox-remote`. Install the sysusers definition, environment file and three service units as root. Set the bind address, advertised host and interface in `/etc/phonebox-remote.env`. Start `phonebox-remote.service` first and verify the editor and the read-only API locally. Then enable that service and `phonebox-remote-public.service` when TCP/8443 is ready for the intended audience. The firewall helpers use explicit rules tagged for this service.

Access the pairing editor through authenticated SSH local forwarding to `127.0.0.1:18765` on A1. Generate a QR, scan it within PhoneBox Remote, and compare the check code before confirming. The app reconnects using the saved endpoint and pin.

Rollback starts by disabling and stopping `phonebox-remote-public.service`. Disable and stop only `phonebox-remote.service` next. Leave its state and the fork signing key in protected storage. The original PhoneBox and VPN run independently.
