using PhoneBox.Agent;
using Xunit;

public class RemotePanelTests
{
    [Theory]
    [InlineData("152.70.28.205", true)]
    [InlineData("panel.example.org", true)]
    [InlineData("127.1", false)]
    [InlineData("152.070.28.205", false)]
    [InlineData("user@panel.example.org", false)]
    [InlineData("https://panel.example.org", false)]
    [InlineData("panel.example.org:8443", false)]
    public void ValidatesHost(string host, bool accepted) => Assert.Equal(accepted, RemotePanel.ValidHost(host));

    [Theory]
    [InlineData("POST", "/api/pair/claim", true)]
    [InlineData("GET", "/api/stream", true)]
    [InlineData("GET", "/api/config/other", false)]
    [InlineData("POST", "/api/state", false)]
    [InlineData("POST", "/api/pair/start", false)]
    [InlineData("GET", "/api/codex/hook", false)]
    [InlineData("POST", "/api/docker/container/action", false)]
    public void LimitsPublicOperations(string method, string path, bool allowed) =>
        Assert.Equal(allowed, RemotePanel.Allowed(method, path));

    [Fact]
    public void PersistsOnlyKeyHashesAndSupportsRevocation()
    {
        var directory = Directory.CreateTempSubdirectory();
        try
        {
            var store = Path.Combine(directory.FullName, "keys.json");
            var tokens = new RemotePhoneKeys(store);
            var one = tokens.Issue();
            var two = tokens.Issue();
            Assert.DoesNotContain(one, File.ReadAllText(store));
            Assert.DoesNotContain(two, File.ReadAllText(store));
            tokens = new RemotePhoneKeys(store);
            Assert.True(tokens.Authorize("Bearer " + one));
            Assert.True(tokens.Authorize("Bearer " + two));
            Assert.False(tokens.Authorize("Bearer " + new string('0', 64)));
            tokens.RevokeAll();
            Assert.False(new RemotePhoneKeys(store).Authorize("Bearer " + one));
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    [Fact]
    public void WrongRemoteClaimsDoNotCancelTheCodeAndOneClaimWins()
    {
        var pairing = new PairingCodes();
        var (code, _, _) = pairing.Start(100);
        for (var i = 0; i <= PairingCodes.MaxFailures; i++)
            Assert.False(pairing.Claim("wrong", 101, invalidateOnFailure: false));
        var accepted = Enumerable.Range(0, 12).AsParallel()
            .Count(_ => pairing.Claim(code, 101, invalidateOnFailure: false));
        Assert.Equal(1, accepted);
    }
}
