using System.Diagnostics;
using System.IO.Compression;
using System.Net;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace SixCount.Windows;

internal sealed record DesktopRelease(int Format, string Kind, string Version, long Size, string Sha256);
internal sealed record DesktopCatalog(string? Release, string? Signature);

internal static class DesktopUpdate
{
    private const string Executable = "SixCountDesktop.exe";
    private const string HomeVariable = "SIXCOUNT_DESKTOP_HOME";
    private const string ReadyVariable = "SIXCOUNT_DESKTOP_UPDATE_READY";
    private const string VersionVariable = "SIXCOUNT_DESKTOP_UPDATE_VERSION";
    internal const string Endpoint = "/v1/updates/windows";
    private const long MaxPackage = 512L * 1024 * 1024;
    private static readonly JsonSerializerOptions Json = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    private static readonly Regex Digest = new(@"\A[0-9a-f]{64}\z");
    private static readonly Regex VersionText = new(@"\A(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}\z");
    private static Version Version
    {
        get
        {
            var version = typeof(DesktopUpdate).Assembly.GetName().Version!;
            return new(version.Major, version.Minor, version.Build);
        }
    }

    internal static string CurrentVersion => Version.ToString(3);
    internal static string Home => Environment.GetEnvironmentVariable(HomeVariable) ?? AppContext.BaseDirectory;
    internal static bool VerifyingStartup => Environment.GetEnvironmentVariable(ReadyVariable) is not null;
    private static string Store => Path.Combine(Home, "local", "updates");
    private static string Note => Path.Combine(Store, "status.txt");
    internal static string Notice => File.Exists(Note) ? File.ReadAllText(Note) : "";

    internal static async Task<DesktopRelease?> CheckAsync(DesktopSession session)
    {
        using var response = await session.UpdateGetAsync(Endpoint);
        if (response.StatusCode == HttpStatusCode.NotFound) throw new InvalidOperationException("服务器尚未启用客户端版本发布。");
        response.EnsureSuccessStatusCode();
        var catalog = await response.Content.ReadFromJsonAsync<DesktopCatalog>(Json)
            ?? throw new InvalidDataException("更新服务返回空响应。");
        if (catalog.Release is null && catalog.Signature is null) return null;
        if (catalog.Release is not { Length: > 0 and <= 5500 } || catalog.Signature is not { Length: > 0 and <= 1400 })
            throw new InvalidDataException("更新服务返回了无效签名。");
        var keyPath = Path.Combine(Home, "local", "update-public.pem");
        if (!File.Exists(keyPath)) throw new InvalidOperationException("请先安装管理员提供的更新公钥。");
        using var rsa = RSA.Create();
        rsa.ImportFromPem(File.ReadAllText(keyPath));
        var raw = Convert.FromBase64String(catalog.Release);
        var signature = Convert.FromBase64String(catalog.Signature);
        if (rsa.KeySize < 2048 || !rsa.VerifyData(raw, signature, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1))
            throw new InvalidDataException("更新包签名未通过校验。");
        var release = JsonSerializer.Deserialize<DesktopRelease>(raw, Json);
        if (!Valid(release)) throw new InvalidDataException("更新清单无效。");
        return System.Version.Parse(release!.Version) > Version ? release : null;
    }

    private static bool Valid(DesktopRelease? release) => release is { Format: 1, Kind: "windows", Size: > 0 and <= MaxPackage }
        && release.Version is not null && VersionText.IsMatch(release.Version)
        && release.Sha256 is not null && Digest.IsMatch(release.Sha256);

    internal static async Task StageAsync(DesktopSession session, DesktopRelease release, CancellationToken cancellation)
    {
        string versions = Path.Combine(Store, "versions");
        Directory.CreateDirectory(versions);
        string scratch = Path.Combine(Store, $"download-{Guid.NewGuid():N}");
        Directory.CreateDirectory(scratch);
        try
        {
            string archive = Path.Combine(scratch, "package.zip");
            using var response = await session.UpdateGetAsync($"{Endpoint}/{release.Sha256}.zip", download: true, cancellation);
            response.EnsureSuccessStatusCode();
            if (response.Content.Headers.ContentLength != release.Size) throw new InvalidDataException("下载大小与签名清单不符。");
            using var digest = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            using (var file = new FileStream(archive, FileMode.CreateNew, FileAccess.Write, FileShare.None, 65536, useAsync: true))
            using (var source = await response.Content.ReadAsStreamAsync(cancellation))
            {
                var buffer = new byte[65536];
                long received = 0;
                int read;
                while ((read = await source.ReadAsync(buffer, cancellation)) > 0)
                {
                    received += read;
                    if (received > release.Size) throw new InvalidDataException("下载大小超过签名清单。");
                    digest.AppendData(buffer, 0, read);
                    await file.WriteAsync(buffer.AsMemory(0, read), cancellation);
                }
                if (received != release.Size || !Convert.ToHexString(digest.GetHashAndReset()).Equals(release.Sha256, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("更新包内容未通过校验。");
            }
            string program = Path.Combine(scratch, "program");
            await Task.Run(() => Expand(archive, program), cancellation);
            cancellation.ThrowIfCancellationRequested();
            string version = Path.Combine(versions, release.Sha256);
            if (!Directory.Exists(version)) Directory.Move(program, version);
        }
        finally
        {
            try { Directory.Delete(scratch, recursive: true); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
        }
    }

    private static void Expand(string archive, string program)
    {
        using (var zip = ZipFile.OpenRead(archive))
        {
            if (zip.Entries.Count > 30000 || zip.Entries.Sum(entry => entry.Length) > 2L * 1024 * 1024 * 1024
                || zip.Entries.Any(entry => entry.FullName.Split('/', '\\').Any(part =>
                    part.Equals("local", StringComparison.OrdinalIgnoreCase) || part.Contains(':'))))
                throw new InvalidDataException("更新包包含无效文件或数据目录。");
            zip.ExtractToDirectory(program);
        }
        foreach (string relative in new[] { Executable, "SixCountDesktop.dll", "SixCountConnector.exe",
                     Path.Combine("SixCountWeChatAdapter", "SixCountWeChatAdapter.exe") })
            if (!File.Exists(Path.Combine(program, relative))) throw new InvalidDataException("更新包缺少运行组件。");
    }

    internal static void Request(DesktopRelease release)
    {
        if (Environment.GetEnvironmentVariable(HomeVariable) is null)
            throw new InvalidOperationException("请从客户端的主程序入口启动后再更新。");
        Save(Path.Combine(Store, "pending.json"), JsonSerializer.Serialize(release, Json));
    }

    private static void Save(string path, string content)
    {
        string temp = path + $"-{Guid.NewGuid():N}.tmp";
        try
        {
            File.WriteAllText(temp, content);
            File.Move(temp, path, overwrite: true);
        }
        finally { File.Delete(temp); }
    }

    private static DesktopRelease? Read(string path)
    {
        if (!File.Exists(path)) return null;
        try
        {
            using var input = File.OpenRead(path);
            if (input.Length > 4096) return null;
            var release = JsonSerializer.Deserialize<DesktopRelease>(input, Json);
            return Valid(release) ? release : null;
        }
        catch (JsonException) { return null; }
    }

    internal static bool Launch(string[] args)
    {
        if (Environment.GetEnvironmentVariable(HomeVariable) is not null
            || !string.Equals(Path.GetFileName(Environment.ProcessPath), Executable, StringComparison.OrdinalIgnoreCase)) return false;
        Directory.CreateDirectory(Store);
        using var lease = new FileStream(Path.Combine(Store, "launcher.lock"), FileMode.OpenOrCreate, FileAccess.Write, FileShare.None);
        string activePath = Path.Combine(Store, "active.json");
        string pendingPath = Path.Combine(Store, "pending.json");
        DesktopRelease? active = Read(activePath);
        while (true)
        {
            DesktopRelease? pending = Read(pendingPath);
            File.Delete(pendingPath);
            bool switching = pending is not null && (active is null || System.Version.Parse(pending.Version) > System.Version.Parse(active.Version));
            using var running = switching ? TryVersion(pending!, args, activePath, active) : null;
            if (running is not null)
            {
                active = pending;
                running.WaitForExit();
            }
            else
            {
                using var current = Start(active, args);
                current.WaitForExit();
            }
            if (!File.Exists(pendingPath)) return true;
        }
    }

    private static Process? TryVersion(DesktopRelease release, string[] args, string activePath, DesktopRelease? previous)
    {
        string signal = Path.Combine(Store, $"start-{Guid.NewGuid():N}");
        Process? child = null;
        bool switched = false;
        try
        {
            child = Start(release, args, signal);
            var timer = Stopwatch.StartNew();
            while (!child.HasExited && timer.Elapsed < TimeSpan.FromSeconds(24))
            {
                if (File.Exists(signal))
                {
                    Save(Note, $"已升级到 {release.Version}。");
                    Save(activePath, JsonSerializer.Serialize(release, Json));
                    switched = true;
                    Save(signal + ".ok", "1");
                    var ready = child;
                    child = null;
                    return ready;
                }
                Thread.Sleep(100);
            }
        }
        catch (Exception error) when (MainWindow.IsReadError(error) || error is UnauthorizedAccessException) { }
        finally
        {
            if (child is not null)
            {
                if (!child.HasExited) child.Kill();
                child.WaitForExit();
                child.Dispose();
            }
            File.Delete(signal);
        }
        if (switched)
        {
            if (previous is null) File.Delete(activePath);
            else Save(activePath, JsonSerializer.Serialize(previous, Json));
        }
        Save(Note, $"版本 {release.Version} 启动检查失败，已恢复原版本。");
        return null;
    }

    private static Process Start(DesktopRelease? release, string[] args, string? signal = null)
    {
        string program = release is null ? Home : Path.Combine(Store, "versions", release.Sha256);
        var options = new ProcessStartInfo(Path.Combine(program, Executable))
        {
            WorkingDirectory = Environment.CurrentDirectory, UseShellExecute = false,
        };
        foreach (string arg in args) options.ArgumentList.Add(arg);
        options.Environment[HomeVariable] = Home;
        if (signal is not null)
        {
            options.Environment[ReadyVariable] = signal;
            options.Environment[VersionVariable] = release!.Version;
        }
        return Process.Start(options) ?? throw new IOException("无法启动 Windows 客户端。");
    }

    internal static void ConfirmStartup(ConnectorReader reader, string adapter)
    {
        string? signal = Environment.GetEnvironmentVariable(ReadyVariable);
        if (signal is null) return;
        if (Environment.GetEnvironmentVariable(VersionVariable) != CurrentVersion)
            throw new InvalidDataException("实际客户端版本与发布版本不符。");
        Task.Run(() => reader.InspectAsync(signal + ".sqlite3", null, "all", "", false, null)).GetAwaiter().GetResult();
        var options = new ProcessStartInfo(adapter) { UseShellExecute = false, CreateNoWindow = true };
        options.ArgumentList.Add("--help");
        using var check = Process.Start(options) ?? throw new IOException("适配器启动检查失败。");
        if (!check.WaitForExit(6000)) { check.Kill(); throw new IOException("适配器启动检查超时。"); }
        if (check.ExitCode != 0) throw new IOException("适配器启动检查失败。");
        File.WriteAllText(signal, "ready");
        var timer = Stopwatch.StartNew();
        string ack = signal + ".ok";
        while (!File.Exists(ack))
        {
            if (timer.Elapsed > TimeSpan.FromSeconds(24)) throw new IOException("升级启动确认超时。");
            Thread.Sleep(80);
        }
        File.Delete(ack);
        Environment.SetEnvironmentVariable(ReadyVariable, null);
        Environment.SetEnvironmentVariable(VersionVariable, null);
    }
}
