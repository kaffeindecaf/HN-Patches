using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Windows.Forms;
using Microsoft.Win32;

namespace KaffeinsPatchesInstaller
{
    internal static class InstallerLog
    {
        public const string RuntimeLogRelativePath = @"HelloNeighbor\Binaries\Win64\ue4ss\Mods\KaffeinsTitleMenu\kaffeins-patches.log";

        public static string InstallerLogPath
        {
            get
            {
                string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                if (string.IsNullOrWhiteSpace(localAppData))
                    localAppData = AppDomain.CurrentDomain.BaseDirectory;
                return Path.Combine(localAppData, "KaffeinsPatches", "installer.log");
            }
        }

        public static string GetRuntimeLogPath(string gameRoot)
        {
            if (string.IsNullOrWhiteSpace(gameRoot))
                return RuntimeLogRelativePath;
            return Path.Combine(gameRoot, RuntimeLogRelativePath);
        }

        public static void Write(string level, string message, Exception ex = null)
        {
            try
            {
                string logPath = InstallerLogPath;
                string dir = Path.GetDirectoryName(logPath);
                if (!string.IsNullOrEmpty(dir))
                    Directory.CreateDirectory(dir);

                string timestamp = DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ");
                string line = string.Format("{0} [INSTALLER] [{1}] {2}{3}",
                    timestamp,
                    level,
                    message,
                    Environment.NewLine);
                if (ex != null)
                {
                    line += ex.ToString() + Environment.NewLine;
                }
                File.AppendAllText(logPath, line);
            }
            catch
            {
                // Never let logging failures break install/uninstall.
            }
        }
    }

    internal static class GameLocator
    {
        public static string FindSteamRoot()
        {
            string[][] keys = new string[][] {
                new[] { "HKCU", @"Software\Valve\Steam", "SteamPath" },
                new[] { "HKLM", @"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath" },
                new[] { "HKLM", @"SOFTWARE\Valve\Steam", "InstallPath" }
            };
            foreach (var spec in keys)
            {
                try
                {
                    RegistryKey root = spec[0] == "HKCU" ? Registry.CurrentUser : Registry.LocalMachine;
                    using (var key = root.OpenSubKey(spec[1]))
                    {
                        if (key != null)
                        {
                            var val = key.GetValue(spec[2]) as string;
                            if (!string.IsNullOrWhiteSpace(val) && Directory.Exists(val))
                                return Path.GetFullPath(val);
                        }
                    }
                }
                catch { }
            }
            string def = @"C:\Program Files (x86)\Steam";
            return Directory.Exists(def) ? def : null;
        }

        public static List<string> FindSteamLibraries(string steamRoot)
        {
            var libs = new List<string>();
            if (string.IsNullOrEmpty(steamRoot)) return libs;
            libs.Add(steamRoot);

            string vdf = Path.Combine(steamRoot, "steamapps", "libraryfolders.vdf");
            if (File.Exists(vdf))
            {
                try
                {
                    string text = File.ReadAllText(vdf);
                    foreach (Match m in Regex.Matches(text, "\"path\"\\s*\"([^\"]+)\""))
                    {
                        string p = m.Groups[1].Value.Replace("\\\\", "\\");
                        if (Directory.Exists(p) && !libs.Exists(x => string.Equals(x, p, StringComparison.OrdinalIgnoreCase)))
                            libs.Add(p);
                    }
                }
                catch { }
            }
            return libs;
        }

        public static string FindHelloNeighborRoot(out string buildId)
        {
            buildId = null;
            string steamRoot = FindSteamRoot();
            var libs = FindSteamLibraries(steamRoot);
            foreach (string lib in libs)
            {
                string gameDir = Path.Combine(lib, "steamapps", "common", "Hello Neighbor");
                if (IsValidGameRoot(gameDir))
                {
                    buildId = ReadBuildId(Path.Combine(lib, "steamapps", "appmanifest_521890.acf"));
                    return gameDir;
                }
            }
            foreach (var drive in DriveInfo.GetDrives())
            {
                if (!drive.IsReady || drive.DriveType != DriveType.Fixed) continue;
                string[] guesses = {
                    Path.Combine(drive.RootDirectory.FullName, "SteamLibrary", "steamapps", "common", "Hello Neighbor"),
                    Path.Combine(drive.RootDirectory.FullName, "Program Files (x86)", "Steam", "steamapps", "common", "Hello Neighbor"),
                    Path.Combine(drive.RootDirectory.FullName, "Games", "Hello Neighbor")
                };
                foreach (var g in guesses)
                {
                    if (IsValidGameRoot(g)) return g;
                }
            }
            return null;
        }

        public static bool IsValidGameRoot(string dir)
        {
            if (string.IsNullOrWhiteSpace(dir)) return false;
            string exe = Path.Combine(dir, "HelloNeighbor", "Binaries", "Win64", "HelloNeighbor-Win64-Shipping.exe");
            return File.Exists(exe);
        }

        public static string ReadBuildId(string manifestPath)
        {
            if (!File.Exists(manifestPath)) return null;
            try
            {
                string text = File.ReadAllText(manifestPath);
                var m = Regex.Match(text, "\"buildid\"\\s*\"(\\d+)\"");
                return m.Success ? m.Groups[1].Value : null;
            }
            catch { return null; }
        }

    }

    internal static class InstallerCore
    {
        public static string Install(string gameRoot)
        {
            InstallerLog.Write("INFO", "Install started. target=" + gameRoot);
            string win64 = Path.Combine(gameRoot, "HelloNeighbor", "Binaries", "Win64");
            if (!Directory.Exists(win64))
            {
                var ex = new InvalidOperationException("HelloNeighbor\\Binaries\\Win64 not found in selected folder.");
                InstallerLog.Write("ERROR", "Install failed: missing Win64 directory for target=" + gameRoot, ex);
                throw ex;
            }

            var asm = Assembly.GetExecutingAssembly();
            using (Stream res = asm.GetManifestResourceStream("payload.zip"))
            {
                if (res == null)
                {
                    var ex = new InvalidOperationException("Embedded payload.zip is missing from installer.");
                    InstallerLog.Write("ERROR", "Install failed: missing embedded payload.zip", ex);
                    throw ex;
                }

                using (var archive = new ZipArchive(res, ZipArchiveMode.Read))
                {
                    int extracted = 0;
                    string fullWin64Prefix = Path.GetFullPath(win64) + Path.DirectorySeparatorChar;
                    string pak = Path.GetFullPath(Path.Combine(gameRoot, "HelloNeighbor", "Content", "Paks", "KaffeinsSteam_P.pak"));
                    string emotes = Path.Combine(Path.GetDirectoryName(pak), "KaffeinsEmotes_P.pak");
                    foreach (var entry in archive.Entries)
                    {
                        if (string.IsNullOrEmpty(entry.Name)) continue;
                        string destPath = Path.GetFullPath(Path.Combine(gameRoot, entry.FullName));
                        if (!destPath.StartsWith(fullWin64Prefix, StringComparison.OrdinalIgnoreCase)
                            && !destPath.Equals(emotes, StringComparison.OrdinalIgnoreCase)
                            && !destPath.Equals(pak, StringComparison.OrdinalIgnoreCase))
                        {
                            var ex = new InvalidOperationException("Unsafe archive entry path: " + entry.FullName);
                            InstallerLog.Write("ERROR", "Install aborted due to unsafe archive entry: " + entry.FullName, ex);
                            throw ex;
                        }
                        Directory.CreateDirectory(Path.GetDirectoryName(destPath));
                        entry.ExtractToFile(destPath, true);
                        extracted++;
                    }
                    string runtimeLog = InstallerLog.GetRuntimeLogPath(gameRoot);
                    string installerLog = InstallerLog.InstallerLogPath;
                    InstallerLog.Write("INFO", string.Format(
                        "Install completed. extracted={0} target={1} runtime_log={2}",
                        extracted, gameRoot, runtimeLog));
                    return string.Format(
                        "Installed {0} files into:\r\n{1}\r\n\r\nGame log (send this after playing):\r\n{2}\r\n\r\nInstaller log:\r\n{3}\r\n\r\nLaunch Hello Neighbor from Steam to use Kaffeins Patches!",
                        extracted, gameRoot, runtimeLog, installerLog);
                }
            }
        }

        public static string Uninstall(string gameRoot)
        {
            InstallerLog.Write("INFO", "Uninstall started. target=" + gameRoot);
            string pakPath = Path.Combine(gameRoot, "HelloNeighbor", "Content", "Paks", "KaffeinsSteam_P.pak");
            File.Delete(Path.Combine(Path.GetDirectoryName(pakPath), "KaffeinsEmotes_P.pak"));
            if (File.Exists(pakPath))
            {
                File.Delete(pakPath);
                InstallerLog.Write("INFO", "Deleted pak: " + pakPath);
            }
            string win64 = Path.Combine(gameRoot, "HelloNeighbor", "Binaries", "Win64");
            string modDir = Path.Combine(win64, "ue4ss", "Mods", "KaffeinsTitleMenu");
            if (Directory.Exists(modDir))
            {
                Directory.Delete(modDir, true);
                InstallerLog.Write("INFO", "Deleted mod dir: " + modDir);
            }

            string modsRoot = Path.Combine(win64, "ue4ss", "Mods");
            bool otherMods = false;
            if (Directory.Exists(modsRoot))
            {
                foreach (string d in Directory.GetDirectories(modsRoot))
                    otherMods = true;
            }
            string msg;
            if (!otherMods)
            {
                string dwm = Path.Combine(win64, "dwmapi.dll");
                if (File.Exists(dwm))
                {
                    File.Delete(dwm);
                    InstallerLog.Write("INFO", "Deleted dwmapi.dll: " + dwm);
                }
                string ue4ssDir = Path.Combine(win64, "ue4ss");
                if (Directory.Exists(ue4ssDir))
                {
                    Directory.Delete(ue4ssDir, true);
                    InstallerLog.Write("INFO", "Deleted ue4ss dir: " + ue4ssDir);
                }
                msg = "Uninstalled Kaffeins Patches and UE4SS cleanly. Game saves were untouched.";
            }
            else
            {
                msg = "Uninstalled KaffeinsTitleMenu. Kept UE4SS because other mods are installed.";
            }
            InstallerLog.Write("INFO", "Uninstall completed. result=" + msg + " installer_log=" + InstallerLog.InstallerLogPath);
            return msg + "\r\n\r\nInstaller log:\r\n" + InstallerLog.InstallerLogPath;
        }
    }

    internal sealed class InstallerForm : Form
    {
        private TextBox pathBox;
        private Label statusLabel;
        private Label pythonLabel;
        private TextBox logInfoBox;
        private Button installBtn;
        private Button uninstallBtn;

        public InstallerForm()
        {
            Text = "Kaffeins Patches Installer — Hello Neighbor";
            ClientSize = new Size(560, 360);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(24, 26, 32);
            ForeColor = Color.White;
            Font = new Font("Segoe UI", 9.5f);

            var title = new Label
            {
                Text = "KAFFEINS PATCHES — NATIVE MENU INSTALLER",
                Font = new Font("Segoe UI", 12.5f, FontStyle.Bold),
                Location = new Point(20, 16),
                AutoSize = true
            };
            var subtitle = new Label
            {
                Text = "Installs UE4SS + Kaffeins Patches native title menu, mod manager, patches, and multiplayer.",
                ForeColor = Color.Silver,
                Location = new Point(20, 44),
                AutoSize = true
            };

            var dirLabel = new Label
            {
                Text = "Hello Neighbor Steam Folder:",
                Location = new Point(20, 82),
                AutoSize = true
            };
            pathBox = new TextBox
            {
                Location = new Point(20, 104),
                Width = 430,
                BackColor = Color.FromArgb(36, 40, 48),
                ForeColor = Color.White,
                BorderStyle = BorderStyle.FixedSingle
            };
            var browseBtn = new Button
            {
                Text = "Browse...",
                Location = new Point(458, 102),
                Width = 82,
                Height = 26,
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.FromArgb(52, 58, 70),
                ForeColor = Color.White
            };
            browseBtn.Click += (s, e) => BrowseFolder();

            statusLabel = new Label
            {
                Location = new Point(20, 138),
                Size = new Size(520, 36),
                ForeColor = Color.LightGreen
            };
            pythonLabel = new Label
            {
                Location = new Point(20, 174),
                Size = new Size(520, 24),
                ForeColor = Color.LightSkyBlue
            };

            var logHeader = new Label
            {
                Text = "Log Files (copy & share after playing if anything goes wrong):",
                Location = new Point(20, 204),
                AutoSize = true,
                ForeColor = Color.Silver,
                Font = new Font("Segoe UI", 8.5f, FontStyle.Bold)
            };
            logInfoBox = new TextBox
            {
                Location = new Point(20, 224),
                Size = new Size(520, 62),
                Multiline = true,
                ReadOnly = true,
                WordWrap = true,
                BorderStyle = BorderStyle.FixedSingle,
                BackColor = Color.FromArgb(32, 35, 42),
                ForeColor = Color.Gainsboro,
                Font = new Font("Consolas", 8.0f)
            };

            installBtn = new Button
            {
                Text = "Install / Update",
                Location = new Point(20, 302),
                Width = 170,
                Height = 36,
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.FromArgb(46, 134, 86),
                ForeColor = Color.White,
                Font = new Font("Segoe UI", 10f, FontStyle.Bold)
            };
            installBtn.Click += (s, e) => RunInstall();

            uninstallBtn = new Button
            {
                Text = "Uninstall",
                Location = new Point(202, 302),
                Width = 120,
                Height = 36,
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.FromArgb(148, 52, 52),
                ForeColor = Color.White
            };
            uninstallBtn.Click += (s, e) => RunUninstall();

            var closeBtn = new Button
            {
                Text = "Close",
                Location = new Point(450, 302),
                Width = 90,
                Height = 36,
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.FromArgb(52, 58, 70),
                ForeColor = Color.White
            };
            closeBtn.Click += (s, e) => Close();

            Controls.AddRange(new Control[] { title, subtitle, dirLabel, pathBox, browseBtn, statusLabel, pythonLabel, logHeader, logInfoBox, installBtn, uninstallBtn, closeBtn });
            pathBox.TextChanged += (s, e) => UpdateLogPathsDisplay();
            DetectEnvironment();
        }

        private void UpdateLogPathsDisplay()
        {
            string dir = pathBox.Text.Trim();
            string runtimeLog = InstallerLog.GetRuntimeLogPath(dir);
            logInfoBox.Text = string.Format(
                "Game log:      {0}\r\nInstaller log: {1}",
                runtimeLog,
                InstallerLog.InstallerLogPath);
        }

        private void DetectEnvironment()
        {
            string buildId;
            string found = GameLocator.FindHelloNeighborRoot(out buildId);
            if (!string.IsNullOrEmpty(found))
            {
                pathBox.Text = found;
                string buildNote = string.IsNullOrEmpty(buildId)
                    ? "Steam build unknown"
                    : (buildId == "4340169" ? "Steam build 4340169 (Verified)" : "Steam build " + buildId + " (target: 4340169)");
                statusLabel.ForeColor = Color.LightGreen;
                statusLabel.Text = "Auto-detected Hello Neighbor!  " + buildNote;
                InstallerLog.Write("INFO", "Auto-detected game root=" + found + " build_id=" + (buildId ?? "unknown"));
            }
            else
            {
                statusLabel.ForeColor = Color.Khaki;
                statusLabel.Text = "Could not auto-detect Hello Neighbor. Click Browse to select your Hello Neighbor folder.";
                InstallerLog.Write("WARN", "Could not auto-detect Hello Neighbor installation.");
            }

            pythonLabel.ForeColor = Color.LightSkyBlue;
            pythonLabel.Text = "Python is bundled with the mod and removed with it.";
            UpdateLogPathsDisplay();
        }

        private void BrowseFolder()
        {
            using (var dlg = new FolderBrowserDialog())
            {
                dlg.Description = "Select your Hello Neighbor install folder (contains HelloNeighbor\\Binaries\\Win64)";
                if (dlg.ShowDialog() == DialogResult.OK)
                {
                    pathBox.Text = dlg.SelectedPath;
                    if (GameLocator.IsValidGameRoot(dlg.SelectedPath))
                    {
                        statusLabel.ForeColor = Color.LightGreen;
                        statusLabel.Text = "Valid Hello Neighbor installation selected.";
                        InstallerLog.Write("INFO", "User selected valid game root=" + dlg.SelectedPath);
                    }
                    else
                    {
                        statusLabel.ForeColor = Color.Salmon;
                        statusLabel.Text = "HelloNeighbor-Win64-Shipping.exe not found in that folder.";
                        InstallerLog.Write("WARN", "User selected invalid folder=" + dlg.SelectedPath);
                    }
                    UpdateLogPathsDisplay();
                }
            }
        }

        private void RunInstall()
        {
            string dir = pathBox.Text.Trim();
            if (!GameLocator.IsValidGameRoot(dir))
            {
                InstallerLog.Write("WARN", "GUI install blocked: invalid folder=" + dir);
                MessageBox.Show("Please select a valid Hello Neighbor Steam folder first.", "Invalid Folder", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            try
            {
                string msg = InstallerCore.Install(dir);
                MessageBox.Show(msg, "Kaffeins Patches Installed", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            catch (Exception ex)
            {
                InstallerLog.Write("ERROR", "GUI install failed for target=" + dir, ex);
                MessageBox.Show(
                    "Install failed:\r\n" + ex.Message + "\r\n\r\nFull details written to:\r\n" + InstallerLog.InstallerLogPath,
                    "Error",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
            }
        }

        private void RunUninstall()
        {
            string dir = pathBox.Text.Trim();
            if (!GameLocator.IsValidGameRoot(dir))
            {
                InstallerLog.Write("WARN", "GUI uninstall blocked: invalid folder=" + dir);
                MessageBox.Show("Please select your Hello Neighbor folder first.", "Invalid Folder", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            try
            {
                string msg = InstallerCore.Uninstall(dir);
                MessageBox.Show(msg, "Kaffeins Patches Uninstalled", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            catch (Exception ex)
            {
                InstallerLog.Write("ERROR", "GUI uninstall failed for target=" + dir, ex);
                MessageBox.Show(
                    "Uninstall failed:\r\n" + ex.Message + "\r\n\r\nFull details written to:\r\n" + InstallerLog.InstallerLogPath,
                    "Error",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
            }
        }
    }

    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            AppDomain.CurrentDomain.UnhandledException += (s, e) =>
            {
                var ex = e.ExceptionObject as Exception;
                InstallerLog.Write("CRASH", "Unhandled AppDomain exception (terminating=" + e.IsTerminating + ")", ex);
            };
            Application.ThreadException += (s, e) =>
            {
                InstallerLog.Write("CRASH", "Unhandled WinForms thread exception", e.Exception);
                MessageBox.Show(
                    "Unexpected installer error:\r\n" + e.Exception.Message + "\r\n\r\nFull traceback written to:\r\n" + InstallerLog.InstallerLogPath,
                    "Installer Crash",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
            };

            InstallerLog.Write("INFO", "Installer launched. args=" + string.Join(" ", args));

            if (args.Length > 0)
            {
                string mode = null;
                string target = null;
                for (int i = 0; i < args.Length; i++)
                {
                    if (args[i] == "--install") mode = "install";
                    else if (args[i] == "--uninstall") mode = "uninstall";
                    else if (args[i] == "--target" && i + 1 < args.Length) target = args[++i];
                }
                if (mode != null)
                {
                    try
                    {
                        if (string.IsNullOrEmpty(target))
                        {
                            string b;
                            target = GameLocator.FindHelloNeighborRoot(out b);
                        }
                        if (string.IsNullOrEmpty(target) || !GameLocator.IsValidGameRoot(target))
                        {
                            InstallerLog.Write("ERROR", "CLI " + mode + " failed: Hello Neighbor folder not found. target=" + (target ?? "<null>"));
                            Console.Error.WriteLine("Hello Neighbor folder not found.");
                            return 2;
                        }
                        string result = mode == "install" ? InstallerCore.Install(target) : InstallerCore.Uninstall(target);
                        Console.WriteLine(result);
                        return 0;
                    }
                    catch (Exception ex)
                    {
                        InstallerLog.Write("CRASH", "CLI " + mode + " threw exception for target=" + (target ?? "<null>"), ex);
                        Console.Error.WriteLine("Failed: " + ex.Message);
                        Console.Error.WriteLine("See log: " + InstallerLog.InstallerLogPath);
                        return 1;
                    }
                }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new InstallerForm());
            return 0;
        }
    }
}
