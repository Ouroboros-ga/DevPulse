using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace RadarTray
{
    enum Health { Idle, Starting, Live, Late, Stopping, Stopped, Error }

    sealed class Status
    {
        public Health Health;
        public string Label, Session, Detail;
        public int Pid;
        public long Tick;
        public bool Hotkey, Guard, CanStart, CanStop;
        public DateTime Sample, Start;
        public double? Cpu, Memory;

        public bool Active { get { return Health == Health.Live || Health == Health.Late; } }
        public string Duration
        {
            get
            {
                if (Start == default(DateTime) || Sample < Start) return "--:--:--";
                var span = Sample - Start;
                return string.Format("{0:00}:{1:00}:{2:00}", (int)span.TotalHours, span.Minutes, span.Seconds);
            }
        }

        public Status Set(Health health, string label, string detail)
        {
            Health = health;
            Label = label;
            Detail = detail;
            return this;
        }
    }

    sealed class Recording
    {
        readonly string root, data;
        readonly JavaScriptSerializer json = new JavaScriptSerializer();
        const FileShare Shared = FileShare.ReadWrite | FileShare.Delete;

        public Recording(string folder, string storage = null)
        {
            root = Path.GetFullPath(folder);
            data = Path.Combine(Path.GetFullPath(storage ?? root), "data");
        }

        // The recorder replaces heartbeat.json atomically. A reader must allow deletes.
        static string Read(string path)
        {
            using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, Shared))
            using (var reader = new StreamReader(stream))
            {
                if (stream.Length > 16384) throw new InvalidDataException();
                return reader.ReadToEnd();
            }
        }

        string Current()
        {
            string pointer = Path.Combine(data, "active_session.txt");
            if (!File.Exists(pointer)) return null;
            string path = Path.GetFullPath(Read(pointer).Trim()).TrimEnd('\\');
            if (!string.Equals(Path.GetDirectoryName(path), data, StringComparison.OrdinalIgnoreCase)
                || (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
                throw new InvalidDataException("会话目录不在本机数据目录内");
            return path;
        }

        bool Locked(string name)
        {
            string path = Path.Combine(data, name + ".lock");
            if (!File.Exists(path)) return false;
            try { using (File.Open(path, FileMode.Open, FileAccess.Read, Shared)) return false; }
            catch (IOException e) { if ((e.HResult & 65535) == 32) return true; throw; }
        }

        class Beat
        {
            public string state { get; set; }
            public string ts { get; set; }
            public string started_at { get; set; }
            public int pid { get; set; }
            public int recorder { get; set; }
            public long tick { get; set; }
            public bool hotkey { get; set; }
            public double? cpu_pct { get; set; }
            public double? working_set_mb { get; set; }
        }

        static DateTime Time(string value)
        {
            return DateTimeOffset.Parse(value, CultureInfo.InvariantCulture).UtcDateTime;
        }

        bool Guard(string dir, int pid, DateTime now)
        {
            try
            {
                var guard = json.Deserialize<Beat>(Read(Path.Combine(dir, "supervisor.json")));
                double age = (now - Time(guard.ts)).TotalSeconds;
                return guard.recorder == pid && age >= -1 && age <= 5;
            }
            catch (Exception) { return false; }
        }

        public Status Poll(bool details)
        {
            var s = new Status();
            try
            {
                bool recording = Locked("record");
                bool supervisor = Locked("supervisor");
                s.CanStart = !recording && !supervisor;
                s.Session = Current();
                if (s.Session == null)
                    return s.CanStart ? s.Set(Health.Idle, "未开始采集", "暂无会话")
                                      : s.Set(Health.Starting, "正在启动", "等待首次采样");
                string path = Path.Combine(s.Session, "heartbeat.json");
                if (!File.Exists(path) && recording)
                    return s.Set(Health.Starting, "等待心跳", "尚未收到采样");
                Beat beat = json.Deserialize<Beat>(Read(path));
                s.Pid = beat.pid;
                s.Tick = beat.tick;
                s.Sample = Time(beat.ts);
                s.Hotkey = beat.hotkey;
                s.Cpu = beat.cpu_pct;
                s.Memory = beat.working_set_mb;
                if (details)
                {
                    var meta = json.Deserialize<Beat>(Read(Path.Combine(s.Session, "meta.json")));
                    s.Start = Time(meta.started_at);
                }
                var now = DateTime.UtcNow;
                string last = "最后采样  " + s.Sample.ToLocalTime().ToString(
                    s.Sample.ToLocalTime().Date == DateTime.Today ? "HH:mm:ss" : "MM/dd HH:mm:ss");
                if (beat.state == "stopped") return s.Set(Health.Stopped, "已停止", last);
                if (beat.state != "running" || s.Pid <= 0 || s.Tick <= 0) throw new InvalidDataException();
                if (!recording) return s.Set(Health.Error, supervisor ? "等待恢复" : "采集已中断", last);
                if (File.Exists(Path.Combine(s.Session, "stop.signal")))
                    return s.Set(Health.Stopping, "正在停止", last);
                s.CanStop = true;
                s.Guard = supervisor && Guard(s.Session, s.Pid, now);
                double age = (now - s.Sample).TotalSeconds;
                if (age < -1 || age > 10) return s.Set(Health.Error, "心跳异常", last);
                if (age >= 4) return s.Set(Health.Late, "采样延迟", last);
                return s.Set(Health.Live, "采集中", last);
            }
            catch (Exception)
            {
                return s.Set(Health.Error, "状态未知", "无法读取采集状态");
            }
        }

        public void Stop(string session)
        {
            var s = Poll(false);
            if (session == null || s.Session != session || !s.CanStop)
                throw new InvalidOperationException("会话已变化，请重新确认。");
            using (File.Open(Path.Combine(session, "stop.signal"), FileMode.CreateNew, FileAccess.Write)) { }
        }

        public void Run(string command, string session)
        {
            string exe = Path.Combine(root, "radar.exe");
            if (!File.Exists(exe)) exe = Path.Combine(root, @"target\release\radar.exe");
            string args;
            if (command == "start")
            {
                if (!Poll(false).CanStart) throw new InvalidOperationException("已有采集器或守护进程。");
                exe = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
                args = "-NoProfile -NonInteractive -File \"" + Path.Combine(root, @"scripts\start-background.ps1") + "\" -NoTray";
                if (!string.Equals(root, Path.GetDirectoryName(data), StringComparison.OrdinalIgnoreCase))
                    args += " -StorageRoot \"" + Path.GetDirectoryName(data) + "\"";
            }
            else
            {
                if (session == null || (command != "mark" && command != "report"))
                    throw new ArgumentException();
                if (command == "mark")
                {
                    var s = Poll(false);
                    if (!s.Active || s.Session != session) throw new InvalidOperationException("会话已变化，未打点。");
                }
                args = command + " --session \"" + session + "\"";
            }
            var info = new ProcessStartInfo(exe, args) {
                WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true
            };
            using (var child = Process.Start(info))
            {
                child.WaitForExit();
                if (child.ExitCode != 0)
                    throw new InvalidOperationException("操作失败，请检查采集目录和日志。");
            }
        }

        class Row
        {
            public string ts { get; set; }
            public Measurements metrics { get; set; }
        }
        class Measurements { public double? cpu_total_pct { get; set; } }

        // Read a bounded tail on open, then only newly completed rows. Keep gaps as gaps.
        string chartSession;
        long offset;
        readonly Queue<Row> rows = new Queue<Row>();

        public double?[] History(Status status)
        {
            var points = new double?[60];
            if (status.Session == null || status.Tick == 0) return points;
            try
            {
                using (var stream = new FileStream(Path.Combine(status.Session, "metrics.jsonl"),
                    FileMode.Open, FileAccess.Read, Shared))
                {
                    const int limit = 192 * 1024;
                    if (chartSession != status.Session || offset > stream.Length || stream.Length - offset > limit)
                    {
                        rows.Clear();
                        chartSession = status.Session;
                        offset = Math.Max(0, stream.Length - limit);
                    }
                    stream.Position = offset;
                    var bytes = new byte[Math.Min(limit, stream.Length - offset)];
                    int n = stream.Read(bytes, 0, bytes.Length);
                    int start = 0;
                    for (int i = 0; i < n; i++)
                    {
                        if (bytes[i] != 10) continue;
                        try
                        {
                            Row r = json.Deserialize<Row>(Encoding.UTF8.GetString(bytes, start, i - start));
                            if (r != null && r.metrics != null && r.ts != null)
                            {
                                rows.Enqueue(r);
                                if (rows.Count > 64) rows.Dequeue();
                            }
                        }
                        catch (ArgumentException) { /* tail may start mid-row */ }
                        catch (InvalidOperationException) { }
                        start = i + 1;
                    }
                    offset += start;
                }
                foreach (var row in rows)
                {
                    int age = (int)Math.Round((status.Sample - Time(row.ts)).TotalSeconds);
                    if (age >= 0 && age < 60) points[59 - age] = row.metrics.cpu_total_pct;
                }
            }
            catch (Exception) { /* A rotating journal must not hide the recorder status. */ }
            return points;
        }
    }
}
