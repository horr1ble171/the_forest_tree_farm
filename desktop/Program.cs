using System;
using System.IO;
using System.Threading;
using System.Windows;

namespace ForestFarm;

internal sealed class Session
{
    private readonly object logLock = new();
    public readonly bool Test;
    public readonly bool FixedRuntime;
    public readonly string? Screenshot;
    public readonly string App = Path.Combine(AppContext.BaseDirectory, "app");
    public readonly string Data;
    private readonly string logPath;

    public Session(string[] args)
    {
        Test = Array.IndexOf(args, "--self-test") >= 0;
        FixedRuntime = Array.IndexOf(args, "--fixed-runtime") >= 0;
#if PORTABLE_EXE
        // The SDK expands the single-file bundle into its own versioned cache.
        // User settings and the WebView profile must outlive cache cleanup.
        var storage = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "ForestFarm", "data");
#else
        var storage = Path.Combine(AppContext.BaseDirectory, "data");
#endif
        Data = Test ? Directory.CreateTempSubdirectory("ForestFarm-test-").FullName : storage;
        Screenshot = Test ? Option("--screenshot") : null;
        logPath = Test
            ? Option("--log-file") ?? Path.Combine(storage, "logs", "self-test.log")
            : Path.Combine(storage, "logs", "host.log");
        Directory.CreateDirectory(Path.Combine(Data, "logs"));
        Directory.CreateDirectory(Path.GetDirectoryName(logPath)!);
        if (new FileInfo(logPath) is { Exists: true, Length: > 2_000_000 })
            File.Move(logPath, logPath + ".prev", true);
        File.AppendAllText(logPath, $"[{DateTime.Now:O}] Forest Farm{(Test ? " self-test" : "")}\n");
#if PORTABLE_EXE
        if (Test) Log($"Bundle components: {App}");
        else ImportPreviousSettings();
#endif

        string? Option(string name)
        {
            int i = Array.IndexOf(args, name);
            return i < 0 ? null : Path.GetFullPath(args[i + 1]);
        }
    }

#if PORTABLE_EXE
    private void ImportPreviousSettings()
    {
        var folder = Path.GetDirectoryName(Environment.ProcessPath);
        var target = Path.Combine(Data, "settings.json");
        if (folder == null || File.Exists(target)) return;
        // Only migrate a recognizable older portable installation, never a
        // random settings.json from a Downloads directory.
        if (!File.Exists(Path.Combine(folder, "app", "worker", "main.py")))
            folder = Path.Combine(folder, "ForestFarm-Portable");
        var source = Path.Combine(folder, "data", "settings.json");
        if (!File.Exists(Path.Combine(folder, "app", "worker", "main.py")) ||
            !File.Exists(Path.Combine(folder, "app", "ui", "index.html")) || !File.Exists(source)) return;
        try { File.Copy(source, target, overwrite: false); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            Log($"Не удалось перенести настройки из предыдущей версии: {ex.Message}");
        }
    }
#endif

    public void Log(string text)
    {
        try
        {
            lock (logLock)
                File.AppendAllText(logPath, $"[{DateTime.Now:HH:mm:ss.fff}] {text}\n");
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
    }

    public void CleanTestData()
    {
        if (!Test) return;
        // WebView2 releases its profile shortly after its view closes.
        for (int attempt = 0; attempt < 30; attempt++)
        {
            try { Directory.Delete(Data, true); return; }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                if (!Directory.Exists(Data)) return;
                Thread.Sleep(100);
            }
        }
        Log($"Не удалось удалить тестовый профиль {Data}");
    }
}

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        Session? session = null;
        try
        {
            bool test = Array.IndexOf(args, "--self-test") >= 0;
            using var instance = new EventWaitHandle(false, EventResetMode.AutoReset,
                test ? null : @"Local\ForestFarm.Desktop.Restore", out bool first);
            if (!first && !test)
            {
                instance.Set();
                return 0;
            }

            session = new Session(args);
            var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            using var window = new MainWindow(session);
            app.DispatcherUnhandledException += (_, e) =>
            {
                e.Handled = true;
                window.Fail(e.Exception);
            };
            var activation = ThreadPool.RegisterWaitForSingleObject(instance,
                (_, _) => app.Dispatcher.BeginInvoke(window.Restore), null, Timeout.Infinite, false);
            try { return app.Run(window); }
            finally { activation.Unregister(null); }
        }
        catch (Exception ex)
        {
            session?.Log(ex.ToString());
            if (Array.IndexOf(args, "--self-test") < 0)
                MessageBox.Show($"Не удалось запустить Forest Farm. Проверьте доступ к папке приложения.\n\n{ex.Message}",
                    "Forest Farm", MessageBoxButton.OK, MessageBoxImage.Error);
            return 1;
        }
        finally { session?.CleanTestData(); }
    }
}
