using System.Diagnostics;
using System.Text;
using System.Text.Json;

namespace SixCount.Windows;

internal sealed record Group(long ChatId, string ChatName);
internal sealed record GroupBinding(long ChatId, string WechatId, bool Listening, bool Replies);
internal sealed record RoomId(long ChatId, string WechatId);
internal sealed record ReplyConflict(string RequestId, long ChatId, string WechatId, string Result);
internal sealed record DeliveryProgress(string State);

internal sealed record MessageRow(long Id, DateTimeOffset ObservedAt, long ChatId, string ChatName,
    string Direction, string Participant, string Kind, string Preview, string State, long? RelatedEventId,
    string? UploadState, int? UploadCode)
{
    public string Outcome => (UploadState ?? State) switch
    {
        "received" => "已读取",
        "pending" => "待上传",
        "accepted" => "服务器已接收",
        "rejected" => "上传待核对",
        "sent" => "已确认发送",
        "deferred" => "待发送",
        "sending" => "发送中",
        "unknown" => "待核对",
        _ => State,
    };
    public string? UploadDetail => UploadState switch
    {
        "pending" => "消息保存在本机队列，等待上传。",
        "accepted" => "服务器已确认接收。入账状态可在工作台核对。",
        "rejected" => UploadCode switch
        {
            -1 => "本机群绑定已变更，请核对连接配置。",
            -2 => "消息超过客户端上传上限，请在微信里查看原文。",
            400 => "服务器拒绝了消息格式，请核对原始消息。",
            403 => "会话授权不符，请核对群绑定和服务器授权。",
            409 => "服务器返回状态冲突，请在工作台核对。",
            _ => "上传需要人工核对。",
        },
        _ => null,
    };
    public string DirectionLabel => Direction == "received" ? "收到" : "发出";
    public string Sender => Direction == "received" ? Participant : Program.ProductName;
}

internal sealed record ConnectorSnapshot(bool QueueAvailable, long Pending, long Rejected,
    long Review, Group[] Groups, MessageRow[] Events, long? NextBefore, bool Paused, GroupBinding[] Bindings,
    string? AdapterState, ReplyConflict[]? ReplyConflicts, long[]? BindingReview, DeliveryProgress? Delivery,
    string? QueueAccount, string? QueueHost, int? QueuePort, RoomId[]? HistoricalBindings, bool UnverifiedEmpty,
    string? AdapterNetwork);

internal sealed class ConnectorReader(string connector)
{
    private static readonly JsonSerializerOptions Json = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };

    public async Task<ConnectorSnapshot> InspectAsync(string state, long? chat, string direction,
        string query, bool review, long? before, long? at = null)
    {
        var args = new List<string> { "inspect", "--state", state, "--direction", direction };
        if (chat.HasValue) args.AddRange(["--chat-id", chat.Value.ToString()]);
        if (before.HasValue) args.AddRange(["--before", before.Value.ToString()]);
        if (at.HasValue) args.AddRange(["--at", at.Value.ToString()]);
        if (query.Length != 0) args.AddRange(["--query=" + query]);
        if (review) args.Add("--review");
        var result = await ReadAsync(args);
        return JsonSerializer.Deserialize<ConnectorSnapshot>(result, Json)
            ?? throw new InvalidOperationException("连接器未返回本机状态。");
    }

    public Task SetPauseAsync(string state, bool paused) => ControlAsync(state, new { paused });

    public Task SetGroupsAsync(string state, GroupBinding[] groups) => ControlAsync(state, new { groups });

    public Task ResolveReplyConflictAsync(string state, ReplyConflict conflict) =>
        ControlAsync(state, new { resolve_reply_conflict = conflict });

    private async Task ControlAsync(string state, object settings)
    {
        string result = await ReadAsync(["control", "--state", state],
            JsonSerializer.Serialize(settings, Json));
        AssertAccepted(result, "连接器未确认保存本机设置。");
    }

    private static void AssertAccepted(string result, string error)
    {
        using var reply = JsonDocument.Parse(result);
        if (!reply.RootElement.TryGetProperty("ok", out var accepted) || accepted.ValueKind != JsonValueKind.True)
            throw new InvalidOperationException(error);
    }

    private async Task<string> ReadAsync(IEnumerable<string> arguments, string? input = null)
    {
        if (!File.Exists(connector))
            throw new InvalidOperationException("找不到同目录下的 SixCountConnector.exe。");
        var options = new ProcessStartInfo(connector)
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            RedirectStandardInput = input is not null,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        if (input is not null) options.StandardInputEncoding = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false);
        options.Environment.Remove("SIXCOUNT_WORKER_TOKEN");
        foreach (string argument in arguments) options.ArgumentList.Add(argument);
        using var process = Process.Start(options) ?? throw new InvalidOperationException("无法启动连接器。");
        var output = process.StandardOutput.ReadToEndAsync();
        var error = process.StandardError.ReadToEndAsync();
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15));
        try
        {
            if (input is not null)
            {
                await process.StandardInput.WriteLineAsync(input.AsMemory(), timeout.Token);
                process.StandardInput.Close();
            }
            await process.WaitForExitAsync(timeout.Token);
        }
        catch (OperationCanceledException)
        {
            if (!process.HasExited) process.Kill();
            throw new TimeoutException("连接器响应超时。");
        }
        if (process.ExitCode != 0)
        {
            string reason = (await error).Trim();
            throw new InvalidOperationException(reason.Length == 0 ? "连接器读取失败。" : reason);
        }
        return await output;
    }
}
