using System.Diagnostics;
using System.Text;
using System.Text.Json;

namespace SixCount.Windows;

internal sealed record AdapterProfile(string FileName, string Server, string Account, string? AccountName,
    string? Certificate, bool ListenOnly)
{
    public RoomId[]? Rooms { get; init; }
    public static AdapterProfile Read(string path)
    {
        path = Path.GetFullPath(path);
        using var file = File.OpenRead(path);
        if (file.Length > 1024 * 1024) throw new InvalidOperationException("微信连接配置超过大小限制。");
        using var reader = new StreamReader(file, Encoding.UTF8, detectEncodingFromByteOrderMarks: true);
        using var document = JsonDocument.Parse(reader.ReadToEnd());
        var root = document.RootElement;
        if (root.ValueKind != JsonValueKind.Object || !root.TryGetProperty("server", out var value)
            || value.ValueKind != JsonValueKind.String)
            throw new InvalidOperationException("微信连接配置缺少服务器地址。");
        string origin = value.GetString()!.Trim();
        if (!Uri.TryCreate(origin, UriKind.Absolute, out var uri) || uri.Scheme != Uri.UriSchemeHttps
            || !string.IsNullOrEmpty(uri.UserInfo) || uri.AbsolutePath != "/" || uri.Query.Length != 0 || uri.Fragment.Length != 0)
            throw new InvalidOperationException("微信连接配置须填写 HTTPS 服务器地址。");
        var account = root.TryGetProperty("account", out var identity) && identity.ValueKind == JsonValueKind.String
            ? identity.GetString()!.Trim() : "";
        if (account.Length is 0 or > 120)
            throw new InvalidOperationException("微信连接配置须填写机器人微信账号。");
        string? accountName = null;
        if (root.TryGetProperty("account_name", out var name) && name.ValueKind != JsonValueKind.Null)
        {
            if (name.ValueKind != JsonValueKind.String || name.GetString()!.Trim().Length > 64)
                throw new InvalidOperationException("机器人显示名须为最多 64 字的文本。");
            accountName = name.GetString()!.Trim();
        }

        string? certificate = null;
        if (root.TryGetProperty("ca", out var ca) && ca.ValueKind != JsonValueKind.Null)
        {
            if (ca.ValueKind != JsonValueKind.String || string.IsNullOrWhiteSpace(ca.GetString()))
                throw new InvalidOperationException("连接配置的证书路径无效。");
            certificate = Path.GetFullPath(ca.GetString()!, Path.GetDirectoryName(path)!);
        }
        bool listenOnly = false;
        if (root.TryGetProperty("listen_only", out var mode))
        {
            if (mode.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
                throw new InvalidOperationException("只监听设置必须是 true 或 false。");
            listenOnly = mode.GetBoolean();
        }
        RoomId[]? rooms = null;
        if (root.TryGetProperty("chats", out var chats))
        {
            if (chats.ValueKind != JsonValueKind.Array) throw new InvalidOperationException("群绑定必须是列表。");
            rooms = chats.EnumerateArray().Select(item => {
                if (item.ValueKind != JsonValueKind.Object || !item.TryGetProperty("chat_id", out var id) ||
                    id.ValueKind != JsonValueKind.Number || !id.TryGetInt64(out long number) || number <= 0 ||
                    !item.TryGetProperty("wechat_id", out var wx) || wx.ValueKind != JsonValueKind.String ||
                    string.IsNullOrWhiteSpace(wx.GetString())) throw new InvalidOperationException("群绑定无效。");
                return new RoomId(number, wx.GetString()!.Trim());
            }).ToArray();
            if (rooms.Length == 0 || rooms.DistinctBy(r => r.ChatId).Count() != rooms.Length ||
                rooms.DistinctBy(r => r.WechatId).Count() != rooms.Length)
                throw new InvalidOperationException("请配置互不重复的群绑定。");
        }
        return new AdapterProfile(path, origin, account, accountName, certificate, listenOnly) { Rooms = rooms };
    }
}

internal sealed record AdapterExit(int Code, string LastError);

internal sealed class AdapterProcess : IDisposable
{
    private readonly Process process;
    private bool stopping;

    private AdapterProcess(Process process)
    {
        this.process = process;
        Completion = ObserveAsync(process);
    }

    public Task<AdapterExit> Completion { get; }

    public static AdapterProcess Start(string executable, AdapterProfile profile, string queue, string? credential)
    {
        if (!File.Exists(executable)) throw new InvalidOperationException("当前目录缺少 SixCountWeChatAdapter.exe。");
        var options = new ProcessStartInfo(executable)
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        options.Environment["PYTHONUTF8"] = "1";
        if (!string.IsNullOrEmpty(credential)) options.Environment["SIXCOUNT_WORKER_TOKEN"] = credential;
        foreach (string argument in new[] { "--desktop", "--config", profile.FileName, "--state", queue })
            options.ArgumentList.Add(argument);
        if (profile.Certificate is not null)
        {
            options.ArgumentList.Add("--ca");
            options.ArgumentList.Add(profile.Certificate);
        }
        if (profile.ListenOnly) options.ArgumentList.Add("--listen-only");
        return new AdapterProcess(Process.Start(options) ?? throw new InvalidOperationException("无法启动微信适配器。"));
    }

    public void Stop()
    {
        if (stopping) return;
        stopping = true;
        try
        {
            process.StandardInput.Close();
        }
        catch (IOException) when (process.HasExited)
        {
        }
    }

    private static async Task<AdapterExit> ObserveAsync(Process child)
    {
        var output = DrainAsync(child.StandardOutput);
        var error = DrainAsync(child.StandardError);
        await child.WaitForExitAsync();
        await output;
        return new AdapterExit(child.ExitCode, await error);
    }

    private static async Task<string> DrainAsync(StreamReader stream)
    {
        string latest = "";
        while (await stream.ReadLineAsync() is { } line)
        {
            if (!string.IsNullOrWhiteSpace(line)) latest = line.Trim();
        }
        return latest.Length > 240 ? latest[..240] : latest;
    }

    public void Dispose()
    {
        Stop();
        process.Dispose();
    }
}
