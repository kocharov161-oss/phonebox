using System.Net.Sockets;
using System.Text.Json;

namespace PhoneBox.Agent;

// Separate capability route: only an aggregate read, never a signed job.
internal static class IccNotificationGateway
{
    internal const string Path = "/api/icc-codex/notifications";
    internal static bool TryFrame(byte[] body, out byte[] frame)
    {
        frame = [];
        try
        {
            using var doc = JsonDocument.Parse(body);
            var q = doc.RootElement;
            if (!IccCodexGateway.Exact(q, "token", "after")) return false;
            var token = q.GetProperty("token").GetString();
            if (token is null || token.Length != 64 || !token.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f')) return false;
            var after = q.GetProperty("after");
            if (after.ValueKind != JsonValueKind.Null &&
                (after.ValueKind != JsonValueKind.Number || !after.TryGetInt64(out var n) || n < 0 || n > 9007199254740991L)) return false;
            frame = JsonSerializer.SerializeToUtf8Bytes(new { op = "notification_poll", token, after });
            return true;
        }
        catch (Exception e) when (e is JsonException or InvalidOperationException) { return false; }
    }

    internal static bool TryResult(byte[] body, out JsonElement result)
    {
        result = default;
        try
        {
            using var doc = JsonDocument.Parse(body);
            var q = doc.RootElement;
            if (!IccCodexGateway.Exact(q, "ok", "data") || q.GetProperty("ok").ValueKind != JsonValueKind.True) return false;
            var data = q.GetProperty("data");
            if (!IccCodexGateway.Exact(data, "schema", "cursor", "count", "complete")) return false;
            if (!data.GetProperty("schema").TryGetInt32(out var schema) || schema != 1 ||
                !data.GetProperty("cursor").TryGetInt64(out var cursor) || cursor < 0 || cursor > 9007199254740991L ||
                !data.GetProperty("count").TryGetInt32(out var count) || count < 0 || count > 20000 ||
                data.GetProperty("complete").ValueKind != JsonValueKind.False) return false;
            result = data.Clone();
            return true;
        }
        catch (Exception e) when (e is JsonException or InvalidOperationException) { return false; }
    }

    internal static async Task ForwardAsync(HttpContext ctx, string socketPath, CancellationToken ct)
    {
        if (ctx.Request.QueryString.HasValue || ctx.Request.ContentLength is not (>= 1 and <= 256) ||
            !ctx.Request.HasJsonContentType() || ctx.Request.Headers.ContainsKey("Transfer-Encoding"))
        { ctx.Response.StatusCode = 400; return; }
        var body = new byte[checked((int)ctx.Request.ContentLength.Value)];
        await ctx.Request.Body.ReadExactlyAsync(body, ct);
        if (!TryFrame(body,out var frame)) { ctx.Response.StatusCode = 403; return; }
        using var socket = new Socket(AddressFamily.Unix, SocketType.Stream, ProtocolType.Unspecified);
        await socket.ConnectAsync(new UnixDomainSocketEndPoint(socketPath),ct);
        await using var stream = new NetworkStream(socket);
        await stream.WriteAsync(frame,ct);
        await stream.WriteAsync(new byte[] { 10 },ct);
        socket.Shutdown(SocketShutdown.Send);
        using var reply = new MemoryStream();
        var buffer = new byte[1024];
        while (true)
        {
            var n = await stream.ReadAsync(buffer,ct);
            if (n == 0) break;
            if (reply.Length + n > 1024) throw new IOException("Notification reply too large.");
            reply.Write(buffer,0,n);
        }
        var bytes = reply.ToArray();
        if (bytes.Length == 0 || bytes[^1] != 10) throw new IOException("Incomplete notification reply.");
        if (!TryResult(bytes,out var result)) { ctx.Response.StatusCode = 403; return; }
        await ctx.Response.WriteAsJsonAsync(result,ct);
    }
}
