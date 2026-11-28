"""Draw the app icon (a rounded square with sound-wave bars) with AppKit and write icon.png + icon.icns."""

import subprocess
import sys
import tempfile
from pathlib import Path

from AppKit import (NSBezierPath, NSBitmapImageRep, NSCalibratedRGBColorSpace, NSColor,
                    NSGradient, NSGraphicsContext, NSPNGFileType)

OUT = Path(__file__).resolve().parent


def draw(size: int) -> bytes:
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0)
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)

    s = size / 1024
    inset = 100 * s                       # macOS icon grid: art sits inside ~824 of 1024
    rect = ((inset, inset), (size - 2 * inset, size - 2 * inset))
    path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 185 * s, 185 * s)
    top = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.27, 0.62, 0.53, 1)
    bottom = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.13, 0.40, 0.35, 1)
    NSGradient.alloc().initWithStartingColor_endingColor_(bottom, top).drawInBezierPath_angle_(path, 90)

    NSColor.whiteColor().setFill()
    heights = [150, 330, 520, 380, 200]
    bar_w, gap = 72 * s, 52 * s
    total = len(heights) * bar_w + (len(heights) - 1) * gap
    x = (size - total) / 2
    for h in heights:
        h *= s
        bar = ((x, size / 2 - h / 2), (bar_w, h))
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bar, bar_w / 2, bar_w / 2).fill()
        x += bar_w + gap

    NSGraphicsContext.restoreGraphicsState()
    return bytes(rep.representationUsingType_properties_(NSPNGFileType, None))


def main():
    (OUT / "icon.png").write_bytes(draw(512))
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "icon.iconset"
        iconset.mkdir()
        for base in (16, 32, 128, 256, 512):
            (iconset / f"icon_{base}x{base}.png").write_bytes(draw(base))
            (iconset / f"icon_{base}x{base}@2x.png").write_bytes(draw(base * 2))
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(OUT / "icon.icns")], check=True)
    print("wrote icon.png and icon.icns", file=sys.stderr)


if __name__ == "__main__":
    main()
