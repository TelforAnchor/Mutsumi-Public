using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Windows.Forms;

internal static class Installer {
    [STAThread]
    static int Main(string[] args) {
        bool test = args.Length == 2 && args[0] == "--extract-to";
        string root = test ? Path.GetFullPath(args[1]) : Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Programs","MutsumiCompanionPublic");
        try {
            if (!test && MessageBox.Show("将若叶睦伴侣安装到\n"+root,"若叶睦伴侣",MessageBoxButtons.OKCancel)!=DialogResult.OK) return 0;
            Directory.CreateDirectory(root);
            string version="preview-"+Assembly.GetExecutingAssembly().ManifestModule.ModuleVersionId.ToString("N").Substring(0,12);
            string folder=Path.Combine(root,version);
            string stage=Path.Combine(root,Guid.NewGuid().ToString("N"));
            if (!Directory.Exists(folder)) {
                Directory.CreateDirectory(stage);
                using(Stream s=Assembly.GetExecutingAssembly().GetManifestResourceStream("companion.zip"))
                using(ZipArchive zip=new ZipArchive(s,ZipArchiveMode.Read)) {
                    foreach(ZipArchiveEntry entry in zip.Entries) {
                        string dest=Path.GetFullPath(Path.Combine(stage,entry.FullName));
                        if(!dest.StartsWith(stage+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
                        Directory.CreateDirectory(Path.GetDirectoryName(dest));
                        entry.ExtractToFile(dest);
                    }
                }
                Directory.Move(stage,folder);
            }
            if(test)return 0;
            string exe=Path.Combine(folder,"MutsumiCompanion.exe");
            dynamic shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            string shortcut=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs),"若叶睦伴侣公开版.lnk");
            dynamic link=shell.CreateShortcut(shortcut);
            link.TargetPath=exe;link.WorkingDirectory=folder;link.Save();
            Process.Start(new ProcessStartInfo(exe){WorkingDirectory=folder});
            return 0;
        }catch(Exception ex) {
            if(!test) MessageBox.Show(ex.Message,"安装失败");
            return 1;
        }
    }
}
