$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$null = New-Item -ItemType Directory -Force "$PSScriptRoot/../build"
$stream = [System.IO.File]::Create("$PSScriptRoot/../build/forest.ico")
$writer = [System.IO.BinaryWriter]::new($stream)
$sizes = @(16, 24, 32, 48, 64, 128, 256)
$writer.Write([uint16]0)
$writer.Write([uint16]1)
$writer.Write([uint16]$sizes.Count)
$offset = 6 + 16 * $sizes.Count
$payload = [System.IO.MemoryStream]::new()
foreach ($size in $sizes) {
    $canvas = [System.Drawing.Bitmap]::new($size,$size)
    $g = [System.Drawing.Graphics]::FromImage($canvas)
    $g.SmoothingMode = 'AntiAlias'
    $g.ScaleTransform(($size/64),($size/64))
    $tile = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $tile.AddArc(1,1,25,25,180,90)
    $tile.AddArc(38,1,25,25,270,90)
    $tile.AddArc(38,38,25,25,0,90)
    $tile.AddArc(1,38,25,25,90,90)
    $tile.CloseFigure()
    $g.FillPath([System.Drawing.SolidBrush]::new([System.Drawing.ColorTranslator]::FromHtml('#FFDA18')), $tile)
    $ink = [System.Drawing.SolidBrush]::new([System.Drawing.ColorTranslator]::FromHtml('#121314'))
    $points = @(32,8, 45,27, 39,27, 50,39, 43,39, 54,51, 35,51, 35,56, 29,56, 29,51, 10,51, 21,39, 14,39, 25,27, 19,27)
    $poly = for ($i=0; $i -lt $points.Length; $i+=2) { [System.Drawing.Point]::new($points[$i],$points[$i+1]) }
    $g.FillPolygon($ink,[System.Drawing.Point[]]$poly)
    $start = $payload.Position
    $canvas.Save($payload,[System.Drawing.Imaging.ImageFormat]::Png)
    $writer.Write([byte]($size%256))
    $writer.Write([byte]($size%256))
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]32)
    $writer.Write([uint32]($payload.Position-$start))
    $writer.Write([uint32]($offset+$start))
    $g.Dispose()
    $canvas.Dispose()
    $tile.Dispose()
    $ink.Dispose()
}
$writer.Write($payload.ToArray())
$writer.Dispose()
$payload.Dispose()
