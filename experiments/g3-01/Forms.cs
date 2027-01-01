using System;
using System.Drawing;
using System.Windows.Forms;
using System.Collections.Generic;
using System.Runtime.InteropServices;

class Resident : NativeWindow {
    public bool Ready;
    PanelWindow panel;
    public Resident() {
        CreateHandle(new CreateParams { Caption="DevPulse13", Parent=new IntPtr(-3) });
        Ready=Key.Register(Handle);
        Open();
    }
    void Open() {
        if(panel==null || panel.IsDisposed) panel=new PanelWindow(this);
        if(!panel.Visible) panel.Show();
        if(panel.WindowState==FormWindowState.Minimized) panel.WindowState=FormWindowState.Normal;
        Key.SetForegroundWindow(panel.Handle);
        panel.Search.Focus();
        panel.Search.SelectAll();
    }
    protected override void WndProc(ref Message m) {
        if(m.Msg==0x312 && m.WParam.ToInt32()==13) Open();
        base.WndProc(ref m);
    }
    public void Quit() {
        if(Ready) Key.UnregisterHotKey(Handle,13);
        Ready=false;
        DestroyHandle();
        Application.ExitThread();
    }
}

class PanelWindow : Form {
    static Model data;
    public TextBox Search=new TextBox();
    ListBox list=new ListBox();
    Label status=new Label();
    TextBox detail=new TextBox();
    List<object> view=new List<object>();
    Timer clock=new Timer { Interval=1000 };
    Color ink=Color.FromArgb(231,239,251), accent=Color.FromArgb(103,225,196);
    Color surface=Color.FromArgb(28,40,58);
    Font mono=new Font("Consolas",11);
    bool updating;
    Resident host;
    int scale;
    int Px(int v) { return v*scale/96; }

    [STAThread] static int Main(string[] args) {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try { data=new Model(args); } catch { return 2; }
        var resident=new Resident();
        Application.Run();
        GC.KeepAlive(resident);
        return 0;
    }
    void Add(Control c, string name, int x,int y,int w,int h) {
        c.AccessibleName=name;
        c.Name=name;
        c.SetBounds(Px(x),Px(y),Px(w),Px(h));
        Controls.Add(c);
    }
    Button ActionButton(string name,int x,int w,Action click) {
        var b=new Button { Text=name, FlatStyle=FlatStyle.Flat, BackColor=surface, ForeColor=ink };
        b.FlatAppearance.BorderSize=0;
        Add(b,name,x,65,w,34);
        b.Click+=(s,e)=>click();
        return b;
    }
    protected override bool ProcessCmdKey(ref Message msg,Keys key) {
        if(key==Keys.Down && Search.Focused) {
            int i=view.FindIndex(x=>x is Row);
            if(i>=0) { list.Focus(); list.SelectedIndex=i; }
            return true;
        }
        return base.ProcessCmdKey(ref msg,key);
    }
    public PanelWindow(Resident owner) {
        host=owner;
        using(var g=CreateGraphics()) scale=(int)g.DpiX;
        Text="DevPulse  /  模拟回放  ·  Win32";
        StartPosition=FormStartPosition.CenterScreen;
        Font=new Font("Microsoft YaHei UI",10);
        ForeColor=ink;
        BackColor=Color.FromArgb(15,23,36);
        ClientSize=new Size(Px(1020),Px(666));
        MinimumSize=SizeFromClientSize(new Size(Px(970),Px(480)));
        Add(new Label { Text="DevPulse    /    模拟回放 · 非本机数据", ForeColor=accent,
            Font=new Font(Font.FontFamily,14,FontStyle.Bold) },"品牌",20,15,468,36);
        Add(new Label { Text=owner.Ready ? "关闭后驻留    ·    "+Key.Label+" 唤起" : Key.Conflict,
            TextAlign=ContentAlignment.MiddleRight },"快捷键",490,13,456,36);
        Search.BackColor=surface;
        Search.ForeColor=ink;
        Search.BorderStyle=BorderStyle.FixedSingle;
        Add(new Label { Text="搜索", ForeColor=accent },"查找",20,70,47,28);
        Add(Search,"搜索",68,68,322,32);
        Search.Text=data.Query;
        Search.TextChanged+=(s,e)=>{ data.Query=Search.Text; Render(true); };
        ActionButton("清空",398,60,()=>{ Search.Clear(); Search.Focus(); });
        ActionButton("CPU ↓",471,78,()=>{data.Memory=false; Render(true);});
        ActionButton("内存 ↓",555,78,()=>{data.Memory=true; Render(true);});
        Button pause=null;
        pause=ActionButton(data.Pause?"继续":"暂停",643,68,()=>{
            data.Pause=!data.Pause; pause.Text=data.Pause?"继续":"暂停"; Render(false);
        });
        ActionButton("下一帧",717,78,Step);
        ActionButton("隐藏",801,64,Hide).Enabled=owner.Ready;
        ActionButton("退出",871,75,owner.Quit).ForeColor=accent;
        Add(status,"状态",20,110,925,26);
        Add(new Label { Text="PID     进程             CPU      工作集     端口    依据   工作树",
            Font=mono,ForeColor=accent },"列",20,141,930,26);
        list.DrawMode=DrawMode.OwnerDrawFixed;
        list.ItemHeight=Px(29);
        list.IntegralHeight=false;
        list.BorderStyle=BorderStyle.None;
        list.BackColor=BackColor;
        list.DrawItem+=Draw;
        list.SelectedIndexChanged+=(s,e)=>{
            if(!updating && list.SelectedItem is Row) { data.Pick(list.SelectedItem); detail.Text=data.Details; }
        };
        list.MouseClick+=(s,e)=>Toggle(list.IndexFromPoint(e.Location));
        list.KeyDown+=(s,e)=>{ if(e.KeyCode==Keys.Enter) { Toggle(list.SelectedIndex); e.SuppressKeyPress=true; } };
        Add(list,"资源",20,168,980,378);
        list.Anchor=AnchorStyles.Left|AnchorStyles.Top|AnchorStyles.Bottom|AnchorStyles.Right;
        detail.ReadOnly=detail.Multiline=true;
        detail.ScrollBars=ScrollBars.Vertical;
        detail.BackColor=surface;
        detail.ForeColor=ink;
        detail.BorderStyle=BorderStyle.FixedSingle;
        Add(detail,"详情",20,558,980,90);
        detail.Anchor=AnchorStyles.Left|AnchorStyles.Right|AnchorStyles.Bottom;
        KeyPreview=true;
        KeyDown+=(s,e)=>{
            if(e.KeyCode==Keys.F2 || e.KeyCode==Keys.F3) {data.Memory=e.KeyCode==Keys.F3; Render(true);}
            else if(e.KeyCode==Keys.F4) pause.PerformClick();
            else if(e.KeyCode==Keys.F5) Step();
            else if(e.KeyCode==Keys.F6 || (Search.Focused && e.KeyCode==Keys.Down)) {
                int first=view.FindIndex(x=>x is Row);
                if(first>=0) { list.Focus(); list.SelectedIndex=first; }
            }
            else if(e.KeyCode==Keys.F7 && owner.Ready) Hide();
            else if(e.KeyCode==Keys.Escape) { Search.Focus(); Search.Clear(); }
            else return;
            e.Handled=true;
        };
        FormClosed+=(s,e)=>{clock.Dispose(); mono.Dispose(); if(!host.Ready && host.Handle!=IntPtr.Zero) host.Quit();};
        clock.Tick+=(s,e)=>{ if(Visible && WindowState!=FormWindowState.Minimized && !data.Pause) Step(); };
        Render(true);
        if(!data.Done) clock.Start();
    }
    void Toggle(int i) {
        if(i>=0 && i<view.Count && view[i] is string) { data.Pick(view[i]); Render(false); }
    }
    void Step() {
        try { if(!data.Done) { data.Advance(); Render(false); } }
        catch { data.Done=true; status.Text="回放损坏，请核对帧序号和实例字段后重启"; }
        if(data.Done) clock.Stop();
    }
    void Draw(object sender,DrawItemEventArgs e) {
        if(e.Index<0 || e.Index>=view.Count) return;
        object item=view[e.Index];
        bool sel=(e.State&DrawItemState.Selected)!=0;
        using(var bg=new SolidBrush(sel?Color.FromArgb(22,97,106):item is string?surface:BackColor))
            e.Graphics.FillRectangle(bg,e.Bounds);
        TextRenderer.DrawText(e.Graphics,item.ToString(),mono,e.Bounds,item is string?accent:ink,
            TextFormatFlags.VerticalCenter|TextFormatFlags.NoPrefix|TextFormatFlags.EndEllipsis|TextFormatFlags.SingleLine);
    }
    void Render(bool reset) {
        int top=Math.Max(0,list.TopIndex);
        string anchor=view.Count>top?Model.Id(view[top]):null;
        int old=list.SelectedIndex;
        var next=data.View();
        int pick=data.Selected==null?-1:next.FindIndex(r=>Model.Id(r)==data.Selected);
        int pos=next.FindIndex(r=>Model.Id(r)==anchor);
        if(!reset && old>=top && old<top+list.ClientSize.Height/list.ItemHeight && pick>=0 && old<view.Count &&
            Model.Id(view[old])==data.Selected) pos=Math.Max(0,pick-(old-top));
        updating=true;
        list.BeginUpdate();
        view=next;
        list.Items.Clear();
        list.Items.AddRange(view.ToArray());
        list.SelectedIndex=pick;
        if(view.Count>0) list.TopIndex=reset?0:Math.Min(view.Count-1,Math.Max(0,pos<0?top:pos));
        list.EndUpdate();
        updating=false;
        detail.Text=data.Details;
        status.Text=data.Status(view);
    }
}
