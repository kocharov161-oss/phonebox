using System.Text;
using System.Text.Json;
using PhoneBox.Agent;
using Xunit;

public class IccNotificationGatewayTests
{
    private static readonly string Token = new('a',64);
    private static byte[] Bytes(string value) => Encoding.UTF8.GetBytes(value);
    [Fact]
    public void RouteRequiresExplicitOptInAndIsNotGeneric()
    {
        Assert.False(new IccOperator("/test","/test.sock","/codex.sock").AllowsNotification("POST",IccNotificationGateway.Path));
        Assert.False(new IccOperator("/test","/test.sock",notifications:true).AllowsNotification("POST",IccNotificationGateway.Path));
        var op = new IccOperator("/test","/test.sock","/codex.sock",true);
        Assert.True(op.AllowsNotification("POST",IccNotificationGateway.Path));
        Assert.False(op.AllowsNotification("GET",IccNotificationGateway.Path));
        Assert.False(RemotePanel.Allowed("POST",IccNotificationGateway.Path));
        Assert.False(op.AllowsCodex("POST",IccNotificationGateway.Path));
    }
    [Theory]
    [InlineData("null")]
    [InlineData("0")]
    [InlineData("9007199254740991")]
    public void OnlyAggregateOperationForwarded(string cursor)
    {
        Assert.True(IccNotificationGateway.TryFrame(Bytes("{\"token\":\""+Token+"\",\"after\":"+cursor+"}"),out var frame));
        using var doc = JsonDocument.Parse(frame);
        Assert.Equal("notification_poll",doc.RootElement.GetProperty("op").GetString());
        Assert.Equal(Token,doc.RootElement.GetProperty("token").GetString());
        Assert.Equal(cursor,doc.RootElement.GetProperty("after").GetRawText());
    }
    [Fact]
    public void RejectsUnknownFieldsInvalidTokenAndCursor()
    {
        foreach (var cursor in new[]{"true","-1","1.5","9007199254740992","\"1\""})
            Assert.False(IccNotificationGateway.TryFrame(Bytes("{\"token\":\""+Token+"\",\"after\":"+cursor+"}"),out _));
        foreach (var body in new[]{"{}", "{\"token\":\"short\",\"after\":null}",
            "{\"token\":\""+Token+"\",\"after\":null,\"op\":\"submit\"}",
            "{\"token\":\""+Token+"\",\"after\":null,\"after\":0}"})
            Assert.False(IccNotificationGateway.TryFrame(Bytes(body),out _));
    }
    [Fact]
    public void OnlyBoundedCountAndCursorMayLeaveGateway()
    {
        Assert.True(IccNotificationGateway.TryResult(Bytes("{\"ok\":true,\"data\":{\"schema\":1,\"cursor\":2,\"count\":1,\"complete\":false}}"),out var result));
        Assert.Equal(4,result.EnumerateObject().Count());
        foreach (var body in new[]{"{\"ok\":false}", "{\"ok\":true,\"data\":{\"schema\":1,\"cursor\":2,\"count\":1,\"complete\":false,\"secret\":\"x\"}}",
            "{\"ok\":true,\"data\":{\"schema\":1,\"cursor\":2,\"count\":20001,\"complete\":false}}",
            "{\"ok\":true,\"data\":{\"schema\":1,\"cursor\":2,\"count\":1,\"complete\":true}}"})
            Assert.False(IccNotificationGateway.TryResult(Bytes(body),out _));
    }
}
