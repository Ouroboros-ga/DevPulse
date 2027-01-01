using System;
using System.IO;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;

class Row {
    public int Pid, Cpu, Mem, Port;
    public long Birth;
    public string Name, Tree, Evidence;
    public string Key { get { return Pid + "/" + Birth; } }
    public string Text {
        get { return String.Format("{0,-7} {1,-14} {2,6:F1}%  {3,6} MiB   :{4,-6} {5}   {6}",
            Pid, Name, Cpu/10.0, Mem, Port, Evidence, PathLabel); }
    }
    string PathLabel { get { return Tree.Length > 38 ? Tree.Substring(0,14)+"…"+Tree.Substring(Tree.Length-18) : Tree; } }
    public override string ToString() { return Text; }
}

class Model {
    public List<Row> Rows = new List<Row>();
    public HashSet<string> Fold = new HashSet<string>();
    public int Tick = -1;
    public bool Memory, Done, Pause;
    public string Selected, Notice, Query = "";
    StreamReader source;
    string next;
    static readonly Regex Secret = new Regex(@"(?i)(token|password|secret|api[_-]?key|bearer|://[^/]*@|[?])");
    static string Safe(string value) { return Secret.IsMatch(value) ? "[已过滤]" : value; }

    public Model(string[] args) {
        source = File.OpenText(args.Length == 0 ?
            Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"demo.tsv") : args[0]);
        if(source.ReadLine()!="tick\tpid\tcreated\tname\tcpu10\tmib\tport\ttree\tevidence")
            throw new InvalidDataException();
        next = source.ReadLine();
        Advance();
    }
    public void Advance() {
        if(Done) return;
        Tick++;
        var frame = new List<Row>();
        var ids = new HashSet<int>();
        while(next!=null && next.StartsWith(Tick+"\t",StringComparison.Ordinal)) {
            var a = next.Split('\t');
            var r = new Row {Pid=int.Parse(a[1]), Birth=long.Parse(a[2]), Name=Safe(a[3]),
                Cpu=int.Parse(a[4]), Mem=int.Parse(a[5]), Port=int.Parse(a[6]), Tree=Safe(a[7]), Evidence=Safe(a[8])};
            if(a.Length!=9 || r.Birth<=0 || !ids.Add(r.Pid)) throw new InvalidDataException();
            frame.Add(r);
            next = source.ReadLine();
        }
        if(frame.Count==0) throw new InvalidDataException();
        Rows = frame;
        Done = next==null;
        if(Done) source.Dispose();
        if(Selected!=null && !Rows.Any(x=>x.Key==Selected)) {
            Notice = "原实例已离开回放  "+Selected+"    请重新选择，不能据此确认进程退出";
            Selected = null;
        }
    }
    public List<object> View() {
        string q=Query.Trim();
        Uri url;
        if(Uri.TryCreate(q,UriKind.Absolute,out url) && url.IsLoopback && url.Port>0) q=":"+url.Port;
        var result = new List<object>();
        var groups = Rows.Where(r=>q=="" || (r.Name+" "+r.Pid+" :"+r.Port+" "+r.Tree+" "+r.Evidence)
            .IndexOf(q,StringComparison.OrdinalIgnoreCase)>=0).GroupBy(r=>r.Name).OrderBy(g=>g.Key,StringComparer.Ordinal);
        foreach(var g in groups) {
            result.Add((Fold.Contains(g.Key) ? "+  " : "−  ") + g.Key + "   ·   " + g.Count());
            if(!Fold.Contains(g.Key)) result.AddRange(g.OrderByDescending(r=>Memory?r.Mem:r.Cpu).ThenBy(r=>r.Pid));
        }
        return result;
    }
    public static string Id(object item) {
        if(item==null) return null;
        return item is Row ? ((Row)item).Key : item.ToString().Split(' ')[2];
    }
    public void Pick(object item) {
        if(item is Row) { Selected=Id(item); Notice=null; }
        else if(!Fold.Add(Id(item))) Fold.Remove(Id(item));
    }
    public string Details {
        get {
            var r=Rows.FirstOrDefault(x=>x.Key==Selected);
            return r==null ? Notice ?? "点选实例核对创建时间与目录。点击组名折叠或展开，工作树仅为回放线索。" :
                r.Name+"    PID "+r.Pid+"    创建 FILETIME "+r.Birth+"    127.0.0.1:"+r.Port+"    "+r.Evidence+
                "\r\n"+r.Tree;
        }
    }
    public string Status(List<object> items) {
        return "第 "+Tick+" 秒    "+items.OfType<Row>().Count()+" / "+Rows.Count+" 行    "+
            (Memory?"内存":"CPU")+" 组内降序    "+(Done?"回放结束":Pause?"已暂停":"每秒更新")+
            (items.Count==0?"    没有匹配，请清空搜索":"");
    }
}

class Key {
    [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr h,int id,uint mod,uint vk);
    [DllImport("user32.dll")] public static extern bool UnregisterHotKey(IntPtr h,int id);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    public static bool Register(IntPtr h) { return RegisterHotKey(h,13,0x4007,0x4A); }
    public const string Label="Ctrl + Alt + Shift + J";
    public const string Conflict="热键冲突或不可用 · 关闭即退出";
}
