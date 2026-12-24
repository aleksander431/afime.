Directory.SetCurrentDirectory(Directory.CreateTempSubdirectory().FullName);
using (var old = File.Create("old.log")) old.SetLength(490L << 20);
File.SetLastWriteTimeUtc("old.log", DateTime.UtcNow.AddDays(-1));
using (var current = File.Create("current.log")) current.SetLength(16L << 20);
File.WriteAllText("db.bz", "keep");
JacredLog.Append("current.log", "новая запись");
if (File.Exists("old.log") || File.ReadAllText("db.bz") != "keep" ||
    File.ReadAllText("current.log") != "новая запись" ||
    new FileInfo(Directory.GetFiles(".", "current.log.*.log").Single()).Length != (16L << 20))
    throw new Exception("Log rotation failed");
