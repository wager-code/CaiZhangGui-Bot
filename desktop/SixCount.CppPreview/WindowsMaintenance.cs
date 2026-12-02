using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Forms;
using Microsoft.Win32;
using Microsoft.VisualBasic.FileIO;

internal static class WindowsMaintenance
{
    internal const string Catalog = @"Software\Microsoft\Windows\CurrentVersion\Uninstall";
    internal const string Installer = "CachedSetup.exe";
    internal const string Maintenance = "Maintain.exe";
    private const string IdPrefix = "CaiZhangGuiRobot-";

    internal static string LocalDirectory(string input)
    {
        if (String.IsNullOrWhiteSpace(input) || !Path.IsPathRooted(input))
            throw new IOException("请选择本机上的绝对文件夹路径。");
        string root = Path.GetFullPath(input.Trim()).TrimEnd(Path.DirectorySeparatorChar);
        if (root.Length < 4 || root.StartsWith(@"\\") || root[1] != ':' || root[2] != '\\')
            throw new IOException("请选择本机磁盘中的文件夹。");
        for (var folder = new DirectoryInfo(root); folder != null; folder = folder.Parent)
            if (folder.Exists && IsLink(folder.FullName))
                throw new IOException("文件夹路径不能经过目录链接。");
        return root;
    }

    private static bool IsLink(string path)
    {
        try { return (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0; }
        catch (FileNotFoundException) { return false; }
        catch (DirectoryNotFoundException) { return false; }
    }

    internal static bool OwnsProgram(string program)
    {
        var owner = Path.Combine(program, Setup.Owner);
        return Directory.Exists(program) && !IsLink(program) && File.Exists(owner) && !IsLink(owner)
            && new FileInfo(owner).Length == BuildInfo.Deployment.Length && File.ReadAllText(owner) == BuildInfo.Deployment;
    }

    internal static string ProgramDirectory(string root) { return Path.Combine(root, "app-" + BuildInfo.Version); }

    internal static void CheckStopped(string exactEntry)
    {
        foreach (var process in Process.GetProcessesByName(Path.GetFileNameWithoutExtension(Setup.Exe)))
        {
            using (process)
            {
                if (exactEntry == null)
                    throw new IOException("请先退出彩掌柜机器人的所有窗口，再清理用户数据。");
                string running;
                try { running = process.MainModule.FileName; }
                catch (System.ComponentModel.Win32Exception) { continue; }
                catch (InvalidOperationException) { continue; }
                if (String.Equals(running, exactEntry, StringComparison.OrdinalIgnoreCase))
                    throw new IOException("此版本正在运行，请先退出客户端。");
            }
        }
    }

    internal static string InstallationId(string root)
    {
        using (var hash = SHA256.Create())
        {
            var digest = hash.ComputeHash(Encoding.UTF8.GetBytes(BuildInfo.Deployment + "\n" + BuildInfo.Version + "\n" + root.ToUpperInvariant()));
            return IdPrefix + BitConverter.ToString(digest, 0, 12).Replace("-", "");
        }
    }

    private static string Quote(string value) { return "\"" + value + "\""; }

    internal static void RegisterCurrentUser(string entry)
    {
        var root = Path.GetDirectoryName(Path.GetDirectoryName(entry));
        using (var catalog = Registry.CurrentUser.CreateSubKey(Catalog))
        using (var payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("robot-maintenance.exe"))
            Register(catalog, root, Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                     Application.ExecutablePath, payload);
    }

    internal static string Register(RegistryKey catalog, string root, string appData, string installer, Stream payload)
    {
        root = LocalDirectory(root);
        var program = ProgramDirectory(root);
        if (!OwnsProgram(program) || !File.Exists(Path.Combine(program, Setup.InstalledFiles)) || payload == null)
            throw new IOException("未找到完整的已安装版本。");
        string id = InstallationId(root);
        var cache = LocalDirectory(Path.Combine(appData, "SixCountRobot", "maintenance", id));
        Directory.CreateDirectory(cache);
        var cachedSetup = Path.Combine(cache, Installer);
        var maintenance = Path.Combine(cache, Maintenance);
        if (!String.Equals(Path.GetFullPath(installer), cachedSetup, StringComparison.OrdinalIgnoreCase))
        {
            using (var source = File.OpenRead(installer))
                WriteCache(cachedSetup, source);
        }
        WriteCache(maintenance, payload);
        using (var item = catalog.CreateSubKey(id))
        {
            item.SetValue("DisplayName", Setup.Product + " " + BuildInfo.Version);
            item.SetValue("DisplayVersion", BuildInfo.Version);
            item.SetValue("DisplayIcon", Path.Combine(program, Setup.Exe));
            item.SetValue("InstallLocation", root);
            item.SetValue("Publisher", Setup.Product);
            item.SetValue("NoModify", 0, RegistryValueKind.DWord);
            item.SetValue("NoRepair", 0, RegistryValueKind.DWord);
            item.SetValue("UninstallString", Quote(maintenance) + " --maintenance " + id);
            item.SetValue("ModifyPath", Quote(maintenance) + " --repair " + id);
        }
        return id;
    }

    private static void WriteCache(string file, Stream contents)
    {
        if (IsLink(file)) throw new IOException("维护文件不能是链接。");
        var temporary = Path.Combine(Path.GetDirectoryName(file), ".cache-" + Guid.NewGuid().ToString("N"));
        try
        {
            using (var output = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write))
                contents.CopyTo(output);
            if (File.Exists(file)) File.Replace(temporary, file, null);
            else File.Move(temporary, file);
        }
        finally { if (File.Exists(temporary)) File.Delete(temporary); }
    }

    private static string Below(string root, string relative)
    {
        if (String.IsNullOrWhiteSpace(relative) || Path.IsPathRooted(relative) || relative.IndexOf(':') >= 0)
            throw new IOException("维护清单包含无效路径。");
        var full = Path.GetFullPath(Path.Combine(root, relative));
        if (!full.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
            throw new IOException("维护清单超出安装目录。");
        for (string current = full; !String.Equals(current, root, StringComparison.OrdinalIgnoreCase); current = Path.GetDirectoryName(current))
            if (IsLink(current)) throw new IOException("维护清单里的目标经过目录链接。");
        return full;
    }

    internal static string UninstallProgram(string root)
    {
        root = LocalDirectory(root);
        var program = ProgramDirectory(root);
        if (!OwnsProgram(program)) throw new IOException("无法确认要卸载的程序目录。");
        CheckStopped(Path.Combine(program, Setup.Exe));
        var manifest = Below(program, Setup.InstalledFiles);
        if (!File.Exists(manifest) || new FileInfo(manifest).Length > 4 * 1024 * 1024)
            throw new IOException("卸载清单缺失或已改变。请先修复程序。");
        var names = File.ReadAllLines(manifest);
        if (names.Length == 0 || names.Length > 30000)
            throw new IOException("卸载清单无效。请先修复程序。");
        foreach (string name in names) Below(program, name);
        var retained = Path.Combine(root, "retained-" + BuildInfo.Version + "-" + Guid.NewGuid().ToString("N").Substring(0, 8));
        Directory.Move(program, retained);
        var directories = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var name in names.Concat(new[] { Setup.Owner, Setup.InstalledFiles }))
        {
            try
            {
                string file = Below(retained, name);
                File.Delete(file);
                for (string parent = Path.GetDirectoryName(file); parent != retained; parent = Path.GetDirectoryName(parent))
                    directories.Add(parent);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
        foreach (var folder in directories.OrderByDescending(entry => entry.Length).Concat(new[] { retained }))
        {
            try
            {
                if (!IsLink(folder) && Directory.Exists(folder) && !Directory.EnumerateFileSystemEntries(folder).Any())
                    Directory.Delete(folder);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
        return Directory.Exists(retained) ? retained : null;
    }

    internal static void RemoveShortcut(string folder, string target)
    {
        var path = Path.Combine(folder, Setup.Product + ".lnk");
        if (!File.Exists(path) || IsLink(path)) return;
        dynamic wsh = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        dynamic link = wsh.CreateShortcut(path);
        if (String.Equals((string)link.TargetPath, target, StringComparison.OrdinalIgnoreCase)) File.Delete(path);
    }

    internal static string UninstallRegistered(RegistryKey catalog, string root, string appData, string id, string[] shortcutFolders)
    {
        root = LocalDirectory(root);
        if (InstallationId(root) != id) throw new IOException("无法确认该安装记录。");
        string retained = UninstallProgram(root);
        catalog.DeleteSubKey(id, throwOnMissingSubKey: false);
        var target = Path.Combine(ProgramDirectory(root), Setup.Exe);
        foreach (var folder in shortcutFolders)
        {
            try { RemoveShortcut(folder, target); }
            catch (Exception) { }
        }
        var cache = LocalDirectory(Path.Combine(appData, "SixCountRobot", "maintenance", id));
        try { File.Delete(Path.Combine(cache, Installer)); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        return retained;
    }

    internal static string DeploymentData(string appData)
    {
        return LocalDirectory(Path.Combine(appData, "SixCountRobot", "deployments", BuildInfo.Deployment));
    }

    internal static bool ConfirmDataCleanup(string appData, string confirmation, Action<string> recycle)
    {
        if (confirmation != "清理") return false;
        CheckStopped(null);
        var data = DeploymentData(appData);
        if (!Directory.Exists(data)) return true;
        var entries = new Stack<string>();
        entries.Push(data);
        while (entries.Count > 0)
        {
            var path = entries.Pop();
            if (IsLink(path)) throw new IOException("本机数据目录含有链接。请人工核对后再清理。");
            if (Directory.Exists(path))
                foreach (var child in Directory.EnumerateFileSystemEntries(path)) entries.Push(child);
        }
        recycle(data);
        return true;
    }
}

internal static class MaintenanceEntry
{
    [STAThread]
    private static int Main(string[] args) { return Run(args); }

    internal static int Run(string[] args)
    {
        Setup.ConfigurePaths();
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var appData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        try
        {
            if (args.Length == 1 && args[0] == "--local-data") return ShowCleanup(appData);
            if (args.Length != 2 || (args[0] != "--repair" && args[0] != "--maintenance")
                || !System.Text.RegularExpressions.Regex.IsMatch(args[1], "^CaiZhangGuiRobot-[0-9A-F]{24}$")) return 2;
            using (var catalog = Registry.CurrentUser.OpenSubKey(WindowsMaintenance.Catalog, writable: true))
            {
                if (catalog == null) return ShowCleanup(appData);
                string stored;
                using (var item = catalog.OpenSubKey(args[1]))
                    stored = item == null ? null : item.GetValue("InstallLocation") as string;
                if (stored == null) return ShowCleanup(appData);
                string root = WindowsMaintenance.LocalDirectory(stored);
                if (WindowsMaintenance.InstallationId(root) != args[1]) return 2;
                return args[0] == "--repair" ? Repair(root, appData, args[1]) : Uninstall(catalog, root, appData, args[1]);
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, Setup.Product, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    private static int Repair(string root, string appData, string id)
    {
        if (MessageBox.Show("修复此版本的程序文件？本机配置和待补传仍会保留。", Setup.Product,
                MessageBoxButtons.OKCancel, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.OK) return 0;
        var installer = Path.Combine(WindowsMaintenance.LocalDirectory(Path.Combine(appData, "SixCountRobot", "maintenance", id)), WindowsMaintenance.Installer);
        if (!File.Exists(installer)) throw new IOException("缺少离线修复包，请重新运行同版本安装器。");
        using (var process = Process.Start(new ProcessStartInfo(installer, "--install \"" + root + "\"") { UseShellExecute = false }))
        {
            process.WaitForExit();
            if (process.ExitCode != 0) throw new IOException("修复未完成。请退出客户端后从同版本安装器重试。");
        }
        MessageBox.Show("修复完成。本机连接配置及待补传仍在原处。", Setup.Product);
        return 0;
    }

    private static int Uninstall(RegistryKey catalog, string root, string appData, string id)
    {
        if (MessageBox.Show("卸载此版本的程序？将保留 DPAPI 连接配置、待补传记录和原图。", Setup.Product,
                MessageBoxButtons.OKCancel, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.OK) return 0;
        var folders = new[] { Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory),
                              Environment.GetFolderPath(Environment.SpecialFolder.Programs) };
        string retained = WindowsMaintenance.UninstallRegistered(catalog, root, appData, id, folders);
        string notice = "程序已卸载，本机数据已保留。";
        if (retained != null) notice += "\n该目录中仍有附加文件或暂时无法删除的文件：\n" + retained;
        MessageBox.Show(notice, Setup.Product);
        return 0;
    }

    private static int ShowCleanup(string appData)
    {
        using (var window = new Form { Text = "清理彩掌柜机器人本机数据", Width = 565, Height = 240,
                                       StartPosition = FormStartPosition.CenterScreen, MinimizeBox = false, MaximizeBox = false })
        {
            var layout = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, Padding = new Padding(15) };
            layout.Controls.Add(new Label { AutoSize = true, MaximumSize = new System.Drawing.Size(500, 0),
                Text = "将此部署的连接配置及待补传原图移入回收站。清理后客户端无法补传这些记录。\n"
                    + WindowsMaintenance.DeploymentData(appData) + "\n\n请输入「清理」确认，或直接取消。" });
            var confirm = new TextBox { Width = 300, AccessibleName = "清理确认文字" };
            var actions = new FlowLayoutPanel { AutoSize = true };
            var submit = new Button { Text = "移入回收站", AutoSize = true, Enabled = false, DialogResult = DialogResult.OK };
            var cancel = new Button { Text = "取消", AutoSize = true, DialogResult = DialogResult.Cancel };
            confirm.TextChanged += delegate { submit.Enabled = confirm.Text == "清理"; };
            layout.Controls.Add(confirm);
            actions.Controls.Add(submit);
            actions.Controls.Add(cancel);
            layout.Controls.Add(actions);
            window.Controls.Add(layout);
            window.CancelButton = cancel;
            if (window.ShowDialog() != DialogResult.OK) return 0;
            WindowsMaintenance.ConfirmDataCleanup(appData, confirm.Text, data =>
                FileSystem.DeleteDirectory(data, UIOption.OnlyErrorDialogs, RecycleOption.SendToRecycleBin, UICancelOption.ThrowException));
        }
        MessageBox.Show("当前部署的本机数据已清理。", Setup.Product);
        return 0;
    }
}
