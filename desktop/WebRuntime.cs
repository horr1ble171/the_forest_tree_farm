#if PORTABLE_EXE
using System;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace ForestFarm;

internal sealed partial class MainWindow
{
    // Microsoft's uninstalled Fixed Version runtime is needed only if the
    // existing system WebView2 cannot be used. No service or installer.
    private const string WebVersion = "159.0.4402.78";
    private const string WebCab = "https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/bedba21e-005c-4139-81c2-3d01146d4940/Microsoft.WebView2.FixedVersionRuntime.159.0.4402.78.x64.cab";
    private const string WebDigest = "D54077F554CD2C9091184320396A4264DC21507C21C5985B487287AB9840682A";
    private const long WebBytes = 437108272;
    private Task<string>? preparation;

    private static bool HasRuntime(string folder) =>
        File.Exists(Path.Combine(folder, "msedgewebview2.exe")) &&
        File.Exists(Path.Combine(folder, "msedge.dll"));

    private async Task<string> GetWebRuntimeAsync()
    {
        string root = Path.Combine(session.Data, "Runtime");
        string runtime = Path.Combine(root, WebVersion);
        if (HasRuntime(runtime)) return runtime;

        var accent = new SolidColorBrush(Color.FromRgb(255, 218, 24));
        var title = new TextBlock { Text = "FOREST FARM", FontSize = 30,
            FontWeight = FontWeights.Bold, Foreground = accent };
        var status = new TextBlock { Text = "Подготовка WebView2…", FontSize = 17,
            Foreground = Brushes.White, Margin = new Thickness(0, 20, 0, 12) };
        var bar = new ProgressBar { Height = 6, Width = 480, Maximum = 100, Foreground = accent,
            Background = Brushes.DimGray, BorderThickness = new Thickness(0) };
        var note = new TextBlock { Text = "Загрузка с сайта Microsoft нужна только при первом запуске.",
            Foreground = Brushes.LightGray, FontSize = 14, Margin = new Thickness(0, 10, 0, 20) };
        var cancel = new Button { Content = "Отмена", Padding = new Thickness(20, 8, 20, 8),
            BorderThickness = new Thickness(0), HorizontalAlignment = HorizontalAlignment.Left,
            Background = accent, Foreground = Brushes.Black };
        cancel.Click += (_, _) => Shutdown();
        frame.Child = new StackPanel { HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center, Children = { title, status, bar, note, cancel } };

        var progress = new Progress<int>(value =>
        {
            bar.Value = value;
            bar.IsIndeterminate = value == 100;
            status.Text = value == 100 ? "Проверка и подготовка WebView2…"
                : $"Загрузка WebView2 · 417 МБ · {value}%";
        });
        session.Log("Подготовка резервной версии WebView2 от Microsoft.");
        preparation = PrepareRuntimeAsync(root, runtime, progress, lifetime.Token);
        try { return await preparation; }
        catch (Exception ex) when (!closing)
        {
            session.Log(ex.ToString());
            throw new InvalidOperationException("Не удалось подготовить WebView2. Проверьте подключение " +
                "к интернету и наличие 1,5 ГБ свободного места, затем запустите Forest Farm ещё раз.", ex);
        }
        finally { preparation = null; }
    }

    private static async Task<string> PrepareRuntimeAsync(string root, string runtime,
        IProgress<int> progress, CancellationToken token)
    {
        Directory.CreateDirectory(root);
        if (Directory.Exists(runtime) && !HasRuntime(runtime))
            Directory.Move(runtime, runtime + "-incomplete-" + Guid.NewGuid().ToString("N"));
        var stage = Directory.CreateDirectory(Path.Combine(root, "prepare-" + Guid.NewGuid().ToString("N")));
        try
        {
            string cab = Path.Combine(stage.FullName, "runtime.cab");
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(token);
            timeout.CancelAfter(TimeSpan.FromMinutes(30));
            using var http = new HttpClient { Timeout = TimeSpan.FromMinutes(2) };
            using var response = await http.GetAsync(WebCab, HttpCompletionOption.ResponseHeadersRead,
                timeout.Token).ConfigureAwait(false);
            response.EnsureSuccessStatusCode();
            if (response.Content.Headers.ContentLength is long length && length != WebBytes)
                throw new InvalidDataException("Unexpected WebView2 package length.");
            await using (var stream = await response.Content.ReadAsStreamAsync(timeout.Token).ConfigureAwait(false))
            await using (var file = new FileStream(cab, FileMode.CreateNew, FileAccess.Write,
                FileShare.None, 131072, FileOptions.Asynchronous))
            using (var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256))
            {
                var buffer = new byte[131072];
                int read, previous = -1;
                while ((read = await stream.ReadAsync(buffer, timeout.Token).ConfigureAwait(false)) > 0)
                {
                    if (file.Position + read > WebBytes) throw new InvalidDataException("Oversized WebView2 package.");
                    await file.WriteAsync(buffer.AsMemory(0, read), timeout.Token).ConfigureAwait(false);
                    hash.AppendData(buffer, 0, read);
                    int value = (int)(file.Position * 100 / WebBytes);
                    if (value != previous) progress.Report(previous = value);
                }
                if (file.Position != WebBytes || Convert.ToHexString(hash.GetHashAndReset()) != WebDigest)
                    throw new InvalidDataException("WebView2 integrity check failed.");
            }

            // Only expand the exact Microsoft CAB pinned above, in a fresh directory.
            var start = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "expand.exe"))
            {
                ArgumentList = { "-F:*", cab, stage.FullName },
                UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = stage.FullName
            };
            token.ThrowIfCancellationRequested();
            using var expand = Process.Start(start) ?? throw new IOException("Cannot start expand.exe.");
            await expand.WaitForExitAsync().ConfigureAwait(false);
            token.ThrowIfCancellationRequested();
            string expanded = Path.Combine(stage.FullName, $"Microsoft.WebView2.FixedVersionRuntime.{WebVersion}.x64");
            if (expand.ExitCode != 0 || !HasRuntime(expanded))
                throw new InvalidDataException("WebView2 extraction failed.");
            Directory.Move(expanded, runtime);
            return runtime;
        }
        finally
        {
            try { stage.Delete(recursive: true); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
        }
    }
}
#endif
