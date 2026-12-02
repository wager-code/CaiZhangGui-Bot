namespace SixCount.DesignPreview;

internal static class Program
{
    [STAThread]
    private static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        Application.Run(new DeskWindow(args is ["--demo"]));
    }
}

internal sealed record Chat(string Id, string Name, bool Listening, bool Replies);
internal sealed record Entry(int Id, string Time, string GroupId, string Sender, bool Outgoing,
    string Content, string Status, int? Related = null)
{
    public bool NeedsReview => Status == "发送待核对";
}

internal sealed class DemoAccount(string id, string name, string handle, string lastActive, List<Chat> chats, List<Entry> messages)
{
    public string Id { get; } = id;
    public string Name { get; } = name;
    public string Handle { get; } = handle;
    public string LastActive { get; } = lastActive;
    public List<Chat> Chats { get; } = chats;
    public List<Entry> Messages { get; } = messages;
    public bool Paused { get; set; } = true;
    public override string ToString() => Name;
}

internal sealed class DemoSession
{
    private static DemoAccount MainAccount() => new("demo_wx_01", "演示机器人", "liushu_demo", "今天 16:09",
    [
        new("demo-101@chatroom", "测试群", true, true),
        new("demo-202@chatroom", "测试群2", true, true)
    ],
    [
        new(9, "16:09:12", "demo-101@chatroom", "演示机器人", true, "今日汇总已发送，请查收。", "已确认发送", 8),
        new(8, "16:09:10", "demo-101@chatroom", "群成员 A", false, "查今日汇总", "服务器已接收", 9),
        new(7, "16:08:46", "demo-202@chatroom", "演示机器人", true, "昨日记录已整理。", "发送待核对", 6),
        new(6, "16:08:43", "demo-202@chatroom", "群成员 B", false, "查看昨日记录", "服务器已接收", 7),
        new(5, "16:07:28", "demo-101@chatroom", "群成员 C", false, "收到，谢谢。", "待上传"),
        new(4, "16:05:19", "demo-202@chatroom", "演示机器人", true, "机器人在线。", "已确认发送", 3),
        new(3, "16:05:18", "demo-202@chatroom", "群成员 B", false, "状态", "服务器已接收", 4),
        new(2, "16:02:31", "demo-101@chatroom", "演示机器人", true, "本群已开启自动回执。", "已确认发送", 1),
        new(1, "16:02:29", "demo-101@chatroom", "群成员 A", false, "查看群设置", "服务器已接收", 2)
    ]);
    public List<DemoAccount> Accounts { get; } = [MainAccount(),
        new("demo_wx_02", "演示客服", "service_demo", "今天 15:42",
            [new("demo-303@chatroom", "客服测试群", true, false)],
            [new(1, "15:42:03", "demo-303@chatroom", "演示成员", false, "查看客服群状态", "服务器已接收")])];
    public DemoAccount Active { get; private set; }
    public DemoSession() => Active = Accounts[0];
    public void Bind(DemoAccount account) => Active = Accounts.Single(a => a.Id == account.Id);
    public List<Chat> Chats => Active.Chats;
    public List<Entry> Messages => Active.Messages;
    public bool Paused { get => Active.Paused; set => Active.Paused = value; }
    public string Robot => Active.Name;
    public string GroupName(Entry entry) => Chats.First(c => c.Id == entry.GroupId).Name;
}
