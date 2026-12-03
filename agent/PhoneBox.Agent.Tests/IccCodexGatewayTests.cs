using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using PhoneBox.Agent;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Http.Features;
using Xunit;

public class IccCodexGatewayTests
{
    private static byte[] Proof(ECDsa key, string device, string method = "connection", long? issued = null, bool tamper = false, object? parameters = null, string? epoch = null)
    {
        var now = issued ?? DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        var raw = JsonSerializer.SerializeToUtf8Bytes(new { v = 1, id = "job-1", device, node = "icebook",
            epoch, method, @params = parameters ?? new { }, issued = now, expires = now + 60 });
        var sig = key.SignData(Encoding.UTF8.GetBytes("icc-codex-v1\n").Concat(raw).ToArray(),
            HashAlgorithmName.SHA256, DSASignatureFormat.Rfc3279DerSequence);
        if (tamper) raw[^2] ^= 1;
        return JsonSerializer.SerializeToUtf8Bytes(new { body = Convert.ToBase64String(raw), signature = Convert.ToBase64String(sig) });
    }

    [Fact]
    public void ValidProofKeepsOriginalBytesAndCannotChooseSocketOperation()
    {
        using var key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        var der = key.ExportSubjectPublicKeyInfo();
        var device = Convert.ToHexStringLower(SHA256.HashData(der));
        var input = Proof(key,device);
        Assert.True(IccCodexGateway.TryFrame(input,device,der,out var frame));
        using var src = JsonDocument.Parse(input);
        using var output = JsonDocument.Parse(frame);
        Assert.Equal("submit",output.RootElement.GetProperty("op").GetString());
        Assert.Equal(src.RootElement.GetProperty("body").GetString(),output.RootElement.GetProperty("job").GetProperty("body").GetString());
        Assert.False(IccCodexGateway.TryFrame(Proof(key,device,"nodes"),device,der,out _));
        Assert.True(IccCodexGateway.TryFrame(Proof(key,device,"result"),device,der,out frame));
        using var result = JsonDocument.Parse(frame);
        Assert.Equal("result",result.RootElement.GetProperty("op").GetString());
    }

    [Fact]
    public void RejectsWrongIdentityKeyTamperAndExpiry()
    {
        using var key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        using var other = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        var der = key.ExportSubjectPublicKeyInfo();
        var device = Convert.ToHexStringLower(SHA256.HashData(der));
        Assert.False(IccCodexGateway.TryFrame(Proof(key,device),new string('0',64),der,out _));
        Assert.False(IccCodexGateway.TryFrame(Proof(other,device),device,der,out _));
        Assert.False(IccCodexGateway.TryFrame(Proof(key,device,tamper:true),device,der,out _));
        Assert.False(IccCodexGateway.TryFrame(Proof(key,device,issued:1),device,der,out _));
        Assert.False(IccCodexGateway.TryFrame(Encoding.UTF8.GetBytes("{\"body\":\"a\",\"body\":\"b\",\"signature\":\"c\"}"),device,der,out _));
    }

    [Fact]
    public void ActivityAdmitsOnlySignedArchiveQueryAndPreservesOriginalProof()
    {
        using var key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        using var other = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        var der = key.ExportSubjectPublicKeyInfo();
        var device = Convert.ToHexStringLower(SHA256.HashData(der));
        foreach (var parameters in new object[] { new { }, new { before = 1L }, new { before = 9007199254740991L } })
        {
            var input = Proof(key,device,"activity",parameters:parameters);
            Assert.True(IccCodexGateway.TryFrame(input,device,der,out var frame));
            using var src = JsonDocument.Parse(input);
            using var output = JsonDocument.Parse(frame);
            Assert.Equal("submit",output.RootElement.GetProperty("op").GetString());
            Assert.Equal(src.RootElement.GetProperty("body").GetString(),output.RootElement.GetProperty("job").GetProperty("body").GetString());
            Assert.Equal(src.RootElement.GetProperty("signature").GetString(),output.RootElement.GetProperty("job").GetProperty("signature").GetString());
        }
        foreach (var parameters in new object[] { new { before = 0 }, new { before = -1 }, new { before = true },
            new { before = "1" }, new { before = 1.5 }, new { before = 9007199254740992L },
            new { before = 1, command = "forbidden" }, new { command = "forbidden" }, Array.Empty<int>() })
            Assert.False(IccCodexGateway.TryFrame(Proof(key,device,"activity",parameters:parameters),device,der,out _));
        Assert.False(IccCodexGateway.TryFrame(Proof(key,device,"activity",epoch:new string('a',32)),device,der,out _));
        Assert.False(IccCodexGateway.TryFrame(Proof(other,device,"activity"),device,der,out _));
        Assert.False(IccCodexGateway.TryFrame(Proof(key,device,"activity",issued:1),device,der,out _));
        Assert.False(IccCodexGateway.TryFrame(Proof(key,device,"activity",tamper:true),device,der,out _));
    }

    private sealed class BodyLimit(bool readOnly) : IHttpMaxRequestBodySizeFeature
    {
        public bool IsReadOnly => readOnly;
        public long? MaxRequestBodySize { get; set; } = 1024;
    }

    [Fact]
    public void CodexBodyLimitIsBoundedAndMustBeSetBeforeReading()
    {
        var context = new DefaultHttpContext();
        Assert.False(IccOperator.TryConfigureCodexBodyLimit(context));
        var readOnly = new BodyLimit(true);
        context.Features.Set<IHttpMaxRequestBodySizeFeature>(readOnly);
        Assert.False(IccOperator.TryConfigureCodexBodyLimit(context));
        Assert.Equal(1024L, readOnly.MaxRequestBodySize);
        var writable = new BodyLimit(false);
        context.Features.Set<IHttpMaxRequestBodySizeFeature>(writable);
        Assert.True(IccOperator.TryConfigureCodexBodyLimit(context));
        Assert.Equal((long)IccOperator.CodexBodyLimit, writable.MaxRequestBodySize);
        Assert.Equal(182000, IccOperator.CodexBodyLimit);
    }

    [Fact]
    public void NewRouteIsOptInAndNotPartOfGenericPublicAllowlist()
    {
        Assert.False(new IccOperator("/test","/test.sock").AllowsCodex("POST",IccOperator.CodexPath));
        Assert.True(new IccOperator("/test","/test.sock","/codex.sock").AllowsCodex("POST",IccOperator.CodexPath));
        Assert.False(new IccOperator("/test","/test.sock","/codex.sock").AllowsCodex("GET",IccOperator.CodexPath));
        Assert.False(RemotePanel.Allowed("POST",IccOperator.CodexPath));
    }
}
