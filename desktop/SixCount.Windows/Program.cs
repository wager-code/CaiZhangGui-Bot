using System.Text.Json;

namespace SixCount.Windows;

internal static class Program
{
    internal const string ProductName = "六叔统计机器人";

    [STAThread]
    private static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        try
        {
            if (DesktopUpdate.Launch(args)) return;
            Run(args);
        }
        catch (Exception error) when (MainWindow.IsReadError(error) || error is InvalidDataException or UnauthorizedAccessException)
        {
            Environment.ExitCode = 1;
            if (!DesktopUpdate.VerifyingStartup) MessageBox.Show(MainWindow.OneLine(error.Message), ProductName);
        }
    }

    private static void Run(string[] args)
    {
        var options = new Dictionary<string, string>();
        for (int i = 0; i < args.Length; i += 2)
        {
            if (i + 1 == args.Length || args[i] is not ("--state" or "--adapter-config")
                || !options.TryAdd(args[i], args[i + 1]))
            {
                MessageBox.Show("用法：SixCountDesktop.exe [--state 队列文件] [--adapter-config 微信连接配置]", ProductName);
                return;
            }
        }
        string basePath = AppContext.BaseDirectory;
        string local = Path.Combine(DesktopUpdate.Home, "local");
        var selection = new DesktopSelection(
            Path.GetFullPath(options.GetValueOrDefault("--state", Path.Combine(local, "worker.sqlite3"))),
            Path.GetFullPath(options.GetValueOrDefault("--adapter-config", Path.Combine(local, "wechat-adapter.json"))));
        string? selectionPath = options.Count == 0 ? Path.Combine(local, "desktop-selection.json") : null;
        string selectionNotice = "";
        if (selectionPath is not null)
        {
            try { selection = DesktopSelection.Read(selectionPath) ?? selection; }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException or JsonException)
            {
                selectionNotice = "无法读取上次选择，已打开默认路径。";
            }
        }
        var reader = new ConnectorReader(Path.Combine(basePath, "SixCountConnector.exe"));
        string adapter = Path.Combine(basePath, "SixCountWeChatAdapter", "SixCountWeChatAdapter.exe");
        while (true)
        {
            using var window = new MainWindow(reader, selection.State, selection.AdapterConfig, adapter, selectionPath, selectionNotice);
            DesktopUpdate.ConfirmStartup(reader, adapter);
            Application.Run(window);
            if (!window.ReopenLogin) break;
            selection = new DesktopSelection(window.SelectedState, window.SelectedConfig);
            selectionNotice = window.NextLoginNotice;
        }
    }
}
