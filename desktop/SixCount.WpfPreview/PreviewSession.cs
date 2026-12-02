namespace SixCount.WpfPreview;

internal enum MessageDirection { Incoming, Outgoing }

internal sealed record LogEntry(
    DateTime Time, string Group, MessageDirection Direction, string Sender, string Body, bool Pending = false)
{
    public string DirectionLabel => Direction == MessageDirection.Incoming ? "收到" : "发出";
    public string Status => Pending ? "待补传" : Direction == MessageDirection.Incoming ? "已上传" : "已发出";
    public string Summary => Body.ReplaceLineEndings("  ");

    public override string ToString() => $"{Time:HH:mm:ss} · {Group} · {DirectionLabel}";
}

internal sealed class PreviewSession
{
    public const string Username = "demo";
    public const string Password = "demo123";
    public const string FirstGroup = "测试群";
    public const string SecondGroup = "测试群2";
    private const string Robot = "演示机器人";
    private const string MemberA = "演示成员 A";
    private const string MemberB = "演示成员 B";
    private readonly List<LogEntry> messages;

    public bool Connected { get; private set; } = true;
    public bool Listening { get; private set; } = true;
    public int PendingCount => messages.Count(message => message.Pending);

    public PreviewSession()
    {
        var start = DateTime.Now.AddMinutes(-7);
        messages =
        [
            new(start.AddSeconds(371), SecondGroup, MessageDirection.Outgoing, Robot, "测试回执：已收到汇总请求。\n本条回执由演示数据生成。"),
            new(start.AddSeconds(369), SecondGroup, MessageDirection.Incoming, MemberB, "汇总"),
            new(start.AddSeconds(300), FirstGroup, MessageDirection.Outgoing, Robot, "测试回执：资料已收录。\n来源：客户端演示\n记录类型：群聊文本"),
            new(start.AddSeconds(299), FirstGroup, MessageDirection.Incoming, MemberA, "演示资料\n这是用于检查客户端收发记录、长文本显示和日志详情的合成多行消息。\n附件说明：本条记录无附件。"),
            new(start.AddSeconds(185), SecondGroup, MessageDirection.Outgoing, Robot, "测试回执：测试群2当前监听正常。"),
            new(start.AddSeconds(183), SecondGroup, MessageDirection.Incoming, MemberB, "状态"),
            new(start.AddSeconds(45), FirstGroup, MessageDirection.Outgoing, Robot, "测试回执：测试群当前监听正常。"),
            new(start.AddSeconds(43), FirstGroup, MessageDirection.Incoming, MemberA, "状态"),
        ];
    }

    public IEnumerable<LogEntry> FindMessages(string? group, MessageDirection? direction) =>
        messages.Where(message => (group is null || message.Group == group) &&
                                  (direction is null || message.Direction == direction));

    public void ToggleListening()
    {
        Listening = !Listening;
        if (Listening && !Connected)
            ReceiveOfflineSamples();
    }

    public void ToggleConnection()
    {
        Connected = !Connected;
        if (Connected)
        {
            for (var index = 0; index < messages.Count; index++)
            {
                if (messages[index].Pending)
                    messages[index] = messages[index] with { Pending = false };
            }
        }
        else if (Listening)
        {
            ReceiveOfflineSamples();
        }
    }

    private void ReceiveOfflineSamples()
    {
        var time = DateTime.Now;
        messages.InsertRange(0,
        [
            new(time, FirstGroup, MessageDirection.Incoming, MemberA, "断线演示：测试群离线收到一条文本。", Pending: true),
            new(time, SecondGroup, MessageDirection.Incoming, MemberB, "断线演示：测试群2离线收到一条文本。", Pending: true),
        ]);
    }
}
