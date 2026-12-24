using System;
using System.IO;
using System.Linq;
using System.Text;

// Shared by JacRed's FileDB and per-tracker text writers.
internal static class JacredLog
{
    const long Limit = 500L * 1024 * 1024;
    const long Segment = 16L * 1024 * 1024;
    static readonly object Gate = new();
    static long used = -1;

    public static void Append(string path, string line)
    {
        lock (Gate)
        {
            var file = new FileInfo(path);
            long bytes = Encoding.UTF8.GetByteCount(line);
            if (bytes > Segment) return;
            if (used < 0 || used + bytes > Limit)
            {
                var logs = file.Directory.EnumerateFiles("*.log", SearchOption.TopDirectoryOnly)
                    .Where(f => f.LinkTarget == null)
                    .OrderBy(f => f.LastWriteTimeUtc).ToArray();
                used = logs.Sum(f => f.Length);
                foreach (var old in logs)
                {
                    if (used + bytes <= Limit) break;
                    var size = old.Length;
                    old.Delete();
                    used -= size;
                }
            }
            if (file.Exists && file.Length + bytes > Segment && file.LinkTarget == null)
            {
                File.Move(path, path + "." + Guid.NewGuid().ToString("N") + ".log");
            }
            File.AppendAllText(path, line);
            used += bytes;
        }
    }
}
