using System;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Media;

namespace ForestFarm;

internal sealed partial class MainWindow
{
    private const int TransitionsForcedDisabled = 3;
    private const int UseImmersiveDarkMode = 20;
    private const int WindowCornerPreference = 33;
    private const int BorderColor = 34;
    private const int Round = 2;
    private const int NoBorder = -2; // DWMWA_COLOR_NONE
    private const int HitTest = 0x0084;
    private const int MaxButton = 9;
    private Rect maximizeBounds = Rect.Empty;
    private bool maxHover;

    private void ConfigureFrame()
    {
        var hwnd = new WindowInteropHelper(this).Handle;
        // Leave the actual transition policy to Windows, including reduced motion.
        Set(TransitionsForcedDisabled, 0);
        if (OperatingSystem.IsWindowsVersionAtLeast(10, 0, 19041))
            Set(UseImmersiveDarkMode, 1);
        if (OperatingSystem.IsWindowsVersionAtLeast(10, 0, 22000))
        {
            Set(WindowCornerPreference, Round);
            Set(BorderColor, NoBorder);
            HwndSource.FromHwnd(hwnd)?.AddHook(CaptionHook);
        }

        void Set(int attribute, int value)
        {
            var result = DwmSetWindowAttribute(hwnd, attribute, ref value, sizeof(int));
            if (session.Test || result < 0)
                session.Log($"DWM attribute {attribute}={value}, HRESULT=0x{result:X8}");
        }
    }

    private void UpdateMaximizeBounds(JsonElement message)
    {
        static double Read(JsonElement data, string key) =>
            data.TryGetProperty(key, out var item) && item.ValueKind == JsonValueKind.Number &&
            item.TryGetDouble(out var value) && double.IsFinite(value) ? value : -1;
        double x = Read(message, "x"), y = Read(message, "y");
        double w = Read(message, "width"), h = Read(message, "height");
        if (x >= 0 && y is >= 0 and < 10 && w is > 0 and <= 80 && h is > 0 and <= 110)
            maximizeBounds = new Rect(x, y, w, h);
    }

    private nint CaptionHook(nint hwnd, int message, nint wParam, nint lParam, ref bool handled)
    {
        if (message is not (HitTest or 0x00A0 or 0x02A2 or 0x00A2)) return 0;
        if (closing || browser?.IsVisible != true || maximizeBounds.IsEmpty) return 0;
        if (message == HitTest)
        {
            var screen = new Point((short)(int)lParam, (short)((int)lParam >> 16));
            var local = browser.PointFromScreen(screen);
            if (maximizeBounds.Contains(local) && (WindowState == WindowState.Maximized || local.Y >= 5))
            {
                handled = true;
                return MaxButton; // HTMAXBUTTON enables the system Snap Layouts flyout.
            }
        }
        // Non-client pointer events bypass the page's :hover styling.
        else // NC mouse move, leave, button up
        {
            bool hover = message == 0x00A0 && wParam == MaxButton;
            if (maxHover != hover)
            {
                maxHover = hover;
                if (hover)
                {
                    var tracking = new MouseTracking { Size = Marshal.SizeOf<MouseTracking>(), Flags = 0x12, Window = hwnd };
                    TrackMouseEvent(ref tracking); // TME_LEAVE | TME_NONCLIENT
                }
                NotifyHost();
            }
        }
        return 0;
    }

    private void FitWorkArea()
    {
        // The native sizing edges of a maximized window may extend beyond
        // the work area. Inset only the offscreen pixels, never a restored window.
        var margin = new Thickness();
        if (WindowState == WindowState.Maximized)
        {
            var hwnd = new WindowInteropHelper(this).Handle;
            var monitor = new MonitorInfo { Size = Marshal.SizeOf<MonitorInfo>() };
            if (hwnd != 0 && GetWindowRect(hwnd, out var rect) &&
                GetMonitorInfo(MonitorFromWindow(hwnd, 2), ref monitor))
            {
                var dpi = VisualTreeHelper.GetDpi(this);
                var work = monitor.Work;
                margin = new Thickness(
                    Math.Max(0, work.Left - rect.Left) / dpi.DpiScaleX,
                    Math.Max(0, work.Top - rect.Top) / dpi.DpiScaleY,
                    Math.Max(0, rect.Right - work.Right) / dpi.DpiScaleX,
                    Math.Max(0, rect.Bottom - work.Bottom) / dpi.DpiScaleY);
            }
        }
        if (frame.Margin != margin) frame.Margin = margin;
    }

    private void BeginResize(string action)
    {
        // A windowed WebView2 owns the pixels at the edges. Forward its edge
        // presses to Windows so sizing, snapping and cancelling use the OS loop.
        if (WindowState != WindowState.Normal ||
            (GetAsyncKeyState(SystemParameters.SwapButtons ? 2 : 1) & 0x8000) == 0) return;
        int hit = action switch
        {
            "resize-w" => 10, "resize-e" => 11, "resize-n" => 12, "resize-nw" => 13,
            "resize-ne" => 14, "resize-s" => 15, "resize-sw" => 16, "resize-se" => 17,
            _ => 0
        };
        if (hit == 0 || !GetCursorPos(out var cursor)) return;
        ReleaseCapture();
        var point = (cursor.X & 0xffff) | (cursor.Y << 16);
        PostMessage(new WindowInteropHelper(this).Handle, 0x00A1, hit, point); // WM_NCLBUTTONDOWN
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct NativePoint { public int X, Y; }
    [StructLayout(LayoutKind.Sequential)]
    private struct MouseTracking { public int Size, Flags; public nint Window; public int Time; }
    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)]
    private struct MonitorInfo
    {
        public int Size;
        public NativeRect Bounds, Work;
        public int Flags;
    }

    [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(nint hwnd, int attribute, ref int value, int size);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(nint hwnd, out NativeRect rect);
    [DllImport("user32.dll")] private static extern nint MonitorFromWindow(nint hwnd, int flags);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool GetMonitorInfo(nint monitor, ref MonitorInfo info);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out NativePoint point);
    [DllImport("user32.dll")] private static extern bool TrackMouseEvent(ref MouseTracking tracking);
}
