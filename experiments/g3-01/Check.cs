using System;
using System.IO;
using System.Diagnostics;
using System.Windows.Automation;
using System.Text;
using System.Threading;
using System.Linq;
using System.Runtime.InteropServices;
using System.Collections.Generic;
using A=System.Windows.Automation.AutomationElement;

class Check {
    [DllImport("user32.dll")] static extern IntPtr GetThreadDesktop(int tid);
    [DllImport("kernel32.dll")] static extern int GetCurrentThreadId();
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern bool GetUserObjectInformation(IntPtr h,int index,StringBuilder s,int len,out int need);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsWindow(IntPtr h);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h,int msg,IntPtr wp,IntPtr lp);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr h,int cmd);
    [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr h,out int pid);
    [DllImport("user32.dll")] static extern IntPtr FindWindowEx(IntPtr parent,IntPtr after,string cls,string title);
    [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr h,int id,int mods,int vk);
    [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr h,int id);
    static Process proc;
    static IntPtr hwnd;
    static A root,query,list,detail,status;
    static StreamWriter output;
    static string route, evidence;
    static Stopwatch watch=Stopwatch.StartNew();
    static double Now { get { return watch.Elapsed.TotalMilliseconds; } }
    static void Log(params object[] data) {
        output.WriteLine(String.Join("\t",data).Replace("\r","").Replace("\n"," / "));
    }
    static void Until(Func<bool> check,string task,int limit=4000) {
        double start=Now;
        while(Now-start<limit) {
            if(check()) return;
            Thread.Sleep(8);
        }
        throw new Exception(task);
    }
    static A Named(string name) {
        return root.FindFirst(TreeScope.Children,new PropertyCondition(A.NameProperty,name));
    }
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern IntPtr SendMessage(IntPtr hwnd,int msg,int w,StringBuilder l);
    static IntPtr H(A a) { return new IntPtr(a.Current.NativeWindowHandle); }
    static string Text(A a) {
        if(route=="Wpf") return a.Current.Name;
        var buf=new StringBuilder(2048);
        SendMessage(H(a),13,2048,buf);
        return buf.ToString();
    }
    static void Click(string name) {
        if(route=="Win32") { PostMessage(H(Named(name)),245,IntPtr.Zero,IntPtr.Zero); return; }
        ((InvokePattern)Named(name).GetCurrentPattern(InvokePattern.Pattern)).Invoke();
    }
    static string Read(A a) {
        if(route=="Win32") return Text(a);
        return ((ValuePattern)a.GetCurrentPattern(ValuePattern.Pattern)).Current.Value;
    }
    static A First() {
        return list.FindFirst(TreeScope.Children,new PropertyCondition(A.ControlTypeProperty,ControlType.ListItem));
    }
    static A Next(A a) {return TreeWalker.ControlViewWalker.GetNextSibling(a);}
    delegate bool Visitor(IntPtr h,IntPtr lp);
    [DllImport("user32.dll")] static extern bool EnumWindows(Visitor visit,IntPtr lp);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr h,StringBuilder text,int count);
    static bool FindPanel() {
        hwnd=IntPtr.Zero;
        EnumWindows(delegate(IntPtr h,IntPtr lp) {
            int pid;
            GetWindowThreadProcessId(h,out pid);
            if(pid!=proc.Id || !IsWindowVisible(h)) return true;
            var sb=new StringBuilder(80);
            GetWindowText(h,sb,80);
            if(!sb.ToString().StartsWith("DevPulse  /")) return true;
            hwnd=h;
            return false;
        },IntPtr.Zero);
        return hwnd!=IntPtr.Zero;
    }
    static void Bind() {
        Until(FindPanel,"window");
        root=A.FromHandle(hwnd);
        Until(()=> (query=Named("搜索"))!=null && (list=Named("资源"))!=null && (detail=Named("详情"))!=null,"controls");
        if(query.Current.ControlType!=ControlType.Edit)
            query=root.FindFirst(TreeScope.Children,new PropertyCondition(A.ControlTypeProperty,ControlType.Edit));
        status=root.FindFirst(TreeScope.Children,new PropertyCondition(A.AutomationIdProperty,route=="Wpf"?"Status":"状态"));
    }
    static void Launch(string path) {
        double start=Now;
        proc=Process.Start(new ProcessStartInfo(Path.GetFullPath(route+".exe"),"\""+path+"\"") { UseShellExecute=false });
        Bind();
        Until(()=>query.Current.IsEnabled && !Next(First()).Current.IsOffscreen,"ready");
        Log("launch",path,Now-start,GetDpiForWindow(hwnd),Text(status),KeyFocus(),GetForegroundWindow()==hwnd,Bytes());
    }
    static void Stop() {
        if(proc==null) return;
        try {
            if(!proc.HasExited) {
                try { Click("退出"); } catch {}
                if(!proc.WaitForExit(2500)) { Log("fallback"); proc.Kill(); proc.WaitForExit(); }
            }
            Log("exit",proc.Id,proc.StartTime.ToFileTimeUtc(),proc.ExitCode);
        } finally { proc.Dispose(); proc=null; }
    }
    static int Main(string[] args) {
        var s=new StringBuilder(128);
        int need;
        if(!GetUserObjectInformation(GetThreadDesktop(GetCurrentThreadId()),2,s,256,out need) ||
           s.ToString()!=args.Last() || !s.ToString().StartsWith("DevPulse13_")) return 5;
        System.Threading.Thread.CurrentThread.CurrentCulture=System.Globalization.CultureInfo.InvariantCulture;
        using(output=new StreamWriter(args[0],false,new UTF8Encoding(false))) {
            output.AutoFlush=true;
            try { evidence=args[0]; Run(args); return 0; }
            catch(Exception e) { Log("error",e.GetType().Name,e.Message,e.StackTrace); return 1; }
            finally { Stop(); }
        }
    }
    static void Press(int vk) {
        IntPtr target=route=="Wpf"?hwnd:(vk==36 || vk==34 || vk==13 ? H(list):H(query));
        PostMessage(target,256,new IntPtr(vk),new IntPtr(1));
        PostMessage(target,257,new IntPtr(vk),new IntPtr(0xc0000001));
    }
    static void Type(string text) {
        IntPtr target=route=="Wpf"?hwnd:H(query);
        foreach(char c in text) PostMessage(target,258,new IntPtr(c),IntPtr.Zero);
    }
    static A Chosen() {
        var sel=((SelectionPattern)list.GetCurrentPattern(SelectionPattern.Pattern)).Current.GetSelection();
        return sel.FirstOrDefault();
    }
    [StructLayout(LayoutKind.Sequential)] struct Info {
        public int size,flags;
        public IntPtr active,focus,capture,menu,move,caret;
        public int x,y,r,b;
    }
    [DllImport("user32.dll")] static extern bool GetGUIThreadInfo(int tid,ref Info data);
    static bool KeyFocus() {
        if(route=="Wpf") return query.Current.HasKeyboardFocus;
        int id;
        var i=new Info {size=Marshal.SizeOf(typeof(Info))};
        return GetGUIThreadInfo(GetWindowThreadProcessId(hwnd,out id),ref i) && i.focus==H(query);
    }
    static IntPtr Listener() {
        int id;
        IntPtr h=IntPtr.Zero;
        while((h=FindWindowEx(new IntPtr(-3),h,null,"DevPulse13"))!=IntPtr.Zero) {
            GetWindowThreadProcessId(h,out id);
            if(id==proc.Id) return h;
        }
        throw new Exception("listener");
    }
    static bool Reserve() { return RegisterHotKey(IntPtr.Zero,71,0x4007,74); }
    static void Release() { if(!UnregisterHotKey(IntPtr.Zero,71)) throw new Exception("release"); }
    static void Wake(string mode) {
        IntPtr receiver=Listener(),old=hwnd;
        if(mode=="close") {
            PostMessage(hwnd,16,IntPtr.Zero,IntPtr.Zero);
            Until(()=>!IsWindow(old),"closed");
        }
        if(mode=="hide") { Press(118); Until(()=>!IsWindowVisible(old),"hidden"); }
        if(mode=="min") { ShowWindowAsync(hwnd,6); Until(()=>IsIconic(old),"minimized"); }
        if(mode=="repeat") {
            Press(117);
            Until(()=>!KeyFocus(),"move focus before repeat");
        }
        bool other=editor!=IntPtr.Zero && GetForegroundWindow()==editor;
        double start=Now;
        PostMessage(receiver,0x312,new IntPtr(13),new IntPtr(0x4a0007));
        if(mode=="close") Bind();
        Until(()=>IsWindowVisible(hwnd) && !IsIconic(hwnd) && KeyFocus(),"focus");
        double elapsed=Now-start;
        Type("8106");
        Until(()=>Read(query)=="8106" && Text(status).Contains("1 / "),"input");
        Log("wake",mode,elapsed,other,GetForegroundWindow()==hwnd,KeyFocus(),Next(First()).Current.Name);
        Clear();
    }
    static IntPtr editor;
    static void Hot(string file) {
        if(!Reserve()) throw new Exception("occupied outside test");
        try {
            Launch(file);
            var hot=root.FindFirst(TreeScope.Children,new PropertyCondition(A.AutomationIdProperty,route=="Wpf"?"Hot":"快捷键"));
            Log("conflict",Text(hot),Named("隐藏").Current.IsEnabled);
            Stop();
        } finally { Release(); }
        Launch(file);
        if(Reserve()) { Release(); throw new Exception("did not register"); }
        var t=new Thread(()=>{
            using(var edit=new System.Windows.Forms.Form {Text="G3-01 editor"}) {
                edit.Controls.Add(new System.Windows.Forms.TextBox());
                edit.Shown+=(s,e)=>editor=edit.Handle;
                System.Windows.Forms.Application.Run(edit);
            }
        });
        t.SetApartmentState(ApartmentState.STA);
        t.Start();
        try {
            Until(()=>editor!=IntPtr.Zero,"editor");
            for(int trial=0;trial<3;trial++)
            foreach(string mode in new[]{"hide","min","close","repeat"}) {
                ShowWindowAsync(editor,5);
                SetForegroundWindow(editor);
                Thread.Sleep(60);
                Wake(mode);
            }
            Stop();
            if(!Reserve()) throw new Exception("leaked");
            Release();
            Log("released");
        } finally {
            PostMessage(editor,16,IntPtr.Zero,IntPtr.Zero);
            t.Join(2000);
        }
    }
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    static int Tick() { return int.Parse(Text(status).Split(' ')[1]); }
    static void Clear() {
        Press(27);
        Until(()=>KeyFocus() && Read(query)=="","escape");
        Thread.Sleep(40);
    }
    static void Filter(string term) {
        Clear();
        double start=Now;
        Type(term);
        try { Until(()=>Read(query)==term && Text(status).Contains(" 1 / ") && First()!=null,"filter "+term); }
        catch { Log("actual",Read(query),Text(status)); throw; }
        var a=Next(First());
        if(a==null || a.Current.IsOffscreen) throw new Exception("offscreen");
        Log("search",term,Now-start,Tick(),a.Current.Name,KeyFocus());
        Press(117);
        Until(()=>Chosen()!=null,"selection");
        Log("detail",term,Read(detail));
    }
    static void Step() {
        int t=Tick();
        Press(116);
        Until(()=>Tick()>t,"next");
    }
    static void Toggle(bool collapse) {
        Press(117); Thread.Sleep(65);
        Press(36); Thread.Sleep(65);
        Press(13);
        Until(()=>First().Current.Name.StartsWith(collapse?"+":"−"),"fold");
        Log("fold",Tick(),First().Current.Name,Text(status));
    }
    static void Position(string action) {
        var choice=Chosen();
        var b=choice.Current.BoundingRectangle;
        bool focus=choice.Current.HasKeyboardFocus;
        if(route=="Win32") {
            int id;
            var i=new Info {size=Marshal.SizeOf(typeof(Info))};
            focus=GetGUIThreadInfo(GetWindowThreadProcessId(hwnd,out id),ref i) && i.focus==H(list);
        }
        Log(action,Tick(),choice.Current.Name,Read(detail),focus,b.Top-list.Current.BoundingRectangle.Top,b.Height,list.Current.BoundingRectangle.Height);
    }
    static void Journey(bool live) {
        if(live) {
            Press(115);
            Until(()=>Text(status).Contains("已暂停"),"pause");
        }
        Thread.Sleep(100);
        Capture(evidence+".png");
        Log("cpu",Tick(),First().Current.Name,Next(First()).Current.Name);
        Press(114);
        Until(()=>Text(status).Contains("内存"),"mem");
        Log("mem",Tick(),First().Current.Name,Next(First()).Current.Name);
        Press(113);
        Until(()=>Text(status).Contains("CPU"),"cpu");
        Toggle(true);
        if(live) {
            Step();
            Log("retained",Tick(),First().Current.Name,Text(status));
        }
        Toggle(false);
        Press(117);
        Thread.Sleep(100);
        Position("begin");
        Press(34); Thread.Sleep(160);
        Press(34); Thread.Sleep(160);
        Position("scroll");
        if(live) {
            int t=Tick();
            Press(115);
            Until(()=>Tick()>t,"auto");
            Position("stable");
            Press(115);
            Until(()=>Text(status).Contains("已暂停"),"repause");
        }
        Clear();
        Type("no-such-item");
        Until(()=>Text(status).Contains("没有匹配"),"empty");
        Log("empty",Text(status));
        Filter("http://localhost:8106");
        Thread.Sleep(100);
        Capture(evidence+".path.png");
        Filter("8108");
        Filter("8109");
        Filter("8110");
        Filter("8107");
        if(live) {
            while(Tick()<4) Step();
            Log("before",Tick(),Read(detail));
            Step();
            Log("reuse",Tick(),Read(detail),Chosen()==null,Next(First()).Current.Name);
            Filter("8107");
        }
        Clear();
    }
    [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr h,IntPtr dc,uint flags);
    static int region;
    static void Capture(string path,bool changed=false) {
        double start=Now;
        int samples=0;
        do {
            if(samples++>0) Thread.Sleep(8);
            if(Now-start>700) throw new Exception("stale pixels");
        } while(!Sample(path,changed));
        if(changed) Log("pixelDelay",samples,Now-start);
    }
    static bool Sample(string path,bool changed) {
        var b=root.Current.BoundingRectangle;
        using(var image=new System.Drawing.Bitmap((int)b.Width,(int)b.Height))
        using(var g=System.Drawing.Graphics.FromImage(image)) {
            var dc=g.GetHdc();
            bool ok=PrintWindow(hwnd,dc,2);
            g.ReleaseHdc(dc);
            int dark=0,bright=0;
            for(int x=40;x<image.Width-40;x+=3)
                for(int y=90;y<image.Height-60;y+=3) {
                    var pixel=image.GetPixel(x,y);
                    if(pixel.G<70 && pixel.B>20) dark++;
                    if(pixel.G>160) bright++;
                }
            // Ignore the caret and title bar. Compare pixels in the actual list.
            var rect=list.Current.BoundingRectangle;
            int signature=17;
            for(int x=(int)(rect.Left-b.Left)+10;x<rect.Right-b.Left-30;x+=4)
                for(int y=(int)(rect.Top-b.Top)+10;y<rect.Bottom-b.Top-5;y+=4)
                    signature=unchecked(signature*31+image.GetPixel(x,y).ToArgb());
            if(changed && signature==region) {
                if(!File.Exists(path+".stale.png")) image.Save(path+".stale.png",System.Drawing.Imaging.ImageFormat.Png);
                return false;
            }
            region=signature;
            Log("render",path,ok,dark,bright);
            image.Save(path,System.Drawing.Imaging.ImageFormat.Png);
            return true;
        }
    }
    [StructLayout(LayoutKind.Sequential)] struct IO {
        public ulong readOps,writeOps,otherOps,reads,writes,other;
    }
    [DllImport("kernel32.dll")] static extern bool GetProcessIoCounters(IntPtr h,out IO io);
    [DllImport("kernel32.dll")] static extern bool GetSystemTimes(out long idle,out long kernel,out long user);
    static ulong Bytes() {
        IO io;
        if(!GetProcessIoCounters(proc.Handle,out io)) throw new Exception("io");
        return io.writes;
    }
    static void Cost(string label,int seconds) {
        long idle,k,u;
        if(!GetSystemTimes(out idle,out k,out u)) throw new Exception("system");
        double start=Now;
        for(int i=0;i<seconds;i++) {
            var cpu=proc==null?0:proc.TotalProcessorTime.TotalMilliseconds;
            ulong written=proc==null?0:Bytes();
            double begin=Now;
            var ws=new List<long>();
            for(int j=1;j<=10;j++) {
                Thread.Sleep(Math.Max(0,(int)(start+i*1000+j*100-Now)));
                if(proc!=null) {proc.Refresh(); ws.Add(proc.WorkingSet64);}
            }
            long endIdle,endK,endU;
            if(!GetSystemTimes(out endIdle,out endK,out endU)) throw new Exception("system");
            double system=100-(endIdle-idle)*100.0/(endK-k+endU-u);
            idle=endIdle;k=endK;u=endU;
            ws.Sort();
            if(proc==null) Log("baseline",Now-begin,system);
            else Log("cost",label,Now-begin,system,proc.TotalProcessorTime.TotalMilliseconds-cpu,
                (ws[4]+ws[5])/2,proc.PeakWorkingSet64,Bytes()-written);
        }
    }
    static void Measure(bool live) {
        if(live) {
            int tick=Tick();
            Press(115);
            Until(()=>Tick()>tick,"resume");
            Thread.Sleep(120);
            Capture(evidence+".start.png");
            double prev=Now;
            for(int j=-1;j<4;j++) {
                int old=Tick();
                Until(()=>Tick()>old,"frame");
                Capture(evidence+(j<0?".warm.png":".frame"+j+".png"),true);
                if(Tick()!=old+1) throw new Exception("missed frame");
                double end=Now;
                if(j>=0) Log("frame",Tick(),end-prev,Math.Abs(end-prev-1000));
                prev=end;
            }
        }
        Cost("visible",3);
        Press(118);
        Until(()=>!IsWindowVisible(hwnd),"hide");
        int before=Tick();
        Cost("hidden",3);
        Log("hidden",before,Tick());
        Wake("hiddenReturn");
    }
    static void Run(string[] args) {
        route=args[1];
        if(args[2]=="base") {Cost("off",4); return;}
        if(args[2]=="hot") {Hot(args[3]);return;}
        Launch(args[3]);
        if(args[2]=="doctor") {
            Filter("8107");
            return;
        }
        bool live=args[2]=="live";
        Journey(live);
        if(args[4]=="measure") Measure(live);
    }
}
