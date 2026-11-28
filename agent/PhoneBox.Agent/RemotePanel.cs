using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading.RateLimiting;

namespace PhoneBox.Agent;

/// <summary>Read-only internet-facing PhoneBox mode with its own listeners and state.</summary>
internal sealed class RemotePanel(string host, int publicPort, int editorPort, string pin, RemotePhoneKeys keys)
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private static readonly JsonElement Panel = JsonSerializer.Deserialize<JsonElement>("""
        {
          "version": "remote-v2",
          "config": {
            "pages": [{
              "id": "new-oracle", "title": "New Oracle", "enabled": true,
              "widgets": [
                {"id":"cpu","type":"stat","x":0,"y":0,"w":6,"h":2,"options":{"metric":"cpu"}},
                {"id":"ram","type":"stat","x":6,"y":0,"w":6,"h":2,"options":{"metric":"ram"}},
                {"id":"disks","type":"meters","x":0,"y":2,"w":6,"h":3,"options":{}},
                {"id":"net","type":"chart","x":6,"y":2,"w":6,"h":3,"options":{"metrics":["down","up"]}}
              ]
            }],
            "rules": [], "shortcuts": [], "appearance": {}
          }
        }
        """);

    private readonly PairingCodes _codes = new();
    private readonly FixedWindowRateLimiter _claims = new(Window(32));
    private readonly PartitionedRateLimiter<IPAddress> _sources = PartitionedRateLimiter.Create<IPAddress, IPAddress>(
        address => RateLimitPartition.GetFixedWindowLimiter(address, _ => Window(5)));
    private readonly ConcurrencyLimiter _streams = new(new ConcurrencyLimiterOptions
    {
        PermitLimit = 8, QueueLimit = 0,
    });

    private static FixedWindowRateLimiterOptions Window(int limit) => new()
    {
        PermitLimit = limit, Window = TimeSpan.FromMinutes(1), QueueLimit = 0, AutoReplenishment = true,
    };

    internal static bool ValidHost(string value)
    {
        if (value.Length is < 1 or > 253 || value != value.Trim() || value.EndsWith('.')) return false;
        if (IPAddress.TryParse(value, out var ip))
            return ip.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork && ip.ToString() == value;
        var labels = value.Split('.');
        return labels.Length >= 2 && labels[^1].Any(char.IsAsciiLetter)
            && labels.All(label => label.Length is >= 1 and <= 63
                && char.IsAsciiLetterOrDigit(label[0]) && char.IsAsciiLetterOrDigit(label[^1])
                && label.All(ch => char.IsAsciiLetterOrDigit(ch) || ch == '-'));
    }

    internal static bool Allowed(string method, string path) =>
        (method, path) is ("POST", "/api/pair/claim")
            or ("GET", "/api/config") or ("GET", "/api/state") or ("GET", "/api/stream");

    internal static async Task RunAsync(string[] args, int editorPort)
    {
        string? Arg(string name) => args.SkipWhile(a => a != name).Skip(1).FirstOrDefault();
        var host = Arg("--remote-host") ?? "";
        if (!ValidHost(host) || !int.TryParse(Arg("--remote-port"), out var remotePort)
            || remotePort is < 1024 or > 65535 || remotePort == editorPort
            || !IPAddress.TryParse(Arg("--remote-bind"), out var bind)
            || bind.AddressFamily != System.Net.Sockets.AddressFamily.InterNetwork || bind.Equals(IPAddress.Any))
            throw new ArgumentException("Remote mode requires a host, an explicit IPv4 bind address and a distinct port.");

        var config = Path.GetFullPath(Arg("--config") ?? AppPaths.ConfigPath);
        var folder = Path.GetDirectoryName(config)!;
        Directory.CreateDirectory(folder);
        var cert = Lan.Certificate(folder);
        var panel = new RemotePanel(host.ToLowerInvariant(), remotePort, editorPort, Lan.Fingerprint(cert),
            new RemotePhoneKeys(Path.Combine(folder, "remote-keys.json")));

        var builder = WebApplication.CreateSlimBuilder();
        builder.Logging.AddFilter("Microsoft.AspNetCore", LogLevel.Warning);
        builder.Services.AddSingleton(new ConfigStore(config));
        builder.Services.AddSingleton<SystemMonitor>();
        builder.Services.AddHostedService<SystemMonitor>(services => services.GetRequiredService<SystemMonitor>());
        builder.WebHost.ConfigureKestrel(k =>
        {
            k.AddServerHeader = false;
            k.Limits.MaxConcurrentConnections = 32;
            k.Limits.MaxRequestBodySize = 1024;
            k.Limits.MaxRequestHeadersTotalSize = 8192;
            k.Limits.MaxRequestLineSize = 2048;
            k.Limits.RequestHeadersTimeout = TimeSpan.FromSeconds(5);
            k.Limits.KeepAliveTimeout = TimeSpan.FromSeconds(20);
            k.Listen(IPAddress.Loopback, editorPort);
            k.Listen(bind, remotePort, listen => listen.UseHttps(cert));
        });
        var app = builder.Build();
        app.Run(panel.HandleAsync);
        await app.RunAsync();
    }

    private async Task HandleAsync(HttpContext ctx)
    {
        ctx.Response.Headers.CacheControl = "no-store";
        ctx.Response.Headers["X-Content-Type-Options"] = "nosniff";
        var method = ctx.Request.Method;
        var path = ctx.Request.Path.Value ?? "";
        if (ctx.Connection.LocalPort == editorPort)
        {
            await EditorAsync(ctx, method, path);
            return;
        }
        if (ctx.Connection.LocalPort != publicPort || !ctx.Request.IsHttps
            || ctx.Request.Headers.ContainsKey("Origin") || !Allowed(method, path))
        {
            ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
            return;
        }
        if (method == "POST")
        {
            await ClaimAsync(ctx);
            return;
        }
        if (!keys.Authorize(ctx.Request.Headers.Authorization))
        {
            ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
            return;
        }
        switch (path)
        {
            case "/api/config":
                await ctx.Response.WriteAsJsonAsync(Panel, Json, ctx.RequestAborted);
                break;
            case "/api/state":
                await ctx.Response.WriteAsJsonAsync(State(ctx), Json, ctx.RequestAborted);
                break;
            case "/api/stream":
                await StreamAsync(ctx);
                break;
        }
    }

    private async Task ClaimAsync(HttpContext ctx)
    {
        using var source = _sources.AttemptAcquire(ctx.Connection.RemoteIpAddress ?? IPAddress.None);
        using var total = source.IsAcquired ? _claims.AttemptAcquire() : null;
        if (total?.IsAcquired != true)
        {
            ctx.Response.StatusCode = StatusCodes.Status429TooManyRequests;
            ctx.Response.Headers.RetryAfter = "60";
            return;
        }
        var code = await PairingCodes.ReadClaimCodeAsync(ctx.Request);
        if (!_codes.Claim(code, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), invalidateOnFailure: false))
        {
            ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
            return;
        }
        var token = keys.Issue();
        await ctx.Response.WriteAsJsonAsync(new
        {
            enabled = true, pc = "New Oracle", port = publicPort, token, fingerprint = pin, hosts = new[] { host },
        }, Json, ctx.RequestAborted);
    }

    private async Task EditorAsync(HttpContext ctx, string method, string path)
    {
        var origin = ctx.Request.Headers.Origin.ToString();
        var requestedHost = ctx.Request.Host.Host;
        if (requestedHost is not ("127.0.0.1" or "localhost")
            || (origin != "" && origin != $"http://{requestedHost}:{editorPort}")
            || (method == "POST" && ctx.Request.Headers["Sec-Fetch-Site"] == "cross-site"))
        {
            ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
            return;
        }
        string content = "";
        if (method == "POST" && path == "/remote-pair")
        {
            var (code, _, _) = _codes.Start(DateTimeOffset.UtcNow.ToUnixTimeMilliseconds());
            var url = $"phonebox-remote://pair?v=2&pc=New%20Oracle&fp={pin}&port={publicPort}&h={Uri.EscapeDataString(host)}&c={code}";
            content = $"<p>Сканируйте QR в PhoneBox Remote. Контрольный код {PairingCodes.Check(pin)}. Срок действия 5 минут.</p>"
                + $"<div style='width: min(24rem, 100%)'>{PairingCodes.Svg(url)}</div>"
                + $"<p><a href=\"{WebUtility.HtmlEncode(url)}\">Открыть ссылку в PhoneBox Remote</a></p>";
        }
        else if (method == "POST" && path == "/remote-pair/revoke")
        {
            keys.RevokeAll();
            content = "<p>Ключи удалённого доступа отозваны.</p>";
        }
        else if (method != "GET" || (path != "/" && path != "/remote-pair"))
        {
            ctx.Response.StatusCode = StatusCodes.Status404NotFound;
            return;
        }
        ctx.Response.Headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'";
        ctx.Response.ContentType = "text/html; charset=utf-8";
        await ctx.Response.WriteAsync($"""
            <!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
            <title>PhoneBox Remote · New Oracle</title>
            <h1>PhoneBox Remote · New Oracle</h1>
            <p>Адрес HTTPS {WebUtility.HtmlEncode(host)}:{publicPort}</p>
            <form method="post" action="/remote-pair"><button>Создать QR для сопряжения</button></form>
            {content}
            <form method="post" action="/remote-pair/revoke"><button>Отозвать все удалённые подключения</button></form>
            </html>
            """, ctx.RequestAborted);
    }

    private static object State(HttpContext ctx) => new
    {
        ts = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), host = "New Oracle", os = AppPaths.Os,
        cfgVersion = "remote-v2", pushVersion = 0, evSeq = 0, events = Array.Empty<object>(),
        rules = Array.Empty<object>(), pc = ctx.RequestServices.GetRequiredService<SystemMonitor>().Snapshot(),
    };

    private async Task StreamAsync(HttpContext ctx)
    {
        using var slot = _streams.AttemptAcquire();
        if (!slot.IsAcquired)
        {
            ctx.Response.StatusCode = StatusCodes.Status429TooManyRequests;
            return;
        }
        using var lifetime = CancellationTokenSource.CreateLinkedTokenSource(ctx.RequestAborted,
            ctx.RequestServices.GetRequiredService<IHostApplicationLifetime>().ApplicationStopping);
        var ct = lifetime.Token;
        ctx.Response.ContentType = "text/event-stream";
        try
        {
            while (keys.Authorize(ctx.Request.Headers.Authorization))
            {
                await ctx.Response.WriteAsync($"event: state\ndata: {JsonSerializer.Serialize(State(ctx), Json)}\n\n", ct);
                await ctx.Response.Body.FlushAsync(ct);
                await Task.Delay(1000, ct);
            }
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { }
    }
}

internal sealed class RemotePhoneKeys
{
    private readonly string _path;
    private readonly Lock _lock = new();
    private List<string> _keys;

    internal RemotePhoneKeys(string path)
    {
        _path = path;
        _keys = File.Exists(path) ? JsonSerializer.Deserialize<List<string>>(File.ReadAllText(path)) ?? [] : [];
        if (_keys.Count > 32 || _keys.Any(key => key.Length != 64 || !key.All(Uri.IsHexDigit)))
            throw new InvalidDataException("Invalid remote key store.");
    }

    internal string Issue()
    {
        var value = Convert.ToHexStringLower(RandomNumberGenerator.GetBytes(32));
        lock (_lock)
        {
            var active = _keys.TakeLast(31).Append(Convert.ToHexString(Digest(value))).ToList();
            Save(active);
        }
        return value;
    }

    internal bool Authorize(string? header)
    {
        if (header is not { Length: 71 } || !header.StartsWith("Bearer ", StringComparison.Ordinal)) return false;
        var digest = Digest(header[7..]);
        lock (_lock)
        {
            var found = false;
            foreach (var key in _keys)
                found |= CryptographicOperations.FixedTimeEquals(digest, Convert.FromHexString(key));
            return found;
        }
    }

    internal void RevokeAll()
    {
        lock (_lock) Save([]);
    }

    private void Save(List<string> active)
    {
        var temp = _path + ".new";
        using (var file = AppPaths.CreatePrivate(temp))
        {
            JsonSerializer.Serialize(file, active);
            file.Flush(flushToDisk: true);
        }
        File.Move(temp, _path, overwrite: true);
        _keys = active;
    }

    private static byte[] Digest(string key) => SHA256.HashData(Encoding.ASCII.GetBytes(key));
}
