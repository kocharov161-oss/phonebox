using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace PhoneBox.Agent;

// Opt-in endpoint. IccOperator checks pairing, revocation and a single-use HTTP nonce first.
// The dispatcher and worker independently verify the original end-to-end proof.
internal static class IccCodexGateway
{
    private const int Limit = 262144;
    private static readonly HashSet<string> Methods = new(StringComparer.Ordinal)
        { "connection", "projects", "account", "limits", "models", "sessions", "new", "send", "steer", "interrupt", "events", "decision", "result", "activity" };

    internal static bool Exact(JsonElement obj, params string[] names)
    {
        if (obj.ValueKind != JsonValueKind.Object) return false;
        var remaining = new HashSet<string>(names, StringComparer.Ordinal);
        return obj.EnumerateObject().All(p => remaining.Remove(p.Name)) && remaining.Count == 0;
    }

    internal static bool TryFrame(byte[] body, string device, byte[] key, out byte[] frame)
    {
        frame = [];
        try
        {
            using var envelope = JsonDocument.Parse(body);
            var proof = envelope.RootElement;
            if (!Exact(proof, "body", "signature")) return false;
            var raw64 = proof.GetProperty("body").GetString();
            var sig64 = proof.GetProperty("signature").GetString();
            if (raw64 is null || raw64.Length > 180000 || sig64 is null || sig64.Length > 128) return false;
            var raw = Convert.FromBase64String(raw64);
            if (raw.Length is < 1 or > 130000) return false;
            using var parsed = JsonDocument.Parse(raw);
            var q = parsed.RootElement;
            if (!Exact(q, "v", "id", "device", "node", "epoch", "method", "params", "issued", "expires")) return false;
            if (q.GetProperty("device").GetString() != device || q.GetProperty("v").GetInt32() != 1) return false;
            var method = q.GetProperty("method").GetString();
            if (method is null || !Methods.Contains(method)) return false;
            // The archive query is a dispatcher-local read. Do not admit an
            // epoch or arbitrary parameters; the dispatcher still verifies the
            // complete signed proof, registered node and current operator.
            if (method == "activity")
            {
                if (q.GetProperty("epoch").ValueKind != JsonValueKind.Null) return false;
                var args = q.GetProperty("params");
                if (!Exact(args))
                {
                    if (!Exact(args, "before")) return false;
                    var before = args.GetProperty("before");
                    if (before.ValueKind != JsonValueKind.Number || !before.TryGetInt64(out var seq)
                        || seq < 1 || seq > 9007199254740991L) return false;
                }
            }
            var issued = q.GetProperty("issued").GetInt64();
            var expires = q.GetProperty("expires").GetInt64();
            var now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
            if (issued < now - 90 || issued > now + 5 || expires <= now || expires > issued + 90 || expires <= issued) return false;
            using var ecdsa = ECDsa.Create();
            ecdsa.ImportSubjectPublicKeyInfo(key, out var used);
            if (used != key.Length || ecdsa.ExportParameters(false).Curve.Oid.Value != "1.2.840.10045.3.1.7") return false;
            var prefix = Encoding.UTF8.GetBytes("icc-codex-v1\n");
            if (!ecdsa.VerifyData(prefix.Concat(raw).ToArray(), Convert.FromBase64String(sig64),
                HashAlgorithmName.SHA256, DSASignatureFormat.Rfc3279DerSequence)) return false;
            frame = method == "result"
                ? JsonSerializer.SerializeToUtf8Bytes(new { op = "result", proof })
                : JsonSerializer.SerializeToUtf8Bytes(new { op = "submit", job = proof });
            return frame.Length < Limit;
        }
        catch (Exception e) when (e is JsonException or FormatException or InvalidOperationException or CryptographicException or OverflowException)
        { return false; }
    }

    internal static async Task ForwardAsync(HttpContext ctx, string socketPath, string device, byte[] key, byte[] body, CancellationToken ct)
    {
        if (!TryFrame(body, device, key, out var frame))
        {
            ctx.Response.StatusCode = 403;
            return;
        }
        using var socket = new Socket(AddressFamily.Unix, SocketType.Stream, ProtocolType.Unspecified);
        await socket.ConnectAsync(new UnixDomainSocketEndPoint(socketPath), ct);
        await using var stream = new NetworkStream(socket);
        await stream.WriteAsync(frame, ct);
        await stream.WriteAsync(new byte[] { 10 }, ct);
        socket.Shutdown(SocketShutdown.Send);
        using var reply = new MemoryStream();
        var buffer = new byte[8192];
        while (true)
        {
            var count = await stream.ReadAsync(buffer, ct);
            if (count == 0) break;
            if (reply.Length + count > Limit) throw new IOException("Codex response too large.");
            reply.Write(buffer, 0, count);
        }
        var bytes = reply.ToArray();
        if (bytes.Length == 0 || bytes[^1] != 10) throw new IOException("Incomplete Codex response.");
        using var json = JsonDocument.Parse(bytes);
        if (json.RootElement.ValueKind != JsonValueKind.Object || !json.RootElement.TryGetProperty("ok", out var ok)
            || ok.ValueKind is not (JsonValueKind.True or JsonValueKind.False)) throw new IOException("Invalid Codex response.");
        await ctx.Response.WriteAsJsonAsync(json.RootElement, ct);
    }
}
