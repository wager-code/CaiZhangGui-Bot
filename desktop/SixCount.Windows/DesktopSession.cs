using System.Net;
using System.Net.Http.Json;
using System.Security.Cryptography.X509Certificates;
using System.Text.Json;

namespace SixCount.Windows;

internal sealed record GrantedRoom(long ChatId, string WechatId, string Name);
internal sealed record DesktopGrant(string Username, string Robot, GrantedRoom[] Groups, string? Token);

internal sealed class DesktopSession : IDisposable
{
    private static readonly JsonSerializerOptions Json = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    private readonly HttpClient http;
    private readonly X509Certificate2? authority;
    private readonly Uri origin;
    private readonly RoomId[] workerRooms;
    public DesktopGrant Grant { get; }
    public AdapterProfile Profile { get; }

    private DesktopSession(HttpClient http, X509Certificate2? authority, AdapterProfile profile, DesktopGrant grant)
    {
        this.http = http;
        this.authority = authority;
        origin = new Uri(profile.Server);
        Grant = grant;
        http.DefaultRequestHeaders.Authorization = new("Bearer", grant.Token);
        var rooms = profile.Rooms is null ? grant.Groups : grant.Groups.Where(g =>
            profile.Rooms.Contains(new RoomId(g.ChatId, g.WechatId))).ToArray();
        if (profile.Rooms is not null && rooms.Length != profile.Rooms.Length)
            throw new InvalidOperationException("连接配置包含当前客户未获授权的群，请选择对应的连接配置。");
        workerRooms = rooms.Select(g => new RoomId(g.ChatId, g.WechatId)).ToArray();
        string path = Path.Combine(Path.GetTempPath(), $"sixcount-session-{Guid.NewGuid():N}.json");
        Profile = profile with { FileName = path };
        // The adapter reads the exact server-authorized configuration, even if the
        // operator later edits the original connection file.
        using var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
        JsonSerializer.Serialize(file, new { server = profile.Server, account = grant.Robot,
            account_name = profile.AccountName, ca = profile.Certificate, listen_only = profile.ListenOnly,
            chats = rooms }, Json);
    }

    public static async Task<DesktopSession> LoginAsync(AdapterProfile config, string username, string password)
    {
        var handler = new SocketsHttpHandler { AllowAutoRedirect = false, UseCookies = false };
        X509Certificate2? ca = null;
        var client = new HttpClient(handler) { BaseAddress = new Uri(config.Server), Timeout = TimeSpan.FromSeconds(12),
            MaxResponseContentBufferSize = 256 * 1024 };
        try
        {
            if (config.Certificate is not null)
            {
                ca = X509Certificate2.CreateFromPem(File.ReadAllText(config.Certificate));
                handler.SslOptions.CertificateChainPolicy = new X509ChainPolicy {
                    TrustMode = X509ChainTrustMode.CustomRootTrust, CustomTrustStore = { ca },
                    ApplicationPolicy = { new System.Security.Cryptography.Oid("1.3.6.1.5.5.7.3.1") },
                    RevocationMode = X509RevocationMode.NoCheck
                };
            }
            using var reply = await PostAsync(client, "/v1/desktop/login", new { username, password, robot = config.Account });
            if (reply.StatusCode == HttpStatusCode.Unauthorized) throw new InvalidOperationException("账号、密码或机器人授权不符。");
            if (reply.StatusCode == HttpStatusCode.TooManyRequests) throw new InvalidOperationException("登录请求较多，请稍后重试。");
            reply.EnsureSuccessStatusCode();
            var grant = await reply.Content.ReadFromJsonAsync<DesktopGrant>(Json);
            if (grant?.Username != username || grant.Robot != config.Account || grant.Groups is not { Length: > 0 }
                || grant.Token is null || !System.Text.RegularExpressions.Regex.IsMatch(grant.Token, @"\A[A-Za-z0-9_-]{43}\z")
                || grant.Groups.Any(g => g.ChatId <= 0 || string.IsNullOrWhiteSpace(g.WechatId))
                || grant.Groups.Select(g => g.ChatId).Distinct().Count() != grant.Groups.Length)
                throw new InvalidOperationException("服务器返回的账号或群授权无效。");
            return new DesktopSession(client, ca, config, grant);
        }
        catch { client.Dispose(); ca?.Dispose(); throw; }
    }

    // The connector protocol deliberately requires a bounded Content-Length.
    private static async Task<HttpResponseMessage> PostAsync(HttpClient client, string path, object body)
    {
        using var content = new StringContent(JsonSerializer.Serialize(body), System.Text.Encoding.UTF8, "application/json");
        return await client.PostAsync(path, content);
    }

    public bool Allows(ConnectorSnapshot data)
    {
        if (!data.QueueAvailable || data.QueueAccount is null)
            return !data.QueueAvailable && data.Events.Length == 0 && data.Groups.Length == 0 && data.Review == 0;
        if (data.QueueAccount != Grant.Robot || data.QueuePort != origin.Port
            || !string.Equals(data.QueueHost, origin.IdnHost, StringComparison.OrdinalIgnoreCase)
            || data.HistoricalBindings is null) return false;
        var allowed = Grant.Groups.Select(g => new RoomId(g.ChatId, g.WechatId)).ToHashSet();
        var known = data.HistoricalBindings.Select(g => g.ChatId).ToHashSet();
        return data.HistoricalBindings.All(allowed.Contains) && data.Groups.All(g => known.Contains(g.ChatId))
            && data.Events.All(e => known.Contains(e.ChatId));
    }

    public async Task<bool> StillAuthorizedAsync()
    {
        using var response = await PostAsync(http, "/v1/desktop/profile", new { });
        if (Denied(response.StatusCode)) return false;
        response.EnsureSuccessStatusCode();
        var current = await response.Content.ReadFromJsonAsync<DesktopGrant>(Json);
        if (current is null || string.IsNullOrWhiteSpace(current.Username) || string.IsNullOrWhiteSpace(current.Robot)
            || current.Groups is null || current.Groups.Any(g => g is null || g.ChatId <= 0 || string.IsNullOrWhiteSpace(g.WechatId))
            || current.Groups.Select(g => g.ChatId).Distinct().Count() != current.Groups.Length)
            throw new JsonException("服务器返回的授权格式无效。");
        if (current.Username != Grant.Username || current.Robot != Grant.Robot
            || !current.Groups.Select(g => new RoomId(g.ChatId, g.WechatId)).ToHashSet()
                .SetEquals(Grant.Groups.Select(g => new RoomId(g.ChatId, g.WechatId)))) return false;

        using var status = await PostAsync(http, "/v1/account/status", new
        {
            account = Grant.Robot,
            chats = workerRooms.Select(room => new { chat_id = room.ChatId, wechat_id = room.WechatId }),
        });
        if (Denied(status.StatusCode)) return false;
        status.EnsureSuccessStatusCode();
        var result = await status.Content.ReadFromJsonAsync<JsonElement>();
        if (result.ValueKind != JsonValueKind.Object || !result.TryGetProperty("accepted", out var accepted)
            || accepted.ValueKind != JsonValueKind.True) throw new JsonException("服务器返回的连接状态无效。");
        return true;
    }

    private static bool Denied(HttpStatusCode status) => status is HttpStatusCode.Unauthorized
        or HttpStatusCode.Forbidden or HttpStatusCode.PreconditionFailed;

    internal Task<HttpResponseMessage> UpdateGetAsync(string path, bool download = false, CancellationToken cancellation = default) =>
        http.GetAsync(path, download ? HttpCompletionOption.ResponseHeadersRead : HttpCompletionOption.ResponseContentRead, cancellation);

    public async Task LogoutAsync()
    {
        try { using var response = await PostAsync(http, "/v1/desktop/logout", new { }); }
        catch (Exception e) when (e is HttpRequestException or TaskCanceledException) { }
    }

    public void Dispose()
    {
        http.Dispose();
        authority?.Dispose();
        try { File.Delete(Profile.FileName); }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
    }
}
