using System.Globalization;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace PhoneBox.Agent;

/// <summary>Read-only presets over the existing loopback Prometheus. User input is never treated as PromQL.</summary>
internal static class IccHistory
{
    private static readonly HttpClient Prometheus = new(new SocketsHttpHandler
    {
        UseProxy = false, AllowAutoRedirect = false, ConnectTimeout = TimeSpan.FromSeconds(1),
    })
    {
        BaseAddress = new Uri("http://127.0.0.1:9090/"),
        Timeout = TimeSpan.FromSeconds(3),
        MaxResponseContentBufferSize = 320 * 1024,
    };
    private static readonly SemaphoreSlim Queries = new(2);
    private static readonly Regex Node = new(@"\A[a-z0-9][a-z0-9-]{0,38}\z", RegexOptions.CultureInvariant);

    internal static string? Expression(string node, string metric)
    {
        if (!Node.IsMatch(node)) return null;
        var n = $"{{node=\"{node}\"}}";
        return metric switch
        {
            "cpu" => "icc_cpu_percent" + n,
            "ram" => $"100 * (1 - icc_memory_available_bytes{n} / icc_memory_total_bytes{n})",
            "temperature" => $"icc_temperature_celsius{{node=\"{node}\",sensor=~\"(k10temp|amdgpu|nvme)/.*|[a-z]+_thermal[0-9]*\"}}",
            "network" => $"{{__name__=~\"icc_(receive|transmit)_bytes_per_second\",node=\"{node}\"}}",
            "availability" => $"100 * icc_target_up{n}",
            "latency" => $"1000 * icc_collection_duration_seconds{n}",
            _ => null,
        };
    }

    internal static async Task WriteAsync(HttpContext ctx, JsonElement? dashboard)
    {
        var query = ctx.Request.Query;
        var node = query["node"].ToString();
        var metric = query["metric"].ToString();
        var duration = query["period"].ToString() switch
        {
            "1h" => 3600, "6h" => 21600, "24h" => 86400, "7d" => 604800, "30d" => 2592000, _ => 0,
        };
        var expression = Expression(node, metric);
        if (query.Count != 3 || duration == 0 || expression is null || dashboard is not { } data
            || !data.GetProperty("nodes").EnumerateArray().Any(n => n.ValueKind == JsonValueKind.Object
                && n.TryGetProperty("id", out var id) && id.ValueKind == JsonValueKind.String && id.GetString() == node
                && n.TryGetProperty("active", out var active) && active.ValueKind == JsonValueKind.True))
        {
            ctx.Response.StatusCode = 400;
            return;
        }
        if (!Queries.Wait(0))
        {
            ctx.Response.StatusCode = 429;
            return;
        }
        try
        {
            var end = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
            var start = end - duration;
            var step = duration / 120;
            var now = $"api/v1/query_range?query={Uri.EscapeDataString(expression)}&start={start}&end={end}&step={step}&timeout=2s";
            using var response = await Prometheus.GetAsync(now, ctx.RequestAborted);
            response.EnsureSuccessStatusCode();
            using var body = JsonDocument.Parse(await response.Content.ReadAsByteArrayAsync(ctx.RequestAborted));
            var series = new List<Series>();
            foreach (var item in body.RootElement.GetProperty("data").GetProperty("result").EnumerateArray().Take(14))
            {
                var labels = item.GetProperty("metric");
                string Label(string name) => labels.TryGetProperty(name, out var v) ? v.GetString() ?? "" : "";
                var name = Label("sensor");
                if (name == "") name = Label("__name__");
                var points = new List<double[]>();
                foreach (var point in item.GetProperty("values").EnumerateArray().Take(121))
                {
                    if (point[0].TryGetDouble(out var x) && double.TryParse(point[1].GetString(), NumberStyles.Float,
                            CultureInfo.InvariantCulture, out var y) && double.IsFinite(y))
                        points.Add([x, y]);
                }
                if (points.Count > 0) series.Add(new Series(name, points));
            }
            await ctx.Response.WriteAsJsonAsync(new { start, end, step, series }, ctx.RequestAborted);
        }
        catch (OperationCanceledException) when (ctx.RequestAborted.IsCancellationRequested) { }
        catch (Exception ex) when (ex is OperationCanceledException or HttpRequestException or JsonException or KeyNotFoundException)
        {
            ctx.Response.StatusCode = 503;
        }
        finally { Queries.Release(); }
    }

    private sealed record Series(string Name, List<double[]> Points);
}
