using System;
using System.Reflection;
using K=System.Windows.Input.Key;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Threading;
using System.Collections.Generic;

class ReplayApp : Application {
    HwndSource listener;
    Window win;
    Model data;
    bool ready, updating;
    ListBox list;
    TextBox query, detail;
    TextBlock status;
    DispatcherTimer clock=new DispatcherTimer { Interval=TimeSpan.FromSeconds(1) };
    List<object> view=new List<object>();

    [STAThread] static int Main(string[] args) {
        RenderOptions.ProcessRenderMode=RenderMode.SoftwareOnly;
        var app=new ReplayApp { ShutdownMode=ShutdownMode.OnExplicitShutdown };
        try { app.data=new Model(args); } catch { return 2; }
        app.listener=new HwndSource(new HwndSourceParameters("DevPulse13"){ParentWindow=new IntPtr(-3), WindowStyle=0});
        app.listener.AddHook(app.Message);
        app.ready=Key.Register(app.listener.Handle);
        app.clock.Tick+=(s,e)=>{ if(app.win!=null && app.win.IsVisible &&
            app.win.WindowState!=WindowState.Minimized && !app.data.Pause) app.Step(); };
        app.Open();
        return app.Run();
    }
    IntPtr Message(IntPtr hwnd,int message,IntPtr w,IntPtr l,ref bool handled) {
        if(message==0x312 && w.ToInt32()==13) Open();
        return IntPtr.Zero;
    }
    void Quit() {
        clock.Stop();
        if(ready) Key.UnregisterHotKey(listener.Handle,13);
        listener.Dispose();
        Shutdown();
    }
    void Click(string id,Action action) {
        ((Button)win.FindName(id)).Click+=(s,e)=>action();
    }
    void Open() {
        if(win==null) {
            using(var xml=Assembly.GetExecutingAssembly().GetManifestResourceStream("Panel.xaml"))
                win=(Window)XamlReader.Load(xml);
            list=(ListBox)win.FindName("Rows");
            query=(TextBox)win.FindName("Query");
            detail=(TextBox)win.FindName("Detail");
            status=(TextBlock)win.FindName("Status");
            var pause=(Button)win.FindName("Pause");
            pause.Content=data.Pause?"继续":"暂停";
            ((TextBlock)win.FindName("Hot")).Text=ready?"关闭后驻留    ·    "+Key.Label+" 唤起":Key.Conflict;
            ((Button)win.FindName("Hide")).IsEnabled=ready;
            query.Text=data.Query;
            query.TextChanged+=(s,e)=>{data.Query=query.Text; Render(true);};
            Click("Clear",()=>{query.Clear(); query.Focus();});
            Click("Cpu",()=>{data.Memory=false; Render(true);});
            Click("Mem",()=>{data.Memory=true; Render(true);});
            Click("Pause",()=>{data.Pause=!data.Pause; pause.Content=data.Pause?"继续":"暂停"; Render(false);});
            Click("Next",Step);
            Click("Hide",win.Hide);
            Click("Exit",Quit);
            list.SelectionChanged+=(s,e)=>{
                if(updating || list.SelectedItem==null) return;
                object item=list.SelectedItem;
                if(item is Row) { data.Pick(item); detail.Text=data.Details; }
            };
            list.PreviewMouseLeftButtonUp+=(s,e)=>{
                var box=ItemsControl.ContainerFromElement(list,e.OriginalSource as DependencyObject) as ListBoxItem;
                if(box!=null && box.Content is string) { data.Pick(box.Content); Render(false); e.Handled=true; }
            };
            win.PreviewKeyDown+=(s,e)=>{
                if(e.Key==K.F2 || e.Key==K.F3) {data.Memory=e.Key==K.F3; Render(true);}
                else if(e.Key==K.F4) pause.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                else if(e.Key==K.F5) Step();
                else if(e.Key==K.F6 || (query.IsKeyboardFocused && e.Key==K.Down)) {
                    int first=view.FindIndex(x=>x is Row);
                    if(first>=0) {
                        list.SelectedIndex=first;
                        list.ScrollIntoView(view[first]); list.UpdateLayout();
                        var item=list.ItemContainerGenerator.ContainerFromIndex(first) as ListBoxItem;
                        if(item!=null) item.Focus();
                    }
                }
                else if(e.Key==K.F7 && ready) win.Hide();
                else if(e.Key==K.Escape) {query.Focus(); query.Clear();}
                else return;
                e.Handled=true;
            };
            list.PreviewKeyDown+=(s,e)=>{
                if(e.Key==System.Windows.Input.Key.Enter && list.SelectedItem is string) {
                    data.Pick(list.SelectedItem); Render(false); e.Handled=true;
                }
            };
            win.Closed+=(s,e)=>{clock.Stop(); win=null; if(!ready && !listener.IsDisposed) Quit();};
            Render(true);
        }
        if(!win.IsVisible) win.Show();
        if(win.WindowState==WindowState.Minimized) win.WindowState=WindowState.Normal;
        Key.SetForegroundWindow(new WindowInteropHelper(win).Handle);
        query.Focus();
        query.SelectAll();
        if(!data.Done) clock.Start();
    }
    void Step() {
        if(data.Done) return;
        try { data.Advance(); Render(false); }
        catch { data.Done=true; status.Text="回放损坏，请核对帧序号和实例字段后重启"; }
        if(data.Done) clock.Stop();
    }
    static ScrollViewer Scroll(DependencyObject node) {
        if(node is ScrollViewer) return (ScrollViewer)node;
        for(int i=0;i<VisualTreeHelper.GetChildrenCount(node);i++) {
            var child=Scroll(VisualTreeHelper.GetChild(node,i));
            if(child!=null) return child;
        }
        return null;
    }
    void Render(bool reset) {
        var sc=Scroll(list);
        int top=sc==null?0:(int)sc.VerticalOffset;
        int old=list.SelectedIndex;
        string anchor=view.Count>top?Model.Id(view[top]):null;
        bool focused=list.IsKeyboardFocusWithin;
        var next=data.View();
        int pick=data.Selected==null?-1:next.FindIndex(r=>Model.Id(r)==data.Selected);
        int pos=next.FindIndex(r=>Model.Id(r)==anchor);
        if(!reset && sc!=null && old>=top && old<top+sc.ViewportHeight && pick>=0 &&
            old<view.Count && Model.Id(view[old])==data.Selected) pos=Math.Max(0,pick-(old-top));
        updating=true;
        view=next;
        list.ItemsSource=view;
        list.SelectedIndex=pick;
        if(sc!=null) {
            sc.ScrollToVerticalOffset(reset?0:pos<0?top:pos);
            list.UpdateLayout();
        }
        if(focused) {
            var selected=pick<0?null:list.ItemContainerGenerator.ContainerFromIndex(pick) as ListBoxItem;
            if(selected!=null) selected.Focus(); else list.Focus();
        }
        updating=false;
        detail.Text=data.Details;
        status.Text=data.Status(view);
    }
}
