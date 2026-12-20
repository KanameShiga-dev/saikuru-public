$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @"
using System.IO;
using System.Runtime.InteropServices.ComTypes;
public class MediaWriter {
    public static void Write(object source, string path, int blocks) {
        IStream stream = (IStream)source;
        byte[] block = new byte[2048];
        using (var output = new FileStream(path, FileMode.CreateNew)) {
            for (int i = 0; i < blocks; i++) {
                stream.Read(block, block.Length, System.IntPtr.Zero);
                output.Write(block, 0, block.Length);
            }
        }
    }
}
"@
$iso = New-Object -ComObject IMAPI2FS.MsftFileSystemImage
$iso.FileSystemsToCreate = 3
$iso.VolumeName = 'CIDATA'
$source = (Get-Location).Path
$iso.Root.AddTree($source, $false)
$image = $iso.CreateResultImage()
[MediaWriter]::Write($image.ImageStream, (Join-Path (Split-Path $source) 'job.iso'), $image.TotalBlocks)
