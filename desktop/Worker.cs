using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading.Channels;
using System.Threading.Tasks;

namespace ForestFarm;

internal sealed class Worker(Session session) : IDisposable
{
    private readonly Process process = new();
    private readonly Channel<string> commands = Channel.CreateUnbounded<string>(
        new UnboundedChannelOptions { SingleReader = true, SingleWriter = true });
    private Task? exited;
    private Task? writer;

    public void Start(Action<string> receive, Action<int> onExit)
    {
        string folder = Path.Combine(session.App, "worker");
        string script = Path.Combine(folder, "main.py");
        string python = Path.Combine(session.App, "python", "python.exe");
        if (!File.Exists(python) || !File.Exists(script))
            throw new FileNotFoundException("Не найдены компоненты Python. Загрузите Forest Farm повторно.");
        var utf8 = new UTF8Encoding(false);
        var startup = new ProcessStartInfo(python)
        {
            ArgumentList = { "-B", "-X", "utf8", "-u", script, "--desktop" },
            WorkingDirectory = folder,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = utf8,
            StandardOutputEncoding = utf8,
            StandardErrorEncoding = utf8
        };
        if (session.Test) startup.ArgumentList.Add("--desktop-test");
        startup.Environment["FOREST_FARM_DATA"] = session.Data;
        process.StartInfo = startup;
        process.OutputDataReceived += (_, e) => { if (!string.IsNullOrEmpty(e.Data)) receive(e.Data); };
        process.ErrorDataReceived += (_, e) => { if (e.Data is not null) session.Log($"python: {e.Data}"); };
        process.Start();
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
        session.Log($"Python PID {process.Id}");
        writer = WriteCommandsAsync();
        exited = process.WaitForExitAsync();
        WatchExit();

        async void WatchExit()
        {
            await exited;
            session.Log($"Python exit {process.ExitCode}");
            onExit(process.ExitCode);
        }
    }

    public void Send(string json) => commands.Writer.TryWrite(json);

    private async Task WriteCommandsAsync()
    {
        try
        {
            using var input = process.StandardInput;
            await foreach (string line in commands.Reader.ReadAllAsync().ConfigureAwait(false))
                await input.WriteLineAsync(line).ConfigureAwait(false);
        }
        catch (IOException ex) { session.Log($"stdin: {ex.Message}"); }
    }

    public async Task<bool> ShutdownAsync()
    {
        if (exited is null) return true;
        Send("""{"type":"shutdown"}""");
        commands.Writer.TryComplete();
        try
        {
            await Task.WhenAll(exited, writer!).WaitAsync(TimeSpan.FromSeconds(5));
            return process.ExitCode == 0;
        }
        catch (TimeoutException)
        {
            session.Log("Python не завершился за 5 секунд.");
            return false;
        }
    }

    public void Dispose()
    {
        commands.Writer.TryComplete();
        try
        {
            if (!process.HasExited)
            {
                process.Kill(entireProcessTree: true);
                process.WaitForExit(1500);
            }
        }
        catch (InvalidOperationException) { } // Process was never started or has already stopped.
        catch (System.ComponentModel.Win32Exception ex) { session.Log(ex.ToString()); }
        process.Dispose();
    }
}
