using System.Net.Sockets;
using Microsoft.AspNetCore.Http.Features;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace PhoneBox.Agent;

internal sealed class IccOperator(string keysDirectory, string socketPath, string? codexSocket = null, bool notifications = false)
{
    internal const string ChallengePath = "/api/icc-control/challenge";
    internal const string OperationsPath = "/api/icc-control/operations";
    internal const string CodexPath = "/api/icc-codex/request";
    internal const int CodexBodyLimit = 182_000;
    private readonly object _lock = new();
    private readonly Dictionary<string, Challenge> _challenges = [];
    private readonly SemaphoreSlim _workers = new(4);

    private sealed record Challenge(string Nonce, long Expires);

    internal static bool Allows(string method, string path) =>
        (method, path) is ("GET", ChallengePath) or ("GET" or "POST", OperationsPath);
    internal bool AllowsCodex(string method, string path) => codexSocket is not null && method == "POST" && path == CodexPath;

    internal bool AllowsNotification(string method, string path) =>
        notifications && codexSocket is not null && method == "POST" && path == IccNotificationGateway.Path;

    internal async Task HandleAsync(HttpContext ctx, string method, string path)
    {
        if (AllowsNotification(method,path))
        {
            if (!await _workers.WaitAsync(0,ctx.RequestAborted)) { ctx.Response.StatusCode = 429; return; }
            try
            {
                using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ctx.RequestAborted);
                timeout.CancelAfter(TimeSpan.FromSeconds(4));
                await IccNotificationGateway.ForwardAsync(ctx,codexSocket!,timeout.Token);
            }
            catch (Exception e) when (!ctx.Response.HasStarted && e is IOException or SocketException or OperationCanceledException)
            { ctx.Response.StatusCode = 503; }
            finally { _workers.Release(); }
            return;
        }
        var device = ctx.Request.Headers["X-ICC-Device"].ToString();
        if (!IsHex(device, 64) || ctx.Request.QueryString.HasValue)
        {
            ctx.Response.StatusCode = 403;
            return;
        }
        var key = ReadPublicKey(device);
        if (key is null)
        {
            ctx.Response.StatusCode = 403;
            return;
        }
        var pairing = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(ctx.Request.Headers.Authorization.ToString())));
        var challengeKey = device + pairing;
        if (path == ChallengePath)
        {
            string? nonce;
            lock (_lock)
            {
                var now = Environment.TickCount64;
                foreach (var id in _challenges.Where(x => x.Value.Expires <= now).Select(x => x.Key).ToArray())
                    _challenges.Remove(id);
                if (_challenges.TryGetValue(challengeKey, out var outstanding)) nonce = outstanding.Nonce;
                else if (_challenges.Count >= 32) nonce = null;
                else
                {
                    nonce = Convert.ToHexStringLower(RandomNumberGenerator.GetBytes(24));
                    _challenges.Add(challengeKey, new(nonce, now + 30_000));
                }
            }
            if (nonce is null) ctx.Response.StatusCode = 429;
            else await ctx.Response.WriteAsJsonAsync(new { nonce }, ctx.RequestAborted);
            return;
        }
        if (!await _workers.WaitAsync(0, ctx.RequestAborted))
        {
            ctx.Response.StatusCode = 429;
            return;
        }
        try
        {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ctx.RequestAborted);
            timeout.CancelAfter(TimeSpan.FromSeconds(4));
            var ct = timeout.Token;
            byte[] body = [];
            if (method == "POST")
            {
                if (ctx.Request.ContentLength is not >= 1 || ctx.Request.ContentLength > (path == CodexPath ? CodexBodyLimit : 256) || !ctx.Request.HasJsonContentType())
                {
                    ctx.Response.StatusCode = 400;
                    return;
                }
                // The global 1 KiB Kestrel bound remains unchanged. Only the
                // opted-in paired Codex route with a known operator key and
                // validated Content-Length may request the larger bound.
                if (path == CodexPath && !TryConfigureCodexBodyLimit(ctx))
                {
                    ctx.Response.StatusCode = 503;
                    return;
                }
                body = new byte[checked((int)ctx.Request.ContentLength.Value)];
                await ctx.Request.Body.ReadExactlyAsync(body, ct);
            }
            else if (ctx.Request.ContentLength is > 0 || ctx.Request.Headers.ContainsKey("Transfer-Encoding"))
            {
                ctx.Response.StatusCode = 400;
                return;
            }
            if (!Verify(ctx, key, challengeKey, method, path, body) || ReadPublicKey(device) is null)
            {
                ctx.Response.StatusCode = 403;
                return;
            }
            if (path == CodexPath)
            {
                if (codexSocket is null) { ctx.Response.StatusCode = 403; return; }
                await IccCodexGateway.ForwardAsync(ctx, codexSocket, device, key, body, ct);
                return;
            }
            using var payload = method == "POST" ? JsonDocument.Parse(body) : null;
            using var socket = new Socket(AddressFamily.Unix, SocketType.Stream, ProtocolType.Unspecified);
            await socket.ConnectAsync(new UnixDomainSocketEndPoint(socketPath), ct);
            await using var stream = new NetworkStream(socket);
            var confirmation = ctx.Request.Headers["X-ICC-Features"].ToString() == "confirm-v1";
            var request = JsonSerializer.SerializeToUtf8Bytes(new { device, method, request = payload?.RootElement, confirmation });
            await stream.WriteAsync(request, ct);
            socket.Shutdown(SocketShutdown.Send);
            using var reply = new MemoryStream();
            var buffer = new byte[8192];
            while (true)
            {
                var count = await stream.ReadAsync(buffer, ct);
                if (count == 0) break;
                if (reply.Length + count > 512 * 1024) throw new IOException("Operation reply too long.");
                reply.Write(buffer, 0, count);
            }
            using var frame = JsonDocument.Parse(reply.GetBuffer().AsMemory(0, checked((int)reply.Length)));
            var status = frame.RootElement.GetProperty("status").GetInt32();
            ctx.Response.StatusCode = status is 200 or 403 or 409 or 422 or 503 ? status : 503;
            await ctx.Response.WriteAsJsonAsync(frame.RootElement.GetProperty("body"), ct);
        }
        catch (JsonException) when (!ctx.Response.HasStarted) { ctx.Response.StatusCode = 422; }
        catch (Exception error) when (!ctx.Response.HasStarted && error is IOException or SocketException or OperationCanceledException)
        { ctx.Response.StatusCode = 503; }
        finally { _workers.Release(); }
    }

    internal static bool TryConfigureCodexBodyLimit(HttpContext ctx)
    {
        var limit = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
        if (limit is null || limit.IsReadOnly) return false;
        limit.MaxRequestBodySize = CodexBodyLimit;
        return true;
    }

    private byte[]? ReadPublicKey(string device)
    {
        try
        {
            var file = new FileInfo(Path.Combine(keysDirectory, device + ".pub"));
            if (!file.Exists || file.Length is < 64 or > 256) return null;
            var bytes = Convert.FromBase64String(File.ReadAllText(file.FullName).Trim());
            return Convert.ToHexStringLower(SHA256.HashData(bytes)) == device ? bytes : null;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or FormatException) { return null; }
    }

    private bool Verify(HttpContext ctx, byte[] key, string challengeKey, string method, string path, byte[] body)
    {
        var nonce = ctx.Request.Headers["X-ICC-Nonce"].ToString();
        var sig = ctx.Request.Headers["X-ICC-Signature"].ToString();
        if (!IsHex(nonce, 48) || sig.Length is < 80 or > 110) return false;
        lock (_lock)
        {
            if (!_challenges.TryGetValue(challengeKey, out var challenge) || challenge.Expires <= Environment.TickCount64
                || challenge.Nonce != nonce) return false;
            try
            {
                using var ecdsa = ECDsa.Create();
                ecdsa.ImportSubjectPublicKeyInfo(key, out var length);
                var value = "icc-operator-v1\n" + nonce + "\n" + method + "\n" + path + "\n" + Convert.ToHexStringLower(SHA256.HashData(body));
                if (length != key.Length || ecdsa.KeySize != 256 || !ecdsa.VerifyData(Encoding.UTF8.GetBytes(value),
                    Convert.FromBase64String(sig), HashAlgorithmName.SHA256, DSASignatureFormat.Rfc3279DerSequence)) return false;
            }
            catch (Exception error) when (error is CryptographicException or FormatException) { return false; }
            _challenges.Remove(challengeKey);
            return true;
        }
    }

    private static bool IsHex(string value, int size) => value.Length == size && value.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f');
}
