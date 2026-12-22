using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Effects;
using System.Windows.Media.Imaging;
using Microsoft.Win32;

namespace ParasiteEveRebornSetup
{
    public class App : Application
    {
        [STAThread]
        public static void Main(string[] args)
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072 | SecurityProtocolType.Tls12;
            if (args != null && args.Length > 0 &&
                (args[0].Equals("--uninstall", StringComparison.OrdinalIgnoreCase) ||
                 args[0].Equals("/uninstall", StringComparison.OrdinalIgnoreCase)))
            {
                string targetDir = args.Length > 1
                    ? args[1]
                    : Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
                RunUninstallPrompt(targetDir);
                return;
            }
            App app = new App();
            app.Run(new InstallerWindow());
        }

        private static void RunUninstallPrompt(string targetDir)
        {
            if (string.IsNullOrEmpty(targetDir) || !Directory.Exists(targetDir))
            {
                MessageBox.Show("Install folder not found:\n" + targetDir, "Parasite Eve Reborn - Uninstall",
                    MessageBoxButton.OK, MessageBoxImage.Information);
                return;
            }
            var res = MessageBox.Show(
                "Uninstall Parasite Eve Reborn from:\n" + targetDir + "\n\nThis will remove the game files, mods, and shortcuts.",
                "Parasite Eve Reborn - Uninstall",
                MessageBoxButton.YesNo,
                MessageBoxImage.Question);
            if (res != MessageBoxResult.Yes) return;

            try
            {
                string desktopLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Parasite Eve Reborn.lnk");
                if (File.Exists(desktopLnk)) File.Delete(desktopLnk);

                string programsDir = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                string startLnk = Path.Combine(programsDir, "Parasite Eve Reborn.lnk");
                if (File.Exists(startLnk)) File.Delete(startLnk);

                string startFolder = Path.Combine(programsDir, "Parasite Eve Reborn");
                if (Directory.Exists(startFolder)) Directory.Delete(startFolder, true);

                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall", true))
                {
                    if (key != null) key.DeleteSubKeyTree("ParasiteEveReborn", false);
                }

                // Self-delete install directory after process exits
                string cmd = "/c ping 127.0.0.1 -n 2 > nul & rmdir /s /q \"" + targetDir.TrimEnd('\\') + "\"";
                Process.Start(new ProcessStartInfo
                {
                    FileName = "cmd.exe",
                    Arguments = cmd,
                    WindowStyle = ProcessWindowStyle.Hidden,
                    CreateNoWindow = true,
                    UseShellExecute = false
                });
                MessageBox.Show("Parasite Eve Reborn has been uninstalled.", "Parasite Eve Reborn - Uninstall",
                    MessageBoxButton.OK, MessageBoxImage.Information);
            }
            catch (Exception ex)
            {
                MessageBox.Show("Uninstall encountered an error:\n" + ex.Message, "Parasite Eve Reborn - Uninstall",
                    MessageBoxButton.OK, MessageBoxImage.Error);
            }
        }
    }

    public class InstallerWindow : Window
    {
        private const string RepoApiUrl = "https://api.github.com/repos/angelicrequiem/ParasiteEveReborn/releases/latest";
        private const string RepoReleasesUrl = "https://github.com/angelicrequiem/ParasiteEveReborn/releases";

        private const string AssetCore = "ParasiteEveReborn-Core.zip";
        private const string AssetVoices = "ParasiteEveReborn-Voices.zip";
        private const string AssetHdBg = "ParasiteEveReborn-HD-Backgrounds.zip";
        private const string AssetHdTex = "ParasiteEveReborn-HD-Textures.zip";
        private const string AssetFmv = "ParasiteEveReborn-HD-FMVs.zip";

        private TextBox _installDirBox;
        private TextBox _disc1Box;
        private TextBox _disc2Box;
        private CheckBox _voicesCheck;
        private CheckBox _hdBgCheck;
        private CheckBox _hdTexCheck;
        private CheckBox _fmvCheck;
        private CheckBox _desktopShortcutCheck;
        private CheckBox _startMenuShortcutCheck;
        private CheckBox _launchAfterCheck;
        private ProgressBar _progressBar;
        private TextBlock _statusText;
        private TextBlock _detailText;
        private Button _installBtn;
        private Button _cancelBtn;
        private Button _browseDirBtn;
        private Button _browseDisc1Btn;
        private Button _browseDisc2Btn;

        private volatile bool _isInstalling = false;
        private volatile bool _cancelRequested = false;
        private bool _installFinished = false;
        private string _installedExePath = null;

        private static readonly Color BgDark = Color.FromRgb(12, 12, 16);
        private static readonly Color BgPanel = Color.FromRgb(19, 19, 26);
        private static readonly Color BgInput = Color.FromRgb(26, 26, 36);
        private static readonly Color BorderSubtle = Color.FromRgb(56, 38, 44);
        private static readonly Color AccentCrimson = Color.FromRgb(198, 40, 56);
        private static readonly Color AccentEmber = Color.FromRgb(235, 162, 68);
        private static readonly Color TextPrimary = Color.FromRgb(242, 238, 235);
        private static readonly Color TextMuted = Color.FromRgb(165, 158, 168);

        public InstallerWindow()
        {
            Title = "Parasite Eve Reborn - Web Installer";
            Width = 880;
            Height = 620;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            ResizeMode = ResizeMode.NoResize;
            WindowStyle = WindowStyle.None;
            AllowsTransparency = true;
            Background = Brushes.Transparent;

            BuildUi();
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
            catch
            {
                return null;
            }
        }

        private void SaveEmbeddedResource(string resourceName, string destPath)
        {
            try
            {
                Assembly asm = Assembly.GetExecutingAssembly();
                using (Stream s = asm.GetManifestResourceStream(resourceName))
                {
                    if (s == null) return;
                    Directory.CreateDirectory(Path.GetDirectoryName(destPath));
                    using (FileStream fs = new FileStream(destPath, FileMode.Create, FileAccess.Write))
                    {
                        s.CopyTo(fs);
                    }
                }
            }
            catch { }
        }

        private TextBlock MakeLabel(string text, double size = 11.5, bool muted = false, FontWeight? weight = null)
        {
            return new TextBlock
            {
                Text = text,
                FontSize = size,
                Foreground = new SolidColorBrush(muted ? TextMuted : TextPrimary),
                FontWeight = weight ?? FontWeights.Normal,
                FontFamily = new FontFamily("Segoe UI")
            };
        }

        private TextBox MakeTextBox(string initial)
        {
            return new TextBox
            {
                Text = initial,
                Height = 28,
                Padding = new Thickness(8, 4, 8, 4),
                FontSize = 11.5,
                Background = new SolidColorBrush(BgInput),
                Foreground = new SolidColorBrush(TextPrimary),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                VerticalContentAlignment = VerticalAlignment.Center,
                FontFamily = new FontFamily("Segoe UI")
            };
        }

        private Button MakeSecondaryButton(string text, double width = 76)
        {
            Button btn = new Button
            {
                Content = text,
                Width = width,
                Height = 28,
                Margin = new Thickness(6, 0, 0, 0),
                FontSize = 11.5,
                Background = new SolidColorBrush(Color.FromRgb(38, 30, 36)),
                Foreground = new SolidColorBrush(TextPrimary),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                Cursor = Cursors.Hand,
                FontFamily = new FontFamily("Segoe UI")
            };
            return btn;
        }

        private CheckBox MakeCheck(string text, bool isChecked, bool bold = false)
        {
            return new CheckBox
            {
                Content = text,
                IsChecked = isChecked,
                Foreground = new SolidColorBrush(TextPrimary),
                FontSize = 11.5,
                FontWeight = bold ? FontWeights.SemiBold : FontWeights.Normal,
                Margin = new Thickness(0, 3, 0, 3),
                Cursor = Cursors.Hand,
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
                Effect = new DropShadowEffect
                {
                    Color = Colors.Black,
                    BlurRadius = 22,
                    ShadowDepth = 0,
                    Opacity = 0.65
                }
            };

            Grid root = new Grid();
            root.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(250) });
            root.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

            // Left sidebar artwork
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
            // Subtle dark gradient scrim for crisp bottom branding
            sideGrid.Children.Add(new Border
            {
                Background = new LinearGradientBrush(
                    Color.FromArgb(40, 12, 10, 16),
                    Color.FromArgb(225, 10, 8, 12),
                    new Point(0.5, 0.0),
                    new Point(0.5, 1.0))
            });
            StackPanel sideBrand = new StackPanel
            {
                VerticalAlignment = VerticalAlignment.Bottom,
                Margin = new Thickness(18, 0, 18, 22)
            };
            TextBlock brandTitle = MakeLabel("PARASITE EVE", 20, false, FontWeights.Bold);
            brandTitle.Foreground = new SolidColorBrush(TextPrimary);
            sideBrand.Children.Add(brandTitle);
            TextBlock brandSub = MakeLabel("REBORN", 15, false, FontWeights.SemiBold);
            brandSub.Foreground = new SolidColorBrush(AccentEmber);
            brandSub.Margin = new Thickness(0, -2, 0, 8);
            sideBrand.Children.Add(brandSub);
            TextBlock brandDesc = MakeLabel("AI Voiced · HD Textures\nCGI FMVs · 60 FPS Ready", 11, true);
            brandDesc.LineHeight = 16;
            sideBrand.Children.Add(brandDesc);
            sideGrid.Children.Add(sideBrand);
            sideBorder.Child = sideGrid;
            Grid.SetColumn(sideBorder, 0);
            root.Children.Add(sideBorder);

            // Right content area
            Grid right = new Grid { Margin = new Thickness(24, 16, 24, 18) };
            right.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); // Title bar
            right.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) }); // Form
            right.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); // Progress + Buttons

            // Title bar (draggable)
            DockPanel header = new DockPanel { Margin = new Thickness(0, 0, 0, 10), Background = Brushes.Transparent };
            header.MouseLeftButtonDown += (s, e) => { if (e.ButtonState == MouseButtonState.Pressed) DragMove(); };

            Button closeBtn = new Button
            {
                Content = "✕",
                Width = 28,
                Height = 28,
                Background = Brushes.Transparent,
                Foreground = new SolidColorBrush(TextMuted),
                BorderThickness = new Thickness(0),
                FontSize = 13,
                Cursor = Cursors.Hand
            };
            closeBtn.Click += (s, e) => OnCancelClick();
            DockPanel.SetDock(closeBtn, Dock.Right);
            header.Children.Add(closeBtn);

            StackPanel titleStack = new StackPanel();
            titleStack.Children.Add(MakeLabel("Parasite Eve Reborn — Web Installer", 16.5, false, FontWeights.Bold));
            TextBlock subtitle = MakeLabel("Downloads the latest release & optional remaster packs from GitHub.", 11, true);
            subtitle.Margin = new Thickness(0, 2, 0, 0);
            titleStack.Children.Add(subtitle);
            header.Children.Add(titleStack);

            Grid.SetRow(header, 0);
            right.Children.Add(header);

            // Form body
            StackPanel form = new StackPanel { Margin = new Thickness(0, 4, 0, 8) };

            string defaultDir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Games", "Parasite Eve Reborn");

            form.Children.Add(MakeLabel("INSTALL FOLDER", 10.5, true, FontWeights.SemiBold));
            Grid dirRow = new Grid { Margin = new Thickness(0, 3, 0, 10) };
            dirRow.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            dirRow.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            _installDirBox = MakeTextBox(defaultDir);
            _browseDirBtn = MakeSecondaryButton("Browse...");
            _browseDirBtn.Click += BrowseDirClick;
            Grid.SetColumn(_installDirBox, 0);
            Grid.SetColumn(_browseDirBtn, 1);
            dirRow.Children.Add(_installDirBox);
            dirRow.Children.Add(_browseDirBtn);
            form.Children.Add(dirRow);

            // Discs section
            Border discCard = new Border
            {
                Background = new SolidColorBrush(BgPanel),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(8),
                Padding = new Thickness(12, 10, 12, 10),
                Margin = new Thickness(0, 0, 0, 10)
            };
            StackPanel discStack = new StackPanel();
            discStack.Children.Add(MakeLabel("YOUR PARASITE EVE (USA) DISC IMAGES  (optional — can set later)", 10, true, FontWeights.SemiBold));

            Grid d1Row = new Grid { Margin = new Thickness(0, 6, 0, 5) };
            d1Row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(52) });
            d1Row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            d1Row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            TextBlock d1Lbl = MakeLabel("Disc 1:", 11.5);
            d1Lbl.VerticalAlignment = VerticalAlignment.Center;
            _disc1Box = MakeTextBox("");
            _browseDisc1Btn = MakeSecondaryButton("Browse...");
            _browseDisc1Btn.Click += (s, e) => BrowseDisc(_disc1Box, "Select Parasite Eve (USA) Disc 1");
            Grid.SetColumn(d1Lbl, 0); Grid.SetColumn(_disc1Box, 1); Grid.SetColumn(_browseDisc1Btn, 2);
            d1Row.Children.Add(d1Lbl); d1Row.Children.Add(_disc1Box); d1Row.Children.Add(_browseDisc1Btn);
            discStack.Children.Add(d1Row);

            Grid d2Row = new Grid();
            d2Row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(52) });
            d2Row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            d2Row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            TextBlock d2Lbl = MakeLabel("Disc 2:", 11.5);
            d2Lbl.VerticalAlignment = VerticalAlignment.Center;
            _disc2Box = MakeTextBox("");
            _browseDisc2Btn = MakeSecondaryButton("Browse...");
            _browseDisc2Btn.Click += (s, e) => BrowseDisc(_disc2Box, "Select Parasite Eve (USA) Disc 2");
            Grid.SetColumn(d2Lbl, 0); Grid.SetColumn(_disc2Box, 1); Grid.SetColumn(_browseDisc2Btn, 2);
            d2Row.Children.Add(d2Lbl); d2Row.Children.Add(_disc2Box); d2Row.Children.Add(_browseDisc2Btn);
            discStack.Children.Add(d2Row);

            discCard.Child = discStack;
            form.Children.Add(discCard);

            // Packs section
            Border packCard = new Border
            {
                Background = new SolidColorBrush(BgPanel),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(8),
                Padding = new Thickness(12, 10, 12, 10),
                Margin = new Thickness(0, 0, 0, 8)
            };
            StackPanel packStack = new StackPanel();
            packStack.Children.Add(MakeLabel("OPTIONAL REMASTER PACKS", 10, true, FontWeights.SemiBold));
            _voicesCheck = MakeCheck("Gemini 3.8 Scene-Directed AI Voices  (~262 MB)", true, true);
            _hdBgCheck = MakeCheck("HD Upscaled Backgrounds — 8,194 textures  (~325 MB)", true);
            _hdTexCheck = MakeCheck("HD UI/TIM & 3D Model Textures — 184 CLUT-aware  (~25 MB)", true);
            _fmvCheck = MakeCheck("HD CGI FMV Cutscenes — 47 movies, 640×480  (~460 MB)", true);
            packStack.Children.Add(_voicesCheck);
            packStack.Children.Add(_hdBgCheck);
            packStack.Children.Add(_hdTexCheck);
            packStack.Children.Add(_fmvCheck);
            packCard.Child = packStack;
            form.Children.Add(packCard);

            // Shortcuts row
            WrapPanel optRow = new WrapPanel { Margin = new Thickness(2, 2, 0, 0) };
            _desktopShortcutCheck = MakeCheck("Desktop shortcut", true);
            _desktopShortcutCheck.Margin = new Thickness(0, 0, 18, 0);
            _startMenuShortcutCheck = MakeCheck("Start Menu shortcut", true);
            _startMenuShortcutCheck.Margin = new Thickness(0, 0, 18, 0);
            _launchAfterCheck = MakeCheck("Launch after install", true);
            optRow.Children.Add(_desktopShortcutCheck);
            optRow.Children.Add(_startMenuShortcutCheck);
            optRow.Children.Add(_launchAfterCheck);
            form.Children.Add(optRow);

            Grid.SetRow(form, 1);
            right.Children.Add(form);

            // Progress & action buttons
            StackPanel footer = new StackPanel();
            _statusText = MakeLabel("Ready to install Parasite Eve Reborn.", 11.5, false, FontWeights.SemiBold);
            _detailText = MakeLabel("Requires an internet connection to fetch release packs.", 10.5, true);
            _detailText.Margin = new Thickness(0, 2, 0, 6);

            _progressBar = new ProgressBar
            {
                Height = 8,
                Minimum = 0,
                Maximum = 100,
                Value = 0,
                Background = new SolidColorBrush(BgInput),
                Foreground = new SolidColorBrush(AccentCrimson),
                BorderThickness = new Thickness(0),
                Margin = new Thickness(0, 0, 0, 12)
            };

            DockPanel btnRow = new DockPanel();
            TextBlock linkText = MakeLabel("github.com/angelicrequiem/ParasiteEveReborn", 10.5, true);
            linkText.VerticalAlignment = VerticalAlignment.Center;
            linkText.Cursor = Cursors.Hand;
            linkText.MouseLeftButtonUp += (s, e) => { try { Process.Start(RepoReleasesUrl); } catch { } };
            DockPanel.SetDock(linkText, Dock.Left);
            btnRow.Children.Add(linkText);

            StackPanel actionBtns = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
            _cancelBtn = new Button
            {
                Content = "Cancel",
                Width = 92,
                Height = 34,
                Margin = new Thickness(0, 0, 10, 0),
                Background = new SolidColorBrush(Color.FromRgb(38, 30, 36)),
                Foreground = new SolidColorBrush(TextPrimary),
                BorderBrush = new SolidColorBrush(BorderSubtle),
                BorderThickness = new Thickness(1),
                Cursor = Cursors.Hand,
                FontSize = 12,
                FontFamily = new FontFamily("Segoe UI")
            };
            _cancelBtn.Click += (s, e) => OnCancelClick();

            _installBtn = new Button
            {
                Content = "Install",
                Width = 128,
                Height = 34,
                Background = new SolidColorBrush(AccentCrimson),
                Foreground = Brushes.White,
                BorderThickness = new Thickness(0),
                FontWeight = FontWeights.SemiBold,
                Cursor = Cursors.Hand,
                FontSize = 12.5,
                FontFamily = new FontFamily("Segoe UI")
            };
            _installBtn.Click += OnInstallClick;

            actionBtns.Children.Add(_cancelBtn);
            actionBtns.Children.Add(_installBtn);
            btnRow.Children.Add(actionBtns);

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

        private void BrowseDirClick(object sender, RoutedEventArgs e)
        {
            using (var dlg = new System.Windows.Forms.FolderBrowserDialog())
            {
                dlg.Description = "Choose install folder for Parasite Eve Reborn";
                dlg.SelectedPath = _installDirBox.Text;
                if (dlg.ShowDialog() == System.Windows.Forms.DialogResult.OK)
                {
                    _installDirBox.Text = dlg.SelectedPath;
                }
            }
        }

        private void BrowseDisc(TextBox target, string title)
        {
            OpenFileDialog dlg = new OpenFileDialog
            {
                Title = title,
                Filter = "PS1 Disc Images (*.bin;*.cue;*.chd)|*.bin;*.cue;*.chd|All files (*.*)|*.*"
            };
            if (dlg.ShowDialog() == true)
            {
                target.Text = dlg.FileName;
            }
        }

        private void OnCancelClick()
        {
            if (_isInstalling)
            {
                _cancelRequested = true;
                SetStatus("Cancelling...", "Waiting for current operation to stop.", _progressBar.Value);
            }
            else
            {
                Close();
            }
        }

        private void SetStatus(string status, string detail, double pct)
        {
            Dispatcher.BeginInvoke(new Action(() =>
            {
                _statusText.Text = status;
                _detailText.Text = detail;
                if (pct >= 0) _progressBar.Value = Math.Min(100, Math.Max(0, pct));
            }));
        }

        private void SetControlsEnabled(bool enabled)
        {
            Dispatcher.BeginInvoke(new Action(() =>
            {
                _installDirBox.IsEnabled = enabled;
                _disc1Box.IsEnabled = enabled;
                _disc2Box.IsEnabled = enabled;
                _browseDirBtn.IsEnabled = enabled;
                _browseDisc1Btn.IsEnabled = enabled;
                _browseDisc2Btn.IsEnabled = enabled;
                _voicesCheck.IsEnabled = enabled;
                _hdBgCheck.IsEnabled = enabled;
                _hdTexCheck.IsEnabled = enabled;
                _fmvCheck.IsEnabled = enabled;
                _desktopShortcutCheck.IsEnabled = enabled;
                _startMenuShortcutCheck.IsEnabled = enabled;
                _launchAfterCheck.IsEnabled = enabled;
                _installBtn.IsEnabled = enabled;
            }));
        }

        private void OnInstallClick(object sender, RoutedEventArgs e)
        {
            if (_installFinished)
            {
                if (_launchAfterCheck.IsChecked == true && !string.IsNullOrEmpty(_installedExePath) && File.Exists(_installedExePath))
                {
                    try
                    {
                        Process.Start(new ProcessStartInfo
                        {
                            FileName = _installedExePath,
                            WorkingDirectory = Path.GetDirectoryName(_installedExePath),
                            UseShellExecute = true
                        });
                    }
                    catch { }
                }
                Close();
                return;
            }

            string installDir = _installDirBox.Text.Trim();
            if (string.IsNullOrEmpty(installDir))
            {
                MessageBox.Show("Please select an install folder.", Title, MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }

            string disc1 = _disc1Box.Text.Trim();
            string disc2 = _disc2Box.Text.Trim();
            bool wantVoices = _voicesCheck.IsChecked == true;
            bool wantHdBg = _hdBgCheck.IsChecked == true;
            bool wantHdTex = _hdTexCheck.IsChecked == true;
            bool wantFmv = _fmvCheck.IsChecked == true;
            bool wantDesktop = _desktopShortcutCheck.IsChecked == true;
            bool wantStartMenu = _startMenuShortcutCheck.IsChecked == true;

            _isInstalling = true;
            _cancelRequested = false;
            SetControlsEnabled(false);

            Thread worker = new Thread(() => RunInstall(installDir, disc1, disc2, wantVoices, wantHdBg, wantHdTex, wantFmv, wantDesktop, wantStartMenu))
            {
                IsBackground = true
            };
            worker.Start();
        }

        private void RunInstall(string installDir, string disc1, string disc2,
                                bool wantVoices, bool wantHdBg, bool wantHdTex, bool wantFmv,
                                bool wantDesktop, bool wantStartMenu)
        {
            string tempDir = Path.Combine(Path.GetTempPath(), "ParasiteEveRebornSetup_" + Guid.NewGuid().ToString("N").Substring(0, 8));
            try
            {
                Directory.CreateDirectory(installDir);
                Directory.CreateDirectory(tempDir);

                SetStatus("Contacting GitHub Releases...", RepoApiUrl, 3);
                string json = DownloadString(RepoApiUrl);
                Dictionary<string, string> assets = ParseReleaseAssets(json);

                var plan = new List<Tuple<string, string, string>>();
                plan.Add(Tuple.Create("Core game & ReShade presets", AssetCore, installDir));
                if (wantVoices) plan.Add(Tuple.Create("AI Voice Pack (Gemini 3.8)", AssetVoices, installDir));
                if (wantHdBg) plan.Add(Tuple.Create("HD Backgrounds Pack", AssetHdBg, installDir));
                if (wantHdTex) plan.Add(Tuple.Create("HD UI/TIM & 3D Model Textures", AssetHdTex, installDir));
                if (wantFmv) plan.Add(Tuple.Create("HD CGI FMV Cutscenes", AssetFmv, installDir));

                // Check core asset exists before downloading anything
                if (!assets.ContainsKey(AssetCore))
                {
                    throw new InvalidOperationException(
                        "The latest GitHub release does not yet contain '" + AssetCore + "'.\n\n" +
                        "Upload the release zip packs to:\n" + RepoReleasesUrl);
                }

                double stepSpan = 85.0 / plan.Count;
                for (int i = 0; i < plan.Count; i++)
                {
                    if (_cancelRequested) throw new OperationCanceledException();
                    string label = plan[i].Item1;
                    string assetName = plan[i].Item2;
                    string dest = plan[i].Item3;
                    double basePct = 5.0 + i * stepSpan;

                    if (!assets.ContainsKey(assetName))
                    {
                        SetStatus("Skipping " + label, assetName + " not present on latest release.", basePct + stepSpan);
                        continue;
                    }

                    string zipPath = Path.Combine(tempDir, assetName);
                    DownloadFile(assets[assetName], zipPath, label, basePct, basePct + stepSpan * 0.72);
                    if (_cancelRequested) throw new OperationCanceledException();

                    SetStatus("Extracting " + label + "...", assetName, basePct + stepSpan * 0.75);
                    ExtractZipWithOverwrite(zipPath, dest);
                    try { File.Delete(zipPath); } catch { }
                }

                // Embedded icon & portable config
                string iconPath = Path.Combine(installDir, "parasite_eve.ico");
                SaveEmbeddedResource("parasite_eve.ico", iconPath);
                // Full install: write initial config to %APPDATA%\parasite-eve-pc if absent
                string appDataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "parasite-eve-pc");
                WriteFullInstallConfig(appDataDir, disc1, disc2, wantVoices, wantHdBg);

                string launcherExe = Path.Combine(installDir, "ParasiteEveReborn_Launcher.exe");
                string gameExe = Path.Combine(installDir, "parasite-eve-pc.exe");
                _installedExePath = File.Exists(launcherExe) ? launcherExe : gameExe;

                // Install self as Uninstall.exe + register in Windows Apps & Features (HKCU)
                string uninstallExe = Path.Combine(installDir, "Uninstall.exe");
                try { File.Copy(Assembly.GetExecutingAssembly().Location, uninstallExe, true); } catch { }
                RegisterUninstaller(installDir, uninstallExe, iconPath);

                if (wantDesktop) CreateShortcut(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Parasite Eve Reborn", _installedExePath, iconPath);
                if (wantStartMenu)
                {
                    string startFolder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Parasite Eve Reborn");
                    Directory.CreateDirectory(startFolder);
                    CreateShortcut(startFolder, "Parasite Eve Reborn", _installedExePath, iconPath);
                    CreateShortcut(startFolder, "Uninstall Parasite Eve Reborn", uninstallExe, iconPath, "--uninstall \"" + installDir + "\"");
                }

                _installFinished = true;
                _isInstalling = false;
                SetStatus("Installation complete!", "Parasite Eve Reborn is ready in " + installDir, 100);
                Dispatcher.BeginInvoke(new Action(() =>
                {
                    _installBtn.Content = "Finish";
                    _installBtn.IsEnabled = true;
                    _cancelBtn.Visibility = Visibility.Collapsed;
                }));
            }
            catch (OperationCanceledException)
            {
                _isInstalling = false;
                SetStatus("Installation cancelled.", "No further files were downloaded.", 0);
                SetControlsEnabled(true);
            }
            catch (Exception ex)
            {
                _isInstalling = false;
                SetStatus("Installation failed", ex.Message, 0);
                SetControlsEnabled(true);
                Dispatcher.BeginInvoke(new Action(() =>
                    MessageBox.Show(ex.Message, Title, MessageBoxButton.OK, MessageBoxImage.Error)));
            }
            finally
            {
                try { if (Directory.Exists(tempDir)) Directory.Delete(tempDir, true); } catch { }
            }
        }

        private string DownloadString(string url)
        {
            HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
            req.UserAgent = "ParasiteEveReborn-WebInstaller/1.2";
            req.Timeout = 20000;
            using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
            using (StreamReader sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
            {
                return sr.ReadToEnd();
            }
        }

        private Dictionary<string, string> ParseReleaseAssets(string json)
        {
            var dict = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            MatchCollection matches = Regex.Matches(
                json,
                "\"browser_download_url\"\\s*:\\s*\"(https://github\\.com/[^\"]+/([^\"/]+))\"");
            foreach (Match m in matches)
            {
                string url = m.Groups[1].Value;
                string name = Uri.UnescapeDataString(m.Groups[2].Value);
                if (!dict.ContainsKey(name)) dict[name] = url;
            }
            return dict;
        }

        private void DownloadFile(string url, string destPath, string label, double pctStart, double pctEnd)
        {
            HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
            req.UserAgent = "ParasiteEveReborn-WebInstaller/1.2";
            req.AllowAutoRedirect = true;
            req.Timeout = 30000;
            using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
            using (Stream src = resp.GetResponseStream())
            using (FileStream dst = new FileStream(destPath, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                long total = resp.ContentLength;
                byte[] buf = new byte[65536];
                long got = 0;
                int n;
                Stopwatch sw = Stopwatch.StartNew();
                while ((n = src.Read(buf, 0, buf.Length)) > 0)
                {
                    if (_cancelRequested) throw new OperationCanceledException();
                    dst.Write(buf, 0, n);
                    got += n;
                    if (sw.ElapsedMilliseconds >= 120)
                    {
                        sw.Restart();
                        double frac = total > 0 ? (double)got / total : 0.0;
                        string detail = total > 0
                            ? string.Format("{0:0.0} / {1:0.0} MB", got / 1048576.0, total / 1048576.0)
                            : string.Format("{0:0.0} MB downloaded", got / 1048576.0);
                        SetStatus("Downloading " + label + "...", detail, pctStart + (pctEnd - pctStart) * frac);
                    }
                }
            }
        }

        private void ExtractZipWithOverwrite(string zipPath, string destDir)
        {
            using (ZipArchive archive = ZipFile.OpenRead(zipPath))
            {
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    if (_cancelRequested) throw new OperationCanceledException();
                    string outPath = Path.GetFullPath(Path.Combine(destDir, entry.FullName));
                    if (!outPath.StartsWith(Path.GetFullPath(destDir), StringComparison.OrdinalIgnoreCase))
                        continue;
                    if (string.IsNullOrEmpty(entry.Name))
                    {
                        Directory.CreateDirectory(outPath);
                        continue;
                    }
                    Directory.CreateDirectory(Path.GetDirectoryName(outPath));
                    entry.ExtractToFile(outPath, true);
                }
            }
        }

        private void WriteFullInstallConfig(string userData, string disc1, string disc2, bool voicesOn, bool hdBgOn)
        {
            Directory.CreateDirectory(userData);

            if (voicesOn)
            {
                string sel = Path.Combine(userData, "pe_voices_selection.txt");
                if (!File.Exists(sel)) File.WriteAllText(sel, "pe1-ai-gemini", Encoding.ASCII);
            }

            string tomlPath = Path.Combine(userData, "parasite-eve.toml");
            if (!File.Exists(tomlPath))
            {
                string d1 = EscapeToml(disc1);
                string d2 = EscapeToml(disc2);
                StringBuilder sb = new StringBuilder();
                sb.AppendLine("# Parasite Eve Reborn preferences (auto-configured by Web Installer)");
                sb.AppendLine("[graphics]");
                sb.AppendLine("internal_resolution = 2");
                sb.AppendLine("fullscreen = false");
                sb.AppendLine("geometry_correction = true");
                sb.AppendLine("frame_interpolation = true");
                sb.AppendLine("antialiasing = true");
                sb.AppendLine("model_filtering = true");
                sb.AppendLine("widescreen = true");
                sb.AppendLine("dynamic_lighting = true");
                sb.AppendLine("vsync = 0");
                sb.AppendLine();
                sb.AppendLine("[audio]");
                sb.AppendLine("volume = 100");
                sb.AppendLine();
                sb.AppendLine("[discs]");
                sb.AppendLine("disc1 = \"" + d1 + "\"");
                sb.AppendLine("disc2 = \"" + d2 + "\"");
                sb.AppendLine();
                sb.AppendLine("[mods]");
                sb.AppendLine("hd_backgrounds = " + (hdBgOn ? "true" : "false"));
                sb.AppendLine();
                sb.AppendLine("[interface]");
                sb.AppendLine("show_fps = 0");
                File.WriteAllText(tomlPath, sb.ToString(), new UTF8Encoding(false));
            }
        }

        private string EscapeToml(string s)
        {
            return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"");
        }

        private void RegisterUninstaller(string installDir, string uninstallExe, string iconPath)
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\ParasiteEveReborn"))
                {
                    if (key == null) return;
                    key.SetValue("DisplayName", "Parasite Eve Reborn");
                    key.SetValue("DisplayVersion", "1.2.1");
                    key.SetValue("Publisher", "Parasite Eve Reborn");
                    key.SetValue("InstallLocation", installDir);
                    key.SetValue("DisplayIcon", iconPath);
                    key.SetValue("UninstallString", "\"" + uninstallExe + "\" --uninstall \"" + installDir + "\"");
                    key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                    key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                }
            }
            catch { }
        }

        private void CreateShortcut(string folder, string name, string targetExe, string iconPath, string arguments = null)
        {
            try
            {
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                dynamic shell = Activator.CreateInstance(shellType);
                string lnkPath = Path.Combine(folder, name + ".lnk");
                dynamic shortcut = shell.CreateShortcut(lnkPath);
                shortcut.TargetPath = targetExe;
                if (!string.IsNullOrEmpty(arguments)) shortcut.Arguments = arguments;
                shortcut.WorkingDirectory = Path.GetDirectoryName(targetExe);
                if (File.Exists(iconPath)) shortcut.IconLocation = iconPath;
                shortcut.Save();
            }
            catch { }
        }
    }
}
