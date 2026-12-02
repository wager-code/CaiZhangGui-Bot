using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

internal static class Setup
{
    public const string Product = "彩掌柜机器人";
    public const string Exe = "SixCountCppPreview.exe";
    internal const string Owner = ".sixcount-robot-install";
    internal const string InstalledFiles = ".sixcount-robot-files";

    [STAThread]
    private static int Main(string[] args)
    {
        ConfigurePaths();
        if (!Environment.Is64BitOperatingSystem) return 2;
        if (args.Length == 2 && args[0] == "--install")
        {
            try { Install(args[1], delegate { }); return 0; }
            catch (Exception e) { Console.Error.WriteLine(e.Message); return 1; }
        }
        if (args.Length == 1 && args[0] == "--local-data")
            return MaintenanceEntry.Run(args);
        if (args.Length != 0) return 2;
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new SetupWindow());
        return 0;
    }

    internal static void ConfigurePaths()
    {
        AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
        AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
    }

    public static string Install(string destination, Action<int> progress)
    {
        using (var gate = new Mutex(false, @"Local\CaiZhangGuiRobotInstall"))
        {
            try
            {
                if (!gate.WaitOne(0)) throw new IOException("已有安装任务，请在完成后重试。");
            }
            catch (AbandonedMutexException) { }
            try { return InstallProgram(destination, progress); }
            finally { gate.ReleaseMutex(); }
        }
    }

    private static string InstallProgram(string destination, Action<int> progress)
    {
        string root = WindowsMaintenance.LocalDirectory(destination);
        Directory.CreateDirectory(root);
        string program = Path.Combine(root, "app-" + BuildInfo.Version);
        if (Directory.Exists(program))
        {
            if (!WindowsMaintenance.OwnsProgram(program))
                throw new IOException("目标中已有其他文件。请选择另一个安装目录。");
            WindowsMaintenance.CheckStopped(Path.Combine(program, Exe));
        }

        string stage = Path.Combine(root, ".setup-" + Guid.NewGuid().ToString("N").Substring(0, 12));
        string backup = stage + "-previous";
        Directory.CreateDirectory(stage);
        try
        {
            var installedFiles = new List<string>();
            using (Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("robot-program.zip"))
            using (var sha = SHA256.Create())
            {
                if (payload == null || !String.Equals(Hex(sha.ComputeHash(payload)), BuildInfo.Sha256, StringComparison.Ordinal))
                    throw new InvalidDataException("安装包内容校验失败，请重新下载。");
                payload.Position = 0;
                using (var zip = new ZipArchive(payload, ZipArchiveMode.Read, true))
                {
                    int done = 0;
                    foreach (var entry in zip.Entries)
                    {
                        string relative = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                        string file = Path.GetFullPath(Path.Combine(stage, relative));
                        if (!file.StartsWith(stage + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("安装包路径不符合要求。");
                        if (entry.Name.Length == 0)
                            Directory.CreateDirectory(file);
                        else
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(file));
                            using (var input = entry.Open())
                            using (var output = new FileStream(file, FileMode.CreateNew, FileAccess.Write))
                                input.CopyTo(output);
                            installedFiles.Add(relative);
                        }
                        if (++done % 45 == 0) progress(10 + 75 * done / zip.Entries.Count);
                    }
                }
            }
            if (!File.Exists(Path.Combine(stage, Exe)) || !File.Exists(Path.Combine(stage, "portable-deployment.json")))
                throw new InvalidDataException("安装包缺少程序入口或部署标识。");
            File.WriteAllText(Path.Combine(stage, Owner), BuildInfo.Deployment);
            File.WriteAllLines(Path.Combine(stage, InstalledFiles), installedFiles);
            if (Directory.Exists(program)) Directory.Move(program, backup);
            try { Directory.Move(stage, program); }
            catch
            {
                if (Directory.Exists(backup)) Directory.Move(backup, program);
                throw;
            }
        }
        finally
        {
            if (Directory.Exists(stage))
            {
                try { Directory.Delete(stage, true); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
        progress(90);
        return Path.Combine(program, Exe);
    }

    public static void MakeShortcut(string folder, string target)
    {
        if (folder == null) return;
        Directory.CreateDirectory(folder);
        var final = Path.Combine(folder, Product + ".lnk");
        var path = Path.Combine(folder, ".robot-setup-" + Guid.NewGuid().ToString("N") + ".lnk");
        dynamic wsh = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        try
        {
            if (File.Exists(final))
            {
                dynamic existing = wsh.CreateShortcut(final);
                string previous = existing.TargetPath;
                if (!String.Equals(Path.GetFileName(previous), Exe, StringComparison.OrdinalIgnoreCase) ||
                    !File.Exists(Path.Combine(Path.GetDirectoryName(previous), Owner)))
                    throw new IOException("已存在同名快捷方式。");
            }
            dynamic link = wsh.CreateShortcut(path);
            link.TargetPath = target;
            link.WorkingDirectory = Path.GetDirectoryName(target);
            link.IconLocation = target + ",0";
            link.Description = Product;
            link.Save();
            if (File.Exists(final)) File.Replace(path, final, null);
            else File.Move(path, final);
        }
        finally { if (File.Exists(path)) File.Delete(path); }
    }

    private static string Hex(byte[] bytes) { return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant(); }
}

internal sealed class SetupWindow : Form
{
    private readonly TextBox location = new TextBox();
    private readonly CheckBox desktop = new CheckBox { Text = "创建桌面快捷方式", AutoSize = true, Checked = true };
    private readonly CheckBox menu = new CheckBox { Text = "创建开始菜单快捷方式", AutoSize = true, Checked = true };
    private readonly Button browse = new Button { Text = "浏览…", AutoSize = true };
    private readonly Button primary = new Button { Text = "安装", AutoSize = true };
    private readonly Button close = new Button { Text = "取消", AutoSize = true };
    private readonly ProgressBar progress = new ProgressBar { Dock = DockStyle.Fill };
    private readonly Label status = new Label { AutoSize = true, MaximumSize = new Size(450, 0) };
    private string installed;
    private bool running;

    public SetupWindow()
    {
        Text = Setup.Product + " 安装向导";
        Font = new Font("Microsoft YaHei UI", 10);
        AutoScaleMode = AutoScaleMode.Dpi;
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        ClientSize = new Size(530, 304);
        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, Padding = new Padding(20), AutoSize = true };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        var heading = new Label { Text = Setup.Product, AutoSize = true, Font = new Font(Font.FontFamily, 22, FontStyle.Bold), ForeColor = Color.FromArgb(17, 42, 77) };
        layout.Controls.Add(heading);
        layout.Controls.Add(new Label { Text = "Windows x64  ·  " + BuildInfo.Version, AutoSize = true, Margin = new Padding(3, 1, 3, 12) });
        layout.Controls.Add(new Label { Text = "安装目录", AutoSize = true });
        var pathRow = new TableLayoutPanel { ColumnCount = 2, AutoSize = true, Dock = DockStyle.Fill, Margin = new Padding(0, 0, 0, 7) };
        pathRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        pathRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        location.AccessibleName = "安装目录";
        location.Text = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "CaiZhangGuiRobot");
        location.Dock = DockStyle.Fill;
        pathRow.Controls.Add(location, 0, 0);
        pathRow.Controls.Add(browse, 1, 0);
        layout.Controls.Add(pathRow);
        layout.Controls.Add(desktop);
        layout.Controls.Add(menu);
        layout.Controls.Add(progress);
        layout.Controls.Add(status);
        var actions = new FlowLayoutPanel { AutoSize = true, Dock = DockStyle.Fill, FlowDirection = FlowDirection.RightToLeft };
        actions.Controls.Add(close);
        actions.Controls.Add(primary);
        layout.Controls.Add(actions);
        Controls.Add(layout);
        AcceptButton = primary;
        CancelButton = close;
        browse.Click += PickLocation;
        primary.Click += InstallOrStart;
        close.Click += delegate { Close(); };
        FormClosing += delegate(object sender, FormClosingEventArgs e) { if (running) e.Cancel = true; };
        status.Text = "安装使用当前 Windows 用户。连接设置与待补传保存在用户数据目录。";
    }

    private void PickLocation(object sender, EventArgs e)
    {
        using (var dialog = new FolderBrowserDialog { Description = "选择彩掌柜机器人安装目录", SelectedPath = location.Text, ShowNewFolderButton = true })
            if (dialog.ShowDialog(this) == DialogResult.OK) location.Text = dialog.SelectedPath;
    }

    private async void InstallOrStart(object sender, EventArgs e)
    {
        if (installed != null)
        {
            try
            {
                Process.Start(new ProcessStartInfo(installed) { WorkingDirectory = Path.GetDirectoryName(installed) });
                Close();
            }
            catch (System.ComponentModel.Win32Exception) { status.Text = "启动失败。程序路径可在所选安装目录查看。"; }
            return;
        }
        running = true;
        location.Enabled = browse.Enabled = desktop.Enabled = menu.Enabled = primary.Enabled = close.Enabled = false;
        status.Text = "正在验证和解包…";
        string root = location.Text;
        string desk = desktop.Checked ? Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory) : null;
        string start = menu.Checked ? Environment.GetFolderPath(Environment.SpecialFolder.Programs) : null;
        IProgress<int> report = new Progress<int>(value => progress.Value = value);
        try
        {
            installed = await Task.Run(() => Setup.Install(root, report.Report));
            bool shortcutWarning = false;
            foreach (string shortcut in new[] { desk, start })
            {
                try { Setup.MakeShortcut(shortcut, installed); }
                catch (Exception) { shortcutWarning = true; }
            }
            bool registrationWarning = false;
            try
            {
                await Task.Run(() => WindowsMaintenance.RegisterCurrentUser(installed));
            }
            catch (Exception) { registrationWarning = true; }
            progress.Value = 100;
            status.Text = "安装完成。" + (registrationWarning ? "Windows 修复和卸载入口未登记。可重新运行安装器。" : "") +
                          (shortcutWarning ? "部分所选快捷方式创建失败。" : "");
            primary.Text = "打开客户端";
            close.Text = "关闭";
        }
        catch (Exception error)
        {
            progress.Value = 0;
            status.Text = (error is InvalidDataException || error is IOException) ? error.Message : "安装失败，请检查磁盘和目录权限。";
            location.Enabled = browse.Enabled = desktop.Enabled = menu.Enabled = true;
            primary.Text = "重试";
        }
        finally { running = false; primary.Enabled = close.Enabled = true; }
    }
}
