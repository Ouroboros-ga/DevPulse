using System;
using System.Text;
using System.Diagnostics;
using System.Runtime.InteropServices;
public static class TrayProbe {
    [StructLayout(LayoutKind.Sequential)]
    struct IconID { public int size; public IntPtr hwnd; public uint id; public Guid guid; }
    [StructLayout(LayoutKind.Sequential)]
    struct Bounds { public int x, y, right, bottom; }
    delegate bool Visit(IntPtr hwnd, IntPtr param);
    [DllImport("user32.dll")] static extern bool EnumThreadWindows(int threadId, Visit visit, IntPtr param);
    [DllImport("shell32.dll")] static extern int Shell_NotifyIconGetRect(ref IconID id, out Bounds bounds);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hwnd,uint msg,IntPtr w,IntPtr l);
    [DllImport("user32.dll")] public static extern bool PostThreadMessage(int tid,uint msg,IntPtr w,IntPtr l);
    [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr hwnd,IntPtr pid);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr hwnd,StringBuilder text,int length);
    public static IntPtr Find(int pid, bool icon) {
        IntPtr result=IntPtr.Zero;
        foreach(ProcessThread t in Process.GetProcessById(pid).Threads) {
            EnumThreadWindows(t.Id,delegate(IntPtr handle, IntPtr param) {
                var name=new StringBuilder(256);
                GetWindowText(handle,name,256);
                if(!icon && name.ToString()=="DevPort Radar") result=handle;
                if(icon) {
                    var key=new IconID{ size=Marshal.SizeOf(typeof(IconID)), hwnd=handle, id=1 };
                    Bounds b;
                    if(Shell_NotifyIconGetRect(ref key,out b)>=0) result=handle;
                }
                return true;
            },IntPtr.Zero);
        }
        return result;
    }
}
