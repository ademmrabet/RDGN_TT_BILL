$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

$assetDirectory = Join-Path $PSScriptRoot '..\assets'
$assetDirectory = [System.IO.Path]::GetFullPath($assetDirectory)
New-Item -ItemType Directory -Force -Path $assetDirectory | Out-Null
$bitmap = New-Object System.Drawing.Bitmap(256, 256, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
$graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$graphics.Clear([System.Drawing.Color]::Transparent)

function New-RoundedPath([System.Drawing.Rectangle]$rectangle, [int]$radius) {
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $diameter = $radius * 2
    $path.AddArc($rectangle.X, $rectangle.Y, $diameter, $diameter, 180, 90)
    $path.AddArc($rectangle.Right - $diameter, $rectangle.Y, $diameter, $diameter, 270, 90)
    $path.AddArc($rectangle.Right - $diameter, $rectangle.Bottom - $diameter, $diameter, $diameter, 0, 90)
    $path.AddArc($rectangle.X, $rectangle.Bottom - $diameter, $diameter, $diameter, 90, 90)
    $path.CloseFigure()
    return $path
}

$backgroundPath = New-RoundedPath ([System.Drawing.Rectangle]::new(8, 8, 240, 240)) 54
$background = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
    [System.Drawing.Rectangle]::new(8, 8, 240, 240),
    [System.Drawing.Color]::FromArgb(11, 145, 136),
    [System.Drawing.Color]::FromArgb(7, 82, 100),
    45
)
$graphics.FillPath($background, $backgroundPath)

$paperPath = New-RoundedPath ([System.Drawing.Rectangle]::new(51, 36, 144, 168)) 14
$graphics.FillPath([System.Drawing.Brushes]::White, $paperPath)
$linePen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(110, 135, 148), 9)
$linePen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
$linePen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
$graphics.DrawLine($linePen, 77, 101, 155, 101)
$graphics.DrawLine($linePen, 77, 119, 172, 119)
$graphics.DrawLine($linePen, 77, 137, 129, 137)

$graphics.FillEllipse((New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 242, 164, 74))), 121, 123, 86, 86)
$phonePath = New-Object System.Drawing.Drawing2D.GraphicsPath
$phonePath.StartFigure()
$phonePath.AddBezier(143, 145, 139, 149, 140, 155, 145, 162)
$phonePath.AddBezier(145, 162, 153, 175, 166, 188, 179, 195)
$phonePath.AddBezier(179, 195, 185, 198, 190, 196, 194, 191)
$phonePath.AddLine(200, 183, 186, 170)
$phonePath.AddLine(178, 178, 168, 172)
$phonePath.AddBezier(168, 172, 163, 168, 159, 163, 156, 157)
$phonePath.AddLine(164, 150, 151, 137)
$phonePath.CloseFigure()
$graphics.FillPath([System.Drawing.Brushes]::White, $phonePath)

$iconPath = Join-Path $assetDirectory 'tt_bills_logo.ico'
$pngStream = New-Object System.IO.MemoryStream
$bitmap.Save($pngStream, [System.Drawing.Imaging.ImageFormat]::Png)
$pngBytes = $pngStream.ToArray()
$pngStream.Dispose()
$stream = [System.IO.File]::Create($iconPath)
$writer = New-Object System.IO.BinaryWriter($stream)
$writer.Write([UInt16]0)                 # ICONDIR reserved
$writer.Write([UInt16]1)                 # ICO image type
$writer.Write([UInt16]1)                 # image count
$writer.Write([Byte]0)                   # 256 px width is encoded as zero
$writer.Write([Byte]0)                   # 256 px height is encoded as zero
$writer.Write([Byte]0)                   # palette count
$writer.Write([Byte]0)                   # reserved
$writer.Write([UInt16]1)                 # color planes
$writer.Write([UInt16]32)                # bits per pixel
$writer.Write([UInt32]$pngBytes.Length)  # PNG payload size
$writer.Write([UInt32]22)                # payload offset after headers
$writer.Write($pngBytes)
$writer.Dispose()
$stream.Dispose()
$graphics.Dispose()
$bitmap.Dispose()
$background.Dispose()
$backgroundPath.Dispose()
$paperPath.Dispose()
$phonePath.Dispose()
$linePen.Dispose()
