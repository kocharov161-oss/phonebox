using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace PhoneBox.Agent;

/// <summary>Adapts the local dashboard projection to PhoneBox pages and read-only pushed values.</summary>
internal sealed class RemoteMonitoringView(string path, ConfigStore config) : BackgroundService
{
    private const int MaxViewBytes = 512 * 1024;
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private static readonly Regex Key = new("^[a-z0-9][a-z0-9-]{0,38}$", RegexOptions.CultureInvariant);
    private static readonly IReadOnlyDictionary<string, PushItem> NoItems = new Dictionary<string, PushItem>();
    private Frame? _current;

    internal sealed record Row(string Label, string Value, string Level);
    internal sealed record ViewPage(string Id, string Name, Row[] Rows);
    internal sealed record Frame(string ConfigVersion, PageConfig[] Pages, string PushVersion,
        IReadOnlyDictionary<string, PushItem> Items, JsonElement? Dashboard = null);

    internal Frame Get()
    {
        if (Volatile.Read(ref _current) is { } frame) return frame;
        var settings = config.Get();
        var configured = settings.Pages?.FirstOrDefault(p => p.Id == "new-oracle");
        var page = new PageConfig
        {
            Id = "new-oracle", Title = configured?.Title ?? "New Oracle",
            Widgets =
            [
                Native("cpu", "stat", 0, 0, 2, "metric", "cpu"),
                Native("ram", "stat", 6, 0, 2, "metric", "ram"),
                Native("disks", "meters", 0, 2, 3),
                Native("net", "chart", 6, 2, 3, "metrics", new[] { "down", "up" }),
            ],
        };
        PageConfig[] pages = [page];
        return new Frame(Digest(pages), pages, "", NoItems);
    }

    private static WidgetConfig Native(string id, string type, int x, int y, int height,
        string? option = null, object? value = null)
    {
        var widget = new WidgetConfig { Id = id, Type = type, X = x, Y = y, W = 6, H = height };
        if (option is not null) widget.Set(option, value);
        return widget;
    }

    private static string Digest<T>(T value) => Convert.ToHexString(SHA256.HashData(
        JsonSerializer.SerializeToUtf8Bytes(value, Json)));

    internal static Frame Decode(byte[] raw, long at)
    {
        if (raw.Length > MaxViewBytes) throw new InvalidDataException("Dashboard view too large.");
        using var doc = JsonDocument.Parse(raw);
        var source = doc.RootElement;
        JsonElement? dashboard = null;
        if (source.ValueKind == JsonValueKind.Object && source.TryGetProperty("dashboard", out var candidate)
            && candidate.ValueKind == JsonValueKind.Object && candidate.TryGetProperty("nodes", out var nodes)
            && nodes.ValueKind == JsonValueKind.Array && nodes.GetArrayLength() <= 40)
        {
            dashboard = candidate.Clone();
            source = source.GetProperty("pages");
        }
        var view = source.Deserialize<ViewPage[]>(Json);
        if (view is not { Length: > 0 and <= 48 })
            throw new InvalidDataException("Dashboard page count.");
        var pages = new List<PageConfig>(view.Length);
        var items = new Dictionary<string, PushItem>(view.Length);
        var ids = new HashSet<string>();
        foreach (var entry in view)
        {
            if (entry?.Id is not { } id || !Key.IsMatch(id) || entry.Name is not { Length: > 0 and <= 60 }
                || entry.Rows is not { Length: <= 90 } || !ids.Add(id))
                throw new InvalidDataException("Invalid dashboard page.");
            var widgets = new List<WidgetConfig>();
            var chunks = entry.Rows.Chunk(25).ToArray();
            if (chunks.Length == 0) chunks = [Array.Empty<Row>()];
            for (var index = 0; index < chunks.Length; index++)
            {
                var key = $"icc-{id}-{index}";
                var rows = chunks[index];
                if (rows.Any(r => r?.Label is not { Length: > 0 and <= 160 }
                               || r.Value is not { Length: <= 240 }
                               || r.Level is not ("" or "ok" or "warn" or "error" or "info")))
                    throw new InvalidDataException("Invalid dashboard row.");
                var widget = new WidgetConfig
                {
                    Id = key, Type = "push", X = 0, Y = index * 6, W = 12, H = 6,
                };
                widget.Set("key", key);
                widget.Set("title", index == 0 ? entry.Name : $"{entry.Name} · {index + 1}");
                widget.Set("style", "list");
                widgets.Add(widget);
                items.Add(key, new PushItem(JsonSerializer.SerializeToElement(new { items = rows }, Json), at, null));
            }
            pages.Add(new PageConfig { Id = id, Title = entry.Name, IdleSec = 0, Widgets = widgets });
        }
        return new Frame(Digest(pages), [.. pages], Convert.ToHexString(SHA256.HashData(raw)), items, dashboard);
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var stamp = DateTime.MinValue;
        DateTime changed = DateTime.MinValue;
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(1));
        do
        {
            var seen = File.GetLastWriteTimeUtc(path);
            var now = DateTime.UtcNow;
            if (seen == DateTime.FromFileTimeUtc(0) || now - changed > TimeSpan.FromSeconds(45))
            {
                if (Interlocked.Exchange(ref _current, null) is not null) StateSignal.Poke();
            }
            if (seen == stamp || now - seen > TimeSpan.FromSeconds(45)) continue;
            stamp = seen;
            try
            {
                using var file = new FileStream(path, FileMode.Open, FileAccess.Read,
                    FileShare.ReadWrite | FileShare.Delete);
                if (file.Length > MaxViewBytes) continue;
                var raw = new byte[file.Length];
                await file.ReadExactlyAsync(raw, stoppingToken);
                var decoded = Decode(raw, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds());
                changed = now;
                if (Volatile.Read(ref _current)?.PushVersion == decoded.PushVersion) continue;
                Volatile.Write(ref _current, decoded);
                StateSignal.Poke();
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException or KeyNotFoundException or InvalidDataException)
            {
                // A transient invalid file keeps the previous dashboard until it goes stale.
            }
        }
        while (await timer.WaitForNextTickAsync(stoppingToken));
    }
}
