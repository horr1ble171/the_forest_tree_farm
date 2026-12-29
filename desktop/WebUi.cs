using System;
using System.IO;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;

namespace ForestFarm;

internal sealed partial class MainWindow
{
    private const string Host = "forestfarm.invalid";
    private const string Page = $"https://{Host}/index.html";
    private WebView2? browser;
    private bool initialized;
    private readonly TaskCompletionSource browserExit = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private bool connected;
    private string? workerError;
    private string? lastError;
    private nint game;
    private string? mode;
    private bool verified;

    private async Task InitializeAsync()
    {
        if (initialized) return;
        initialized = true;
        try
        {
            string ui = Path.Combine(session.App, "ui");
            if (!File.Exists(Path.Combine(ui, "index.html")))
                throw new FileNotFoundException("Не найден интерфейс. Загрузите ForestFarm.exe повторно.");
            CoreWebView2 core;
            try { core = await CreateBrowserAsync(session.FixedRuntime); }
            catch (Exception ex) when (!session.FixedRuntime && !closing)
            {
                session.Log($"Системный WebView2 недоступен: {ex.Message}");
                frame.Child = null;
                browser?.Dispose();
                core = await CreateBrowserAsync(true);
            }
            if (closing) return;
            _ = CheckStartupAsync();
            core.SetVirtualHostNameToFolderMapping(Host, ui, CoreWebView2HostResourceAccessKind.DenyCors);
            core.NavigationStarting += (_, e) => e.Cancel = e.Uri != Page;
            core.FrameNavigationStarting += (_, e) => e.Cancel = true;
            core.NewWindowRequested += (_, e) => e.Handled = true;
            core.DownloadStarting += (_, e) => e.Cancel = true;
            core.PermissionRequested += (_, e) => e.State = CoreWebView2PermissionState.Deny;
            core.LaunchingExternalUriScheme += (_, e) => e.Cancel = true;
            core.ProcessFailed += (_, e) =>
            {
                session.Log($"WebView2: {e.ProcessFailedKind}");
                if (e.ProcessFailedKind is CoreWebView2ProcessFailedKind.BrowserProcessExited
                    or CoreWebView2ProcessFailedKind.RenderProcessExited)
                    Fail(new InvalidOperationException("Интерфейс WebView2 завершил работу. Перезапустите Forest Farm."));
            };
            core.NavigationCompleted += (_, e) =>
            {
                if (!e.IsSuccess && e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
                    Fail(new InvalidOperationException($"Не удалось загрузить интерфейс: {e.WebErrorStatus}"));
            };
            core.WebMessageReceived += Message;
            worker.Start(line => Dispatcher.BeginInvoke(() => WorkerMessage(line)), WorkerExited);
            core.Navigate(Page);
            if (session.Test) await ConfirmStartupAsync(core);
        }
        catch (Exception ex) when (!closing) { Fail(ex); }
        catch (Exception) when (closing) { }
    }

    private async Task<CoreWebView2> CreateBrowserAsync(bool useFixed)
    {
        string? runtime = useFixed ? Path.Combine(session.App, "webview2") : null;
#if PORTABLE_EXE
        if (useFixed) runtime = await GetWebRuntimeAsync();
        lifetime.Token.ThrowIfCancellationRequested();
#endif
        if (useFixed && !File.Exists(Path.Combine(runtime!, "msedgewebview2.exe")))
            throw new FileNotFoundException("Не найден компонент WebView2.");
        if (useFixed && OperatingSystem.IsWindowsVersionAtLeast(10) &&
            !OperatingSystem.IsWindowsVersionAtLeast(10, 0, 22000))
            FixedRuntimeAccess.Prepare(session, runtime!);
        var options = new CoreWebView2EnvironmentOptions { IsCustomCrashReportingEnabled = session.Test };
        var env = await CoreWebView2Environment.CreateAsync(runtime, Path.Combine(session.Data, "WebView2"), options)
            .WaitAsync(TimeSpan.FromSeconds(45), lifetime.Token);
        lifetime.Token.ThrowIfCancellationRequested();
        browser = new WebView2 { DefaultBackgroundColor = System.Drawing.Color.FromArgb(14, 14, 14),
            AllowExternalDrop = false };
        frame.Child = browser;
        await browser.EnsureCoreWebView2Async(env).WaitAsync(TimeSpan.FromSeconds(45), lifetime.Token);
        if (session.Test) env.BrowserProcessExited += (_, _) => browserExit.TrySetResult();
        var core = browser.CoreWebView2;
        var settings = core.Settings;
        settings.IsNonClientRegionSupportEnabled = true;
        settings.AreDevToolsEnabled = false;
        settings.AreBrowserAcceleratorKeysEnabled = false;
        settings.AreDefaultContextMenusEnabled = false;
        settings.AreHostObjectsAllowed = false;
        settings.IsZoomControlEnabled = false;
        settings.IsStatusBarEnabled = false;
        settings.IsSwipeNavigationEnabled = false;
        session.Log($"WebView2 {(useFixed ? "fixed" : "system")} {env.BrowserVersionString}");
        return core;
    }

    private async Task CloseBrowserAsync()
    {
        if (browser == null) return;
        bool wait = session.Test && browser.CoreWebView2 != null;
        browser.Dispose();
        browser = null;
        // Keep pumping WebView2's STA until the profile is no longer in use.
        if (wait) await Task.WhenAny(browserExit.Task, Task.Delay(10000));
    }

    private void Message(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (closing || e.Source != Page) return;
        using var doc = JsonDocument.Parse(e.WebMessageAsJson);
        var message = doc.RootElement;
        switch (Field(message, "type"))
        {
            case "maximizeBounds":
                UpdateMaximizeBounds(message);
                return;
            case "window":
                WindowCommand(Field(message, "action"));
                return;
            case "sync":
                connected = true;
                NotifyHost();
                break;
            case "start": FocusGame(game); break;
            case "stop":
            case "rescan":
                break;
            case "settings" when message.TryGetProperty("patch", out var patch) &&
                                 patch.ValueKind == JsonValueKind.Object:
                break;
            default: return;
        }
        worker.Send(JsonSerializer.Serialize(message));
    }

    private static string? Field(JsonElement obj, string name) =>
        obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(name, out var item) &&
        item.ValueKind == JsonValueKind.String ? item.GetString() : null;

    private void WorkerMessage(string json)
    {
        if (closing) return;
        try
        {
            using var doc = JsonDocument.Parse(json);
            var state = doc.RootElement;
            if (Field(state, "type") != "state") return;
            lastError = Field(state, "phase") == "error" ? Field(state, "status") : null;
            game = Field(state, "phase") == "ready" && state.TryGetProperty("hwnd", out var hwnd) &&
                   hwnd.ValueKind == JsonValueKind.Number && hwnd.TryGetInt64(out long handle)
                   ? (nint)handle : 0;
            if (session.Test && state.TryGetProperty("settings", out var settings))
            {
                mode = Field(settings, "mode");
            }
            if (connected) browser!.CoreWebView2.PostWebMessageAsJson(json);
        }
        catch (JsonException) { session.Log($"stdout: {json}"); }
    }

    private void WorkerExited(int code)
    {
        if (closing) return;
        if (session.Test) { Fail(new InvalidOperationException($"Python exit {code} during test")); return; }
        if (code == 0) { Shutdown(); return; }
        workerError = code == 2 && !string.IsNullOrWhiteSpace(lastError) ? lastError :
            "Рабочий процесс завершился с ошибкой. Откройте логи и перезапустите Forest Farm.";
        session.Log(workerError);
        NotifyHost();
    }

    private void NotifyHost()
    {
        if (!connected || closing) return;
        browser!.CoreWebView2.PostWebMessageAsJson(JsonSerializer.Serialize(
            new { type = "host", error = workerError ?? "", maximized = WindowState == WindowState.Maximized, maxHover }));
    }

    private async Task CheckStartupAsync()
    {
        try { await Task.Delay(TimeSpan.FromSeconds(45), lifetime.Token); }
        catch (OperationCanceledException) { return; }
        if (session.Test)
            Fail(new TimeoutException($"SELF-TEST TIMEOUT (connected={connected}, mode={mode})"));
        else if (!connected)
            Fail(new TimeoutException("Интерфейс не отвечает. Перезапустите Forest Farm."));
    }

    private async Task ConfirmStartupAsync(CoreWebView2 core)
    {
        while (!connected || mode == null ||
               await core.ExecuteScriptAsync("document.querySelector('#root')?.dataset.ready === 'true'") != "true")
            await Task.Delay(80, lifetime.Token);
        session.Log($"UI ready, mode={mode}");
        if (session.Screenshot is string path)
        {
            await Task.Delay(1100, lifetime.Token);
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            await using var png = File.Create(path);
            await core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, png);
            session.Log(path);
        }
        verified = true;
        Shutdown();
    }
}
