using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

internal static class SetupLauncher
{
    [STAThread]
    private static int Main()
    {
        try
        {
            string executable = Assembly.GetExecutingAssembly().Location;
            string directory = Path.GetDirectoryName(executable);
            bool installed = string.Equals(Path.GetFileName(executable), "VIDEOENGINE.exe", StringComparison.OrdinalIgnoreCase);
            string script = Path.Combine(directory, "installer", installed ? "open.ps1" : "setup.ps1");
            if (!File.Exists(script))
                throw new FileNotFoundException("请完整解压安装包后再双击打开。缺少文件：" + script);
            string powershell = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), @"WindowsPowerShell\v1.0\powershell.exe");
            var start = new ProcessStartInfo(powershell, "-NoProfile -NoLogo -NonInteractive -STA -ExecutionPolicy Bypass -File \"" + script + "\"");
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.WorkingDirectory = directory;
            using (Process process = Process.Start(start))
            {
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception e)
        {
            MessageBox.Show(e.Message, "VIDEOENGINE", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
