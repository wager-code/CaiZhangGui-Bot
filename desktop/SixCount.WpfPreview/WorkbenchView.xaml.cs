using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;

namespace SixCount.WpfPreview;

public partial class WorkbenchView : UserControl
{
    private readonly PreviewSession session = new();
    internal event Action? SignedOut;

    public WorkbenchView()
    {
        InitializeComponent();
        CurrentAccount.Text = PreviewSession.Username;
        FirstGroupName.Text = PreviewSession.FirstGroup;
        SecondGroupName.Text = PreviewSession.SecondGroup;
        AutomationProperties.SetName(FirstGroupNav, PreviewSession.FirstGroup);
        AutomationProperties.SetName(SecondGroupNav, PreviewSession.SecondGroup);

        GroupFilter.ItemsSource = new[] { "全部群聊", PreviewSession.FirstGroup, PreviewSession.SecondGroup };
        DirectionFilter.ItemsSource = new[] { "全部方向", "收到", "发出" };
        GroupFilter.SelectedIndex = DirectionFilter.SelectedIndex = 0;
        GroupFilter.SelectionChanged += ChangeFilter;
        DirectionFilter.SelectionChanged += ChangeFilter;
        RenderState("已载入两个测试群的演示记录。");
        RenderLog();
    }

    private void FocusWorkbench(object sender, RoutedEventArgs e) => WorkbenchNav.Focus();

    private void SignOut(object sender, RoutedEventArgs e) => SignedOut?.Invoke();

    private void ResetFilters(object sender, RoutedEventArgs e) =>
        GroupFilter.SelectedIndex = DirectionFilter.SelectedIndex = 0;

    private void FilterFirstGroup(object sender, RoutedEventArgs e) => GroupFilter.SelectedItem = PreviewSession.FirstGroup;

    private void FilterSecondGroup(object sender, RoutedEventArgs e) => GroupFilter.SelectedItem = PreviewSession.SecondGroup;

    private void ChangeFilter(object sender, SelectionChangedEventArgs e) => RenderLog();

    private void ToggleConnection(object sender, RoutedEventArgs e)
    {
        var previousPending = session.PendingCount;
        session.ToggleConnection();
        if (previousPending != session.PendingCount)
            RenderLog();

        var activity = session.Connected
            ? previousPending == 0 ? "模拟连接已恢复。" : $"连接已恢复，已模拟补传 {previousPending} 条消息。"
            : session.Listening ? "模拟断线，两个测试群各新增一条待补传记录。" : "模拟断线，监听已暂停。";
        RenderState(activity);
    }

    private void ToggleListening(object sender, RoutedEventArgs e)
    {
        session.ToggleListening();
        if (session.Listening && !session.Connected)
            RenderLog();

        var activity = session.Listening
            ? session.Connected ? "已恢复群聊监听。" : "离线监听已恢复，两个测试群各新增一条待补传记录。"
            : "已暂停群聊监听，保留现有记录。";
        RenderState(activity);
    }

    private void RenderState(string activity)
    {
        ConnectionState.Text = session.Connected ? "已连接" : "已断开";
        ConnectionDot.SetResourceReference(System.Windows.Shapes.Shape.FillProperty, session.Connected ? "Green" : "Amber");
        ConnectionButton.Content = session.Connected ? "模拟断线" : "恢复连接";

        ListeningState.Text = session.Listening ? "监听中" : "已暂停";
        ListeningDot.SetResourceReference(System.Windows.Shapes.Shape.FillProperty, session.Listening ? "Green" : "Amber");
        ListeningButton.Content = session.Listening ? "暂停监听" : "恢复监听";

        PendingCount.Text = session.PendingCount.ToString();
        PendingCount.SetResourceReference(ForegroundProperty, session.PendingCount == 0 ? "Ink" : "Amber");
        Activity.Text = activity;
        Activity.ToolTip = activity;
        UIElementAutomationPeer.FromElement(Activity)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private void RenderLog()
    {
        var group = GroupFilter.SelectedIndex > 0 ? GroupFilter.SelectedItem as string : null;
        MessageDirection? direction = DirectionFilter.SelectedIndex switch
        {
            1 => MessageDirection.Incoming,
            2 => MessageDirection.Outgoing,
            _ => null,
        };
        var matches = session.FindMessages(group, direction).ToList();
        Logs.ItemsSource = matches;
        EmptyLog.Visibility = matches.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        MatchCount.Text = $"共 {matches.Count} 条";
        HighlightGroup(FirstGroupNav, group == PreviewSession.FirstGroup);
        HighlightGroup(SecondGroupNav, group == PreviewSession.SecondGroup);
    }

    private static void HighlightGroup(Button button, bool active)
    {
        if (active)
            button.SetResourceReference(BackgroundProperty, "NavyHover");
        else
            button.ClearValue(BackgroundProperty);
    }

    private void OpenDetails(object sender, RoutedEventArgs e)
    {
        if (sender is Button { DataContext: LogEntry message })
        {
            var details = new LogDetailsWindow(message) { Owner = Window.GetWindow(this) };
            details.ShowDialog();
        }
    }
}
