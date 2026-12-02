using System.Text.Json;

namespace SixCount.Windows;

internal sealed record DesktopSelection(string State, string AdapterConfig)
{
    public static DesktopSelection? Read(string path)
    {
        FileStream file;
        try { file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete); }
        catch (FileNotFoundException) { return null; }
        catch (DirectoryNotFoundException) { return null; }
        using (file)
        {
            if (file.Length > 64 * 1024) throw new IOException("上次选择的文件过大。");
            var selection = JsonSerializer.Deserialize<DesktopSelection>(file);
            string? state = selection?.State;
            string? config = selection?.AdapterConfig;
            if (state is null || config is null || !Path.IsPathFullyQualified(state) || !Path.IsPathFullyQualified(config))
                throw new IOException("上次选择的文件路径无效。");
            return new DesktopSelection(Path.GetFullPath(state), Path.GetFullPath(config));
        }
    }

    public void Save(string path)
    {
        string directory = Path.GetDirectoryName(path)!;
        Directory.CreateDirectory(directory);
        string temporary = Path.Combine(directory, $".desktop-selection-{Guid.NewGuid():N}.tmp");
        try
        {
            using (var file = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                JsonSerializer.Serialize(file, this);
            File.Move(temporary, path, overwrite: true);
        }
        finally
        {
            try { File.Delete(temporary); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
        }
    }
}
