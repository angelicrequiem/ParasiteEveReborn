using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Effects;
using System.Windows.Media.Imaging;

namespace ParasiteEveRebornLauncher
{
    public class App : Application
    {
        [STAThread]
        public static void Main()
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072 | SecurityProtocolType.Tls12;
            App app = new App();
            app.Run(new LauncherWindow());
        }
    }

    public class LauncherWindow : Window
    {
        private const string RepoApiUrl = "https://api.github.com/repos/angelicrequiem/ParasiteEveReborn/releases/latest";
        private const string RepoReleasesUrl = "https://github.com/angelicrequiem/ParasiteEveReborn/releases";
        private const string AssetCore = "ParasiteEveReborn-Core.zip";
        private const string DefaultVersion = "1.1.0";

        private readonly string _appDir;
        private readonly string _versionFile;
        private readonly string _gameExe;

        private TextBlock _installedVerText;
        private TextBlock _latestVerText;
        private TextBlock _statusText;
        private TextBlock _detailText;
        private TextBlock _notesText;
        private ProgressBar _progressBar;
        private Button _playBtn;
        private Button _updateBtn;
        private Button _checkBtn;

        private string _latestTag = null;
        private Dictionary<string, string> _latestAssets = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        private volatile bool _isBusy = false;

        private static readonly Color BgDark = Color.FromRgb(12, 12, 16);
        private static readonly Color BgPanel = Color.FromRgb(19, 19, 26);
        private static readonly Color BorderSubtle = Color.FromRgb(56, 38, 44);
        private static readonly Color AccentCrimson = Color.FromRgb(198, 40, 56);
        private static readonly Color AccentEmber = Color.FromRgb(235, 162, 68);
        private static readonly Color AccentGreen = Color.FromRgb(64, 178, 108);
        private static readonly Color TextPrimary = Color.FromRgb(242, 238, 235);
        private static readonly Color TextMuted = Color.FromRgb(165, 158, 168);

        public LauncherWindow()
        {
            _appDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            _versionFile = Path.Combine(_appDir, "version.txt");
            _gameExe = Path.Combine(_appDir, "parasite-eve-pc.exe");
            try { string old = Assembly.GetExecutingAssembly().Location + ".old"; if (File.Exists(old)) File.Delete(old); } catch { }

            Title = "Parasite Eve Reborn - Launcher";
            Width = 760;
            Height = 460;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            ResizeMode = ResizeMode.NoResize;
            WindowStyle = WindowStyle.None;
            AllowsTransparency = true;
            Background = Brushes.Transparent;

            BuildUi();
            Loaded += (s, e) => StartUpdateCheck();
        }

        private string ReadInstalledVersion()
        {
            try
            {
                if (File.Exists(_versionFile))
                {
                    string v = File.ReadAllText(_versionFile).Trim();
                    if (!string.IsNullOrEmpty(v)) return v.TrimStart('v', 'V');
                }
            }
            catch { }
            return DefaultVersion;
        }

        private BitmapImage LoadEmbeddedImage(string resourceName)
        {
            try
            {
                Assembly asm = Assembly.GetExecutingAssembly();
                using (Stream s = asm.GetManifestResourceStream(resourceName))
                {
                    if (s == null) return null;
                    BitmapImage bmp = new BitmapImage();
                    bmp.BeginInit();
                    bmp.CacheOption = BitmapCacheOption.OnLoad;
                    bmp.StreamSource = s;
                    bmp.EndInit();
                    bmp.Freeze();
                    return bmp;
                }
            }
            catch { return null; }
        }

        private TextBlock MakeLabel(string text, double size = 11.5, Color? color = null, FontWeight? weight = null)
        {
            return new TextBlock
            {
                Text = text,
                FontSize = size,
                Foreground = new SolidColorBrush(color ?? TextPrimary),
                FontWeight = weight ?? FontWeights.Normal,
                FontFamily = new FontFamily("Segoe UI")
            };
        }

        private void BuildUi()
        {
            Border outer = new Border
            {
                CornerRadius = new CornerRadius(12),
                Background = new SolidColorBrush(BgDark),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                Effect = new DropShadowEffect { Color = Colors.Black, BlurRadius = 22, ShadowDepth = 0, Opacity = 0.65 }
            };

            Grid root = new Grid();
            root.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(225) });
            root.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

            // Left sidebar
            Border sideBorder = new Border
            {
                CornerRadius = new CornerRadius(12, 0, 0, 12),
                ClipToBounds = true,
                Background = new SolidColorBrush(Color.FromRgb(20, 10, 14))
            };
            Grid sideGrid = new Grid();
            BitmapImage art = LoadEmbeddedImage("sidebar.bmp");
            if (art != null)
            {
                sideGrid.Children.Add(new Image
                {
                    Source = art,
                    Stretch = Stretch.UniformToFill,
                    HorizontalAlignment = HorizontalAlignment.Center,
                    VerticalAlignment = VerticalAlignment.Center
                });
            }
            sideGrid.Children.Add(new Border
            {
                Background = new LinearGradientBrush(
                    Color.FromArgb(40, 12, 10, 16),
                    Color.FromArgb(230, 10, 8, 12),
                    new Point(0.5, 0.0),
                    new Point(0.5, 1.0))
            });
            StackPanel sideBrand = new StackPanel { VerticalAlignment = VerticalAlignment.Bottom, Margin = new Thickness(16, 0, 16, 20) };
            sideBrand.Children.Add(MakeLabel("PARASITE EVE", 18, TextPrimary, FontWeights.Bold));
            TextBlock sub = MakeLabel("REBORN", 13.5, AccentEmber, FontWeights.SemiBold);
            sub.Margin = new Thickness(0, -2, 0, 6);
            sideBrand.Children.Add(sub);
            sideBrand.Children.Add(MakeLabel("HD Fonts · AI Voices\nCGI FMVs · CLUT HD", 10.5, TextMuted));
            sideGrid.Children.Add(sideBrand);
            sideBorder.Child = sideGrid;
            Grid.SetColumn(sideBorder, 0);
            root.Children.Add(sideBorder);

            // Right content
            Grid right = new Grid { Margin = new Thickness(24, 16, 24, 18) };
            right.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            right.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
            right.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

            // Draggable header
            DockPanel header = new DockPanel { Margin = new Thickness(0, 0, 0, 12), Background = Brushes.Transparent };
            header.MouseLeftButtonDown += (s, e) => { if (e.ButtonState == MouseButtonState.Pressed) DragMove(); };

            Button closeBtn = new Button
            {
                Content = "✕", Width = 28, Height = 28, Background = Brushes.Transparent,
                Foreground = new SolidColorBrush(TextMuted), BorderThickness = new Thickness(0),
                FontSize = 13, Cursor = Cursors.Hand
            };
            closeBtn.Click += (s, e) => { if (!_isBusy) Close(); };
            DockPanel.SetDock(closeBtn, Dock.Right);
            header.Children.Add(closeBtn);

            StackPanel titleStack = new StackPanel();
            titleStack.Children.Add(MakeLabel("Parasite Eve Reborn", 18, TextPrimary, FontWeights.Bold));
            titleStack.Children.Add(MakeLabel("Launcher & Auto-Updater", 11, TextMuted));
            header.Children.Add(titleStack);
            Grid.SetRow(header, 0);
            right.Children.Add(header);

            // Version card + release notes
            StackPanel body = new StackPanel();
            Border verCard = new Border
            {
                Background = new SolidColorBrush(BgPanel),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(8),
                Padding = new Thickness(14, 10, 14, 10),
                Margin = new Thickness(0, 0, 0, 10)
            };
            Grid verGrid = new Grid();
            verGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            verGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

            StackPanel leftVer = new StackPanel();
            leftVer.Children.Add(MakeLabel("INSTALLED VERSION", 9.5, TextMuted, FontWeights.SemiBold));
            _installedVerText = MakeLabel("v" + ReadInstalledVersion(), 15, TextPrimary, FontWeights.Bold);
            leftVer.Children.Add(_installedVerText);
            Grid.SetColumn(leftVer, 0);

            StackPanel rightVer = new StackPanel();
            rightVer.Children.Add(MakeLabel("LATEST RELEASE", 9.5, TextMuted, FontWeights.SemiBold));
            _latestVerText = MakeLabel("Checking...", 15, AccentEmber, FontWeights.Bold);
            rightVer.Children.Add(_latestVerText);
            Grid.SetColumn(rightVer, 1);

            verGrid.Children.Add(leftVer);
            verGrid.Children.Add(rightVer);
            verCard.Child = verGrid;
            body.Children.Add(verCard);

            Border notesCard = new Border
            {
                Background = new SolidColorBrush(BgPanel),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(8),
                Padding = new Thickness(14, 10, 14, 10),
                Height = 148
            };
            ScrollViewer sv = new ScrollViewer { VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
            _notesText = MakeLabel("Checking GitHub for the latest release notes...", 11, TextMuted);
            _notesText.TextWrapping = TextWrapping.Wrap;
            sv.Content = _notesText;
            notesCard.Child = sv;
            body.Children.Add(notesCard);

            Grid.SetRow(body, 1);
            right.Children.Add(body);

            // Footer: status, progress, buttons
            StackPanel footer = new StackPanel();
            _statusText = MakeLabel("Checking for updates...", 11.5, TextPrimary, FontWeights.SemiBold);
            _detailText = MakeLabel("github.com/angelicrequiem/ParasiteEveReborn", 10.5, TextMuted);
            _detailText.Margin = new Thickness(0, 2, 0, 6);
            _progressBar = new ProgressBar
            {
                Height = 6, Minimum = 0, Maximum = 100, Value = 0,
                Background = new SolidColorBrush(Color.FromRgb(26, 26, 36)),
                Foreground = new SolidColorBrush(AccentCrimson),
                BorderThickness = new Thickness(0),
                Margin = new Thickness(0, 0, 0, 12)
            };

            DockPanel btnRow = new DockPanel();
            TextBlock folderLink = MakeLabel("Open game folder", 10.5, TextMuted);
            folderLink.VerticalAlignment = VerticalAlignment.Center;
            folderLink.Cursor = Cursors.Hand;
            folderLink.MouseLeftButtonUp += (s, e) => { try { Process.Start("explorer.exe", _appDir); } catch { } };
            DockPanel.SetDock(folderLink, Dock.Left);
            btnRow.Children.Add(folderLink);

            StackPanel btns = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
            _checkBtn = new Button
            {
                Content = "Check Updates", Width = 104, Height = 34, Margin = new Thickness(0, 0, 8, 0),
                Background = new SolidColorBrush(Color.FromRgb(38, 30, 36)),
                Foreground = new SolidColorBrush(TextPrimary),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                Cursor = Cursors.Hand, FontSize = 11.5, FontFamily = new FontFamily("Segoe UI")
            };
            _checkBtn.Click += (s, e) => StartUpdateCheck();

            _updateBtn = new Button
            {
                Content = "Update Now", Width = 108, Height = 34, Margin = new Thickness(0, 0, 8, 0),
                Background = new SolidColorBrush(AccentEmber),
                Foreground = new SolidColorBrush(Color.FromRgb(20, 14, 10)),
                BorderThickness = new Thickness(0), FontWeight = FontWeights.SemiBold,
                Cursor = Cursors.Hand, FontSize = 12, FontFamily = new FontFamily("Segoe UI"),
                Visibility = Visibility.Collapsed
            };
            _updateBtn.Click += (s, e) => StartUpdate();

            _playBtn = new Button
            {
                Content = "Play", Width = 116, Height = 34,
                Background = new SolidColorBrush(AccentCrimson),
                Foreground = Brushes.White, BorderThickness = new Thickness(0),
                FontWeight = FontWeights.SemiBold, Cursor = Cursors.Hand,
                FontSize = 13, FontFamily = new FontFamily("Segoe UI")
            };
            _playBtn.Click += OnPlayClick;

            btns.Children.Add(_checkBtn);
            btns.Children.Add(_updateBtn);
            btns.Children.Add(_playBtn);
            btnRow.Children.Add(btns);

            footer.Children.Add(_statusText);
            footer.Children.Add(_detailText);
            footer.Children.Add(_progressBar);
            footer.Children.Add(btnRow);
            Grid.SetRow(footer, 2);
            right.Children.Add(footer);

            Grid.SetColumn(right, 1);
            root.Children.Add(right);
            outer.Child = root;
            Content = outer;
        }

        private void SetStatus(string status, string detail, double pct = -1)
        {
            Dispatcher.BeginInvoke(new Action(() =>
            {
                _statusText.Text = status;
                _detailText.Text = detail;
                if (pct >= 0) _progressBar.Value = Math.Min(100, Math.Max(0, pct));
            }));
        }

        private void OnPlayClick(object sender, RoutedEventArgs e)
        {
            if (_isBusy) return;
            if (!File.Exists(_gameExe))
            {
                MessageBox.Show("parasite-eve-pc.exe was not found in:\n" + _appDir + "\n\nRun ParasiteEveReborn_Setup.exe or click Update Now if an update is available.",
                    Title, MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }
            try
            {
                Process.Start(new ProcessStartInfo
                {
                    FileName = _gameExe,
                    WorkingDirectory = _appDir,
                    UseShellExecute = true
                });
                Close();
            }
            catch (Exception ex)
            {
                MessageBox.Show("Failed to launch game: " + ex.Message, Title, MessageBoxButton.OK, MessageBoxImage.Error);
            }
        }

        private static Version ParseSemver(string s)
        {
            if (string.IsNullOrEmpty(s)) return new Version(0, 0, 0);
            Match m = Regex.Match(s, @"(\d+)\.(\d+)(?:\.(\d+))?");
            if (!m.Success) return new Version(0, 0, 0);
            int maj = int.Parse(m.Groups[1].Value);
            int min = int.Parse(m.Groups[2].Value);
            int pat = m.Groups[3].Success ? int.Parse(m.Groups[3].Value) : 0;
            return new Version(maj, min, pat);
        }

        private void StartUpdateCheck()
        {
            if (_isBusy) return;
            _isBusy = true;
            _checkBtn.IsEnabled = false;
            _updateBtn.Visibility = Visibility.Collapsed;
            SetStatus("Checking for updates...", RepoApiUrl, 0);

            new Thread(() =>
            {
                try
                {
                    HttpWebRequest req = (HttpWebRequest)WebRequest.Create(RepoApiUrl);
                    req.UserAgent = "ParasiteEveReborn-Launcher/1.2";
                    req.Timeout = 15000;
                    string json;
                    using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                    using (StreamReader sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                        json = sr.ReadToEnd();

                    Match tagMatch = Regex.Match(json, "\"tag_name\"\\s*:\\s*\"([^\"]+)\"");
                    string tag = tagMatch.Success ? tagMatch.Groups[1].Value : "";
                    Match bodyMatch = Regex.Match(json, "\"body\"\\s*:\\s*\"((?:\\\\.|[^\"])*)\"");
                    string notes = bodyMatch.Success
                        ? Regex.Unescape(bodyMatch.Groups[1].Value).Replace("\r\n", "\n")
                        : "Latest release on GitHub.";

                    var assets = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                    MatchCollection am = Regex.Matches(json, "\"browser_download_url\"\\s*:\\s*\"(https://github\\.com/[^\"]+/([^\"/]+))\"");
                    foreach (Match m in am)
                    {
                        string url = m.Groups[1].Value;
                        string name = Uri.UnescapeDataString(m.Groups[2].Value);
                        if (!assets.ContainsKey(name)) assets[name] = url;
                    }

                    _latestTag = tag;
                    _latestAssets = assets;
                    Version cur = ParseSemver(ReadInstalledVersion());
                    Version lat = ParseSemver(tag);
                    bool newer = lat > cur && assets.ContainsKey(AssetCore);

                    Dispatcher.BeginInvoke(new Action(() =>
                    {
                        _latestVerText.Text = string.IsNullOrEmpty(tag) ? "Unknown" : tag;
                        _latestVerText.Foreground = new SolidColorBrush(newer ? AccentEmber : AccentGreen);
                        _notesText.Text = string.IsNullOrWhiteSpace(notes) ? "No release notes provided." : notes.Trim();
                        _notesText.Foreground = new SolidColorBrush(TextPrimary);
                        if (newer)
                        {
                            _updateBtn.Visibility = Visibility.Visible;
                            SetStatus("Update available: " + tag, "Click Update Now to install (saves & discs are preserved).", 0);
                        }
                        else
                        {
                            SetStatus("You are up to date!", "Installed v" + cur + " matches latest release.", 100);
                        }
                        _checkBtn.IsEnabled = true;
                        _isBusy = false;
                    }));
                }
                catch (Exception ex)
                {
                    Dispatcher.BeginInvoke(new Action(() =>
                    {
                        _latestVerText.Text = "Offline";
                        _latestVerText.Foreground = new SolidColorBrush(TextMuted);
                        _notesText.Text = "Could not check for updates:\n" + ex.Message + "\n\nYou can still launch the game with Play.";
                        SetStatus("Update check unavailable", "Playing offline.", 0);
                        _checkBtn.IsEnabled = true;
                        _isBusy = false;
                    }));
                }
            }) { IsBackground = true }.Start();
        }

        private void StartUpdate()
        {
            if (_isBusy || string.IsNullOrEmpty(_latestTag) || !_latestAssets.ContainsKey(AssetCore)) return;
            _isBusy = true;
            _checkBtn.IsEnabled = false;
            _updateBtn.IsEnabled = false;
            _playBtn.IsEnabled = false;

            string url = _latestAssets[AssetCore];
            string newTag = _latestTag;
            var updatePacks = new List<Tuple<string, string>>();
            updatePacks.Add(Tuple.Create("Core game", url));
            if (Directory.Exists(Path.Combine(_appDir, "mods", "hd_textures")) && _latestAssets.ContainsKey("ParasiteEveReborn-HD-Textures.zip"))
                updatePacks.Add(Tuple.Create("HD Textures", _latestAssets["ParasiteEveReborn-HD-Textures.zip"]));
            if (Directory.Exists(Path.Combine(_appDir, "voices")) && _latestAssets.ContainsKey("ParasiteEveReborn-Voices.zip"))
                updatePacks.Add(Tuple.Create("AI Voices", _latestAssets["ParasiteEveReborn-Voices.zip"]));

            new Thread(() =>
            {
                string tmpZip = Path.Combine(Path.GetTempPath(), "PEReborn_Update_" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".zip");
                try
                {
                    double span = 90.0 / updatePacks.Count;
                    for (int pIdx = 0; pIdx < updatePacks.Count; pIdx++)
                    {
                        string pLabel = updatePacks[pIdx].Item1;
                        string pUrl = updatePacks[pIdx].Item2;
                        double basePct = 5.0 + pIdx * span;

                        SetStatus("Downloading " + pLabel + " (" + newTag + ")...", pLabel, basePct);
                        HttpWebRequest req = (HttpWebRequest)WebRequest.Create(pUrl);
                        req.UserAgent = "ParasiteEveReborn-Launcher/1.2";
                        req.AllowAutoRedirect = true;
                        req.Timeout = 30000;
                        using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                        using (Stream src = resp.GetResponseStream())
                        using (FileStream dst = new FileStream(tmpZip, FileMode.Create, FileAccess.Write))
                        {
                            long total = resp.ContentLength;
                            byte[] buf = new byte[65536];
                            long got = 0;
                            int n;
                            Stopwatch sw = Stopwatch.StartNew();
                            while ((n = src.Read(buf, 0, buf.Length)) > 0)
                            {
                                dst.Write(buf, 0, n);
                                got += n;
                                if (sw.ElapsedMilliseconds >= 100)
                                {
                                    sw.Restart();
                                    double pct = total > 0 ? basePct + span * 0.70 * ((double)got / total) : basePct + span * 0.35;
                                    SetStatus("Downloading " + pLabel + " (" + newTag + ")...",
                                        string.Format("{0:0.0} / {1:0.0} MB", got / 1048576.0, total / 1048576.0), pct);
                                }
                            }
                        }

                        SetStatus("Installing " + pLabel + " (" + newTag + ")...", "Extracting files (preserving saves & config)...", basePct + span * 0.75);
                        string fullApp = Path.GetFullPath(_appDir);
                        using (ZipArchive archive = ZipFile.OpenRead(tmpZip))
                        {
                            foreach (ZipArchiveEntry entry in archive.Entries)
                            {
                                string outPath = Path.GetFullPath(Path.Combine(_appDir, entry.FullName));
                                if (!outPath.StartsWith(fullApp, StringComparison.OrdinalIgnoreCase)) continue;
                                if (string.IsNullOrEmpty(entry.Name)) { Directory.CreateDirectory(outPath); continue; }
                                if (outPath.EndsWith("pe_mods.ini", StringComparison.OrdinalIgnoreCase) && File.Exists(outPath)) continue;
                                if (outPath.EndsWith("parasite-eve.toml", StringComparison.OrdinalIgnoreCase) && File.Exists(outPath)) continue;
                                Directory.CreateDirectory(Path.GetDirectoryName(outPath));
                                if (string.Equals(outPath, Assembly.GetExecutingAssembly().Location, StringComparison.OrdinalIgnoreCase) && File.Exists(outPath))
                                {
                                    string old = outPath + ".old";
                                    try { if (File.Exists(old)) File.Delete(old); } catch { }
                                    File.Move(outPath, old);
                                }
                                entry.ExtractToFile(outPath, true);
                            }
                        }
                        try { if (File.Exists(tmpZip)) File.Delete(tmpZip); } catch { }
                    }

                    string cleanVer = newTag.TrimStart('v', 'V');
                    File.WriteAllText(_versionFile, cleanVer + "\r\n", Encoding.ASCII);

                    Dispatcher.BeginInvoke(new Action(() =>
                    {
                        _installedVerText.Text = "v" + cleanVer;
                        _latestVerText.Foreground = new SolidColorBrush(AccentGreen);
                        _updateBtn.Visibility = Visibility.Collapsed;
                        _updateBtn.IsEnabled = true;
                        _checkBtn.IsEnabled = true;
                        _playBtn.IsEnabled = true;
                        _isBusy = false;
                        SetStatus("Updated to " + newTag + "!", "Ready to play Parasite Eve Reborn.", 100);
                    }));
                }
                catch (Exception ex)
                {
                    Dispatcher.BeginInvoke(new Action(() =>
                    {
                        _updateBtn.IsEnabled = true;
                        _checkBtn.IsEnabled = true;
                        _playBtn.IsEnabled = true;
                        _isBusy = false;
                        SetStatus("Update failed", ex.Message, 0);
                        MessageBox.Show("Update failed:\n" + ex.Message, Title, MessageBoxButton.OK, MessageBoxImage.Error);
                    }));
                }
                finally
                {
                    try { if (File.Exists(tmpZip)) File.Delete(tmpZip); } catch { }
                }
            }) { IsBackground = true }.Start();
        }
    }
}
