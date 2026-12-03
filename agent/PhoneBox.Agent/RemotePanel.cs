using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading.RateLimiting;
using Microsoft.AspNetCore.ResponseCompression;

namespace PhoneBox.Agent;

/// <summary>Read-only internet-facing PhoneBox mode with its own listeners and state.</summary>
internal sealed class RemotePanel(string host, int publicPort, int editorPort, string pin, RemotePhoneKeys keys, IccOperator? iccOperator)
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private readonly PairingCodes _codes = new();
    private readonly FixedWindowRateLimiter _claims = new(Window(32));
    private readonly PartitionedRateLimiter<IPAddress> _sources = PartitionedRateLimiter.Create<IPAddress, IPAddress>(
        address => RateLimitPartition.GetFixedWindowLimiter(address, _ => Window(5)));
    private const int MaxStreamingDevices = 8;
    private readonly Lock _streamLock = new();
    private readonly Dictionary<string, HttpContext> _streams = [];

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
            or ("GET", "/api/config") or ("GET", "/api/state") or ("GET", "/api/stream") or ("GET", "/api/push");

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
        var operatorKeys = Arg("--icc-operator-keys") ?? "/etc/icc-control/operators";
        var operatorSocket = Arg("--icc-operator-socket") ?? "/run/icc-control.sock";
        var iccOperator = OperatingSystem.IsLinux() && Directory.Exists(operatorKeys)
            ? new IccOperator(operatorKeys, operatorSocket, Arg("--icc-codex-socket"), args.Contains("--icc-codex-notifications")) : null;
        var panel = new RemotePanel(host.ToLowerInvariant(), remotePort, editorPort, Lan.Fingerprint(cert),
            new RemotePhoneKeys(Path.Combine(folder, "remote-keys.json")), iccOperator);

        var builder = WebApplication.CreateSlimBuilder();
        builder.Logging.AddFilter("Microsoft.AspNetCore", LogLevel.Warning);
        builder.Services.AddResponseCompression(options =>
        {
            options.EnableForHttps = true;
            options.MimeTypes = ["application/json"];
            options.Providers.Add<GzipCompressionProvider>();
        });
        builder.Services.AddSingleton(new ConfigStore(config));
        var view = Arg("--monitoring-view") ?? "/run/icc-view/panel.json";
        builder.Services.AddSingleton(services => new RemoteMonitoringView(view, services.GetRequiredService<ConfigStore>()));
        builder.Services.AddHostedService<RemoteMonitoringView>(services => services.GetRequiredService<RemoteMonitoringView>());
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
        // These fixed read-only projections contain no credentials, reflected inputs or pairing material.
        app.UseWhen(ctx => ctx.Request.Method == "GET" && ctx.Request.Path.Value is "/api/config" or "/api/push",
            appBranch => appBranch.UseResponseCompression());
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
        var operatorRoute = iccOperator is not null && (IccOperator.Allows(method, path) || iccOperator.AllowsCodex(method, path) || iccOperator.AllowsNotification(method,path));
        if (ctx.Connection.LocalPort != publicPort || !ctx.Request.IsHttps
            || ctx.Request.Headers.ContainsKey("Origin") || (!Allowed(method, path) && !operatorRoute))
        {
            ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
            return;
        }
        if (method == "POST" && path == "/api/pair/claim")
        {
            await ClaimAsync(ctx);
            return;
        }
        if (!keys.Authorize(ctx.Request.Headers.Authorization))
        {
            ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
            return;
        }
        if (operatorRoute)
        {
            await iccOperator!.HandleAsync(ctx, method, path);
            return;
        }
        var view = ctx.RequestServices.GetRequiredService<RemoteMonitoringView>();
        switch (path)
        {
            case "/api/config":
                var panels = view.Get();
                await ctx.Response.WriteAsJsonAsync(new
                {
                    version = panels.ConfigVersion,
                    config = new { pages = panels.Pages, rules = Array.Empty<object>(),
                        shortcuts = Array.Empty<object>(), appearance = new { } },
                }, Json, ctx.RequestAborted);
                break;
            case "/api/push":
                var pushed = view.Get();
                if (ctx.Request.Query.ContainsKey("metric") || ctx.Request.Query.ContainsKey("node") || ctx.Request.Query.ContainsKey("period"))
                {
                    await IccHistory.WriteAsync(ctx, pushed.Dashboard);
                    break;
                }
                if (ctx.Request.Query["view"] == "icc" && pushed.Dashboard is { } dashboard)
                    await ctx.Response.WriteAsJsonAsync(new { version = pushed.PushVersion, dashboard }, Json, ctx.RequestAborted);
                else
                    await ctx.Response.WriteAsJsonAsync(new { version = pushed.PushVersion, items = pushed.Items }, Json, ctx.RequestAborted);
                break;
            case "/api/state":
                await ctx.Response.WriteAsJsonAsync(State(ctx, view.Get()), Json, ctx.RequestAborted);
                break;
            case "/api/stream":
                await StreamAsync(ctx, view);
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

    private static object State(HttpContext ctx, RemoteMonitoringView.Frame frame) => new
    {
        ts = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), host = "New Oracle", os = AppPaths.Os,
        cfgVersion = frame.ConfigVersion, pushVersion = frame.PushVersion,
        monitoringReady = frame.Items.Count != 0, events = Array.Empty<object>(),
        rules = Array.Empty<object>(), pc = ctx.RequestServices.GetRequiredService<SystemMonitor>().Snapshot(),
    };

    private async Task StreamAsync(HttpContext ctx, RemoteMonitoringView view)
    {
        var device = Convert.ToHexString(SHA256.HashData(Encoding.ASCII.GetBytes(ctx.Request.Headers.Authorization.ToString())));
        HttpContext? previous;
        lock (_streamLock)
        {
            if (!_streams.TryGetValue(device, out previous) && _streams.Count >= MaxStreamingDevices)
            {
                ctx.Response.StatusCode = StatusCodes.Status429TooManyRequests;
                return;
            }
            _streams[device] = ctx;
            // A reconnect supersedes its undeliverable old TCP connection immediately. Distinct paired devices
            // still have independent slots; slow clients cannot occupy multiple slots with the same credential.
            previous?.Abort();
        }
        using var stopping = ctx.RequestServices.GetRequiredService<IHostApplicationLifetime>().ApplicationStopping.Register(ctx.Abort);
        var ct = ctx.RequestAborted;
        ctx.Response.ContentType = "text/event-stream";
        using var signal = new SemaphoreSlim(0, 1);
        void Poke()
        {
            if (signal.CurrentCount == 0) signal.Release();
        }
        StateSignal.Changed += Poke;
        try
        {
            while (keys.Authorize(ctx.Request.Headers.Authorization))
            {
                await ctx.Response.WriteAsync($"event: state\ndata: {JsonSerializer.Serialize(State(ctx, view.Get()), Json)}\n\n", ct);
                await ctx.Response.Body.FlushAsync(ct);
                await signal.WaitAsync(TimeSpan.FromSeconds(1), ct);
            }
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { }
        finally
        {
            StateSignal.Changed -= Poke;
            lock (_streamLock)
                if (_streams.TryGetValue(device, out var active) && ReferenceEquals(active, ctx))
                    _streams.Remove(device);
        }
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
