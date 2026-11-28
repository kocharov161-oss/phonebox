"""Exercise the published agent over TLS without carrying credentials into logs."""

import hashlib
import gzip
import html
import http.client
import json
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def ports():
    with socket.socket() as one, socket.socket() as two:
        one.bind(("127.0.0.1", 0))
        two.bind(("127.0.0.1", 0))
        return one.getsockname()[1], two.getsockname()[1]


def main(binary):
    editor, mobile = ports()
    with tempfile.TemporaryDirectory() as folder:
        config = Path(folder) / "config.json"
        config.write_text("{}", encoding="utf-8")
        view = Path(folder) / "panel.json"
        view.write_text(json.dumps([{"id": "first-node", "name": "First node",
                                     "rows": [{"label": "CPU", "value": "2.22 %", "level": ""}]}]))
        args = [binary, "--config", str(config), "--port", str(editor), "--remote-port", str(mobile),
                "--remote-bind", "127.0.0.1", "--remote-host", "phone.example.org", "--monitoring-view", str(view)]
        process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            def request(port, method, path, data=None, pin=None, token=None, stream=False):
                if pin:
                    c = http.client.HTTPSConnection("127.0.0.1", port, timeout=4,
                                                    context=ssl._create_unverified_context())
                    c.connect()
                    assert hashlib.sha256(c.sock.getpeercert(binary_form=True)).hexdigest() == pin
                else:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
                try:
                    headers = {"Content-Type": "application/json"} if data else {}
                    if token:
                        headers["Authorization"] = "Bearer " + token
                    c.request(method, path, json.dumps(data) if data else None, headers)
                    r = c.getresponse()
                    return r.status, r.readline() if stream else r.read()
                finally:
                    c.close()

            for _ in range(60):
                if process.poll() is not None:
                    raise RuntimeError("agent exited before the editor was ready")
                try:
                    if request(editor, "GET", "/")[0] == 200:
                        break
                except OSError:
                    pass
                time.sleep(.25)
            else:
                raise RuntimeError("agent did not start")

            status, page = request(editor, "POST", "/remote-pair")
            assert status == 200 and b"<svg" in page
            uri = html.unescape(re.search(r'href="(phonebox-remote://[^"]+)"', page.decode()).group(1))
            q = parse_qs(urlsplit(uri).query)
            pin = q["fp"][0]
            assert q["h"] == ["phone.example.org"] and q["port"] == [str(mobile)]
            assert request(mobile, "GET", "/api/state", pin=pin)[0] == 403
            assert request(mobile, "GET", "/api/push", pin=pin)[0] == 403
            claim = {"code": q["c"][0]}
            status, data = request(mobile, "POST", "/api/pair/claim", claim, pin)
            assert status == 200
            paired = json.loads(data)
            assert paired["hosts"] == q["h"] and paired["port"] == mobile and paired["fingerprint"] == pin
            assert request(mobile, "POST", "/api/pair/claim", claim, pin)[0] == 403
            token = paired["token"]
            def get(path):
                status, body = request(mobile, "GET", path, pin=pin, token=token)
                assert status == 200
                return json.loads(body)

            first = get("/api/config")
            assert [p["id"] for p in first["config"]["pages"]] == ["first-node"]
            first_push = get("/api/push")
            assert first_push["items"]["icc-first-node-0"]["data"]["items"][0]["value"] == "2.22 %"
            compressed = http.client.HTTPSConnection("127.0.0.1", mobile, timeout=4,
                                                       context=ssl._create_unverified_context())
            try:
                compressed.connect()
                assert hashlib.sha256(compressed.sock.getpeercert(binary_form=True)).hexdigest() == pin
                compressed.request("GET", "/api/push", headers={
                    "Authorization": "Bearer " + token, "Accept-Encoding": "gzip"})
                response = compressed.getresponse()
                assert response.status == 200 and response.getheader("Content-Encoding") == "gzip"
                assert json.loads(gzip.decompress(response.read())) == first_push
            finally:
                compressed.close()
            assert get("/api/state")["pushVersion"] == first_push["version"]
            updated = view.with_suffix(".new")
            updated.write_text(json.dumps([{"id": "second-node", "name": "Second node",
                                            "rows": [{"label": "CPU", "value": "3.33 %", "level": ""}]}]))
            updated.replace(view)
            for _ in range(20):
                second = get("/api/config")
                if second["version"] != first["version"]:
                    break
                time.sleep(.2)
            assert [p["id"] for p in second["config"]["pages"]] == ["second-node"]
            assert get("/api/state")["cfgVersion"] == second["version"]
            assert set(get("/api/push")["items"]) == {"icc-second-node-0"}
            assert request(mobile, "GET", "/api/stream", pin=pin, token=token, stream=True) == (200, b"event: state\n")
            def open_stream():
                conn = http.client.HTTPSConnection("127.0.0.1", mobile, timeout=3,
                                                    context=ssl._create_unverified_context())
                conn.connect()
                assert hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() == pin
                conn.request("GET", "/api/stream", headers={"Authorization": "Bearer " + token})
                response = conn.getresponse()
                assert response.status == 200 and response.readline() == b"event: state\n"
                assert response.readline().startswith(b"data:")
                assert response.readline() == b"\n"
                return conn, response

            old, old_stream = open_stream()
            try:
                new, new_stream = open_stream()
                try:
                    try:
                        old_line = old_stream.readline()
                    except (http.client.HTTPException, ConnectionError):
                        old_line = b""
                    assert old_line == b"", "a replaced stream kept its old connection"
                    assert new_stream.readline() == b"event: state\n"
                finally:
                    new.close()
            finally:
                old.close()
            for method, path in (("GET", "/api/settings"), ("POST", "/remote-pair"),
                                 ("PUT", "/api/push/test"), ("POST", "/api/push"),
                                 ("POST", "/api/run/test"), ("POST", "/api/codex/hook")):
                assert request(mobile, method, path, pin=pin, token=token)[0] == 403
            replies = [request(mobile, "POST", "/api/pair/claim", {"code": "invalid"}, pin)[0] for _ in range(6)]
            assert 429 in replies
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(10)
    print("Remote TLS, pairing, replay, rate limiting, metrics stream and access boundaries passed")


if __name__ == "__main__":
    main(sys.argv[1])
