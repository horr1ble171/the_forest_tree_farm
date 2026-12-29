using System;
using System.IO;
using System.Linq;
using System.Security.AccessControl;
using System.Security.Principal;

namespace ForestFarm;

internal static class FixedRuntimeAccess
{
    // Microsoft requires AppContainer read/execute on unpackaged Fixed Version 120+ on Windows 10.
    // https://learn.microsoft.com/microsoft-edge/webview2/concepts/distribution#the-fixed-version-runtime-distribution-mode
    public static void Prepare(Session session, string directory)
    {
        var runtime = new DirectoryInfo(directory);
        try
        {
            for (DirectoryInfo? path = runtime; path != null; path = path.Parent)
                RejectLink(path);

            var permissions = runtime.GetAccessControl(AccessControlSections.Access);
            var rules = permissions.GetAccessRules(true, true, typeof(SecurityIdentifier))
                .Cast<FileSystemAccessRule>();
            const InheritanceFlags children = InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit;
            const FileSystemRights rights = FileSystemRights.ReadAndExecute;
            bool changed = false;
            foreach (string value in new[] { "S-1-15-2-2", "S-1-15-2-1" })
            {
                var sid = new SecurityIdentifier(value);
                if (rules.Any(rule => rule.IdentityReference.Equals(sid) &&
                    rule.AccessControlType == AccessControlType.Allow &&
                    (rule.FileSystemRights & rights) == rights &&
                    rule.InheritanceFlags == children && rule.PropagationFlags == PropagationFlags.None))
                    continue;
                permissions.AddAccessRule(new FileSystemAccessRule(sid, rights, children,
                    PropagationFlags.None, AccessControlType.Allow));
                changed = true;
            }
            if (!changed) return;
            // Validate every entry before applying the inheritable ACE to the payload folder.
            CheckEntries(runtime);
            runtime.SetAccessControl(permissions);
            session.Log("Windows 10: предоставлен доступ для чтения и запуска WebView2.");
        }
        catch (Exception ex)
        {
            session.Log($"Windows 10 WebView2 ACL: {ex}");
            throw new InvalidOperationException("Не удалось настроить доступ к WebView2 в папке пользователя.", ex);
        }
    }

    private static void CheckEntries(DirectoryInfo folder)
    {
        foreach (var entry in folder.EnumerateFileSystemInfos())
        {
            RejectLink(entry);
            if (entry is DirectoryInfo subfolder) CheckEntries(subfolder);
        }
    }

    private static void RejectLink(FileSystemInfo path)
    {
        if ((path.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new IOException($"Reparse point: {path.FullName}");
    }
}
