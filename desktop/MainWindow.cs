using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Shell;

namespace ForestFarm;

internal sealed partial class MainWindow : Window, IDisposable
{
    private readonly Session session;
    private readonly Worker worker;
    private readonly Border frame = new();
    private readonly CancellationTokenSource lifetime = new();
    private bool closing;
    private bool stopped;

    public MainWindow(Session session)
    {
        this.session = session;
        worker = new Worker(session);
        Title = "Forest Farm";
        var area = SystemParameters.WorkArea;
        Width = Math.Min(1220, area.Width);
        Height = Math.Min(780, area.Height);
        MinWidth = Math.Min(900, Width);
        MinHeight = Math.Min(600, Height);
        // Keep WS_CAPTION/WS_THICKFRAME and the system buttons on the HWND.
        // WindowChrome moves the client to the edges without a second title bar.
        WindowStyle = WindowStyle.SingleBorderWindow;
        ResizeMode = ResizeMode.CanResize;
        Background = new SolidColorBrush(Color.FromRgb(14, 14, 15));
        UseLayoutRounding = true;
        Content = frame;
        WindowChrome.SetWindowChrome(this, new WindowChrome
        {
            CaptionHeight = 0,
            ResizeBorderThickness = new Thickness(5),
            // Zero makes WPF install a rectangular window region, which
            // prevents the compositor from rounding the native window.
            GlassFrameThickness = new Thickness(1),
            UseAeroCaptionButtons = false
        });
        SourceInitialized += (_, _) => ConfigureFrame();
        SizeChanged += (_, _) => FitWorkArea();
        DpiChanged += (_, _) => Dispatcher.BeginInvoke(FitWorkArea);
        if (session.Test)
        {
            // Keep a live rendering surface for WebView2 without showing or activating it.
            ShowInTaskbar = ShowActivated = false;
            Left = SystemParameters.VirtualScreenLeft - Width - 256;
            Top = SystemParameters.VirtualScreenTop - Height - 256;
        }
        else WindowStartupLocation = WindowStartupLocation.CenterScreen;
        StateChanged += (_, _) => HandleStateChange();
        Loaded += async (_, _) => await InitializeAsync();
    }

    private void HandleStateChange()
    {
        if (closing) return;
        if (WindowState == WindowState.Minimized)
        {
            worker.Send("""{"type":"visibility","visible":false}""");
            return;
        }
        // StateChanged fires on taskbar restore as well as a second launch.
        worker.Send("""{"type":"visibility","visible":true}""");
        FitWorkArea();
        NotifyHost();
    }

    public void Restore()
    {
        if (closing || session.Test) return;
        if (WindowState == WindowState.Minimized)
            ShowWindow(new WindowInteropHelper(this).Handle, 9); // SW_RESTORE preserves maximized placement
        Activate();
    }

    private void WindowCommand(string? action)
    {
        if (session.Test && action is not ("close" or "minimize")) return;
        switch (action)
        {
            case "minimize": SystemCommands.MinimizeWindow(this); break;
            case "maximize":
                if (WindowState == WindowState.Maximized) SystemCommands.RestoreWindow(this);
                else SystemCommands.MaximizeWindow(this);
                break;
            case "close": SystemCommands.CloseWindow(this); break;
            case string edge when edge.StartsWith("resize-", StringComparison.Ordinal):
                BeginResize(edge);
                break;
            case "logs":
                try
                {
                    var folder = Directory.CreateDirectory(Path.Combine(session.Data, "logs"));
                    Process.Start(new ProcessStartInfo(folder.FullName) { UseShellExecute = true })?.Dispose();
                }
                catch (Exception ex) { session.Log(ex.Message); }
                break;
        }
    }

    private void FocusGame(nint hwnd)
    {
        if (session.Test || hwnd == 0 || GetWindowThreadProcessId(hwnd, out int pid) == 0) return;
        try
        {
            using var game = Process.GetProcessById(pid);
            if (!game.ProcessName.Equals("TheForest", StringComparison.OrdinalIgnoreCase)) return;
            if (IsIconic(hwnd)) ShowWindowAsync(hwnd, 9); // SW_RESTORE
            SetForegroundWindow(hwnd);
        }
        catch (Exception ex) when (ex is Win32Exception or InvalidOperationException or ArgumentException)
        {
            session.Log($"Фокус окна: {ex.Message}");
        }
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        base.OnClosing(e);
        if (stopped) return;
        e.Cancel = true;
        Shutdown();
    }

    public void Fail(Exception ex)
    {
        if (closing) return;
        session.Log(ex.ToString());
        Shutdown(ex.Message);
    }

    private async void Shutdown(string? error = null)
    {
        if (closing) return;
        closing = true;
        lifetime.Cancel();
        // Leave the native close/WebView callback before disposing its window.
        await System.Threading.Tasks.Task.Yield();
        Hide();
        try
        {
#if PORTABLE_EXE
            if (preparation is { } pending)
            {
                try { await pending; }
                catch (Exception) when (lifetime.IsCancellationRequested) { }
            }
#endif
            if (!await worker.ShutdownAsync() && workerError == null)
                error ??= $"Рабочий процесс завершился с ошибкой. Подробности в {Path.Combine(session.Data, "logs", "host.log")}";
            await CloseBrowserAsync();
        }
        catch (Exception ex)
        {
            session.Log(ex.ToString());
            error ??= ex.Message;
        }
        if (session.Test && !verified) error ??= "Самопроверка не была завершена.";
        if (error != null && !session.Test)
            MessageBox.Show(error, Title, MessageBoxButton.OK, MessageBoxImage.Error);
        session.Log(error ?? (session.Test ? "SELF-TEST PASS" : "Завершено."));
        stopped = true;
        Application.Current.Shutdown(error == null ? 0 : 1);
    }

    public void Dispose()
    {
        worker.Dispose();
        browser?.Dispose();
        lifetime.Dispose();
    }

    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(nint hwnd);
    [DllImport("user32.dll")] private static extern bool ShowWindowAsync(nint hwnd, int show);
    [DllImport("user32.dll")] private static extern bool IsIconic(nint hwnd);
    [DllImport("user32.dll")] private static extern bool ShowWindow(nint hwnd, int show);
    [DllImport("user32.dll")] private static extern int GetWindowThreadProcessId(nint hwnd, out int pid);
    [DllImport("user32.dll")] private static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll")] private static extern bool ReleaseCapture();
    [DllImport("user32.dll")] private static extern bool PostMessage(nint hwnd, int msg, nint wParam, nint lParam);
}
