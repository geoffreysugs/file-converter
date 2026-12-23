"""執行：.venv\\Scripts\\python -m unittest discover tests（不需要 Office）"""
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import tifffile
from astropy.io import fits
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))
from converter import Cancelled, Converter, ConvertError, targets_for  # noqa: E402

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def ffmpeg(*args):
    return subprocess.run([FFMPEG, "-hide_banner", "-y", *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stderr


def sky(h=120, w=160):
    """暗背景，左上角（顯示方向）有一顆亮星。"""
    a = np.random.default_rng(1).normal(1000, 20, (h, w))
    a[10:16, 20:26] = 60000
    return a.astype(np.uint16)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = Path(self._tmp.name)

    def conv(self, name, target, **kw):
        with Converter(**kw) as c:
            return c.convert(self.d / name, target, self.d / "out")

    def fits(self, data, name="m31.fits", **header):
        hdu = fits.PrimaryHDU(data)
        hdu.header.update(header)
        hdu.writeto(self.d / name)


class Fits(Base):
    def test_default_and_orientation(self):
        self.assertEqual(targets_for("a.FITS")[0], "png")
        self.fits(sky()[::-1])  # FITS 慣例由下往上
        a = np.asarray(Image.open(self.conv("m31.fits", "png")))
        self.assertGreater(a[12, 22], 250)
        self.assertLess(a[-12, 22], 150)

    def test_roworder_top_down(self):
        self.fits(sky(), ROWORDER="TOP-DOWN")
        self.assertGreater(np.asarray(Image.open(self.conv("m31.fits", "png")))[12, 22], 250)

    def test_stretch(self):
        self.fits(sky())
        auto = np.asarray(Image.open(self.conv("m31.fits", "png")))
        lin = np.asarray(Image.open(self.conv("m31.fits", "png", stretch="linear")))
        self.assertAlmostEqual(float(np.median(auto)), 64, delta=8)
        self.assertLess(np.median(lin), 6)

    def test_nan_negative_and_flat(self):
        a = sky().astype(np.float32) - 1000
        a[50:60] = np.nan
        self.fits(a)
        self.assertAlmostEqual(float(np.median(np.asarray(Image.open(self.conv("m31.fits", "jpg"))))), 64, delta=10)
        self.fits(np.zeros((20, 20), np.float32), "flat.fits")
        self.conv("flat.fits", "png")

    def test_rgb_and_cube(self):
        self.fits(np.stack([sky()] * 3))
        self.assertEqual(Image.open(self.conv("m31.fits", "png")).mode, "RGB")
        self.fits(np.stack([sky()] * 5), "cube.fits")
        self.assertEqual(len(list(self.conv("cube.fits", "png").iterdir())), 5)

    def test_bayer(self):
        a = np.full((40, 40), 100, np.uint16)
        a[::2, ::2] = 50000  # RGGB 的 R
        self.fits(a, BAYERPAT="RGGB")
        r, g, b = np.asarray(Image.open(self.conv("m31.fits", "png", stretch="linear")))[20, 20]
        self.assertGreater(r, 150)
        self.assertLess(max(g, b), 10)

    def test_compressed(self):
        self.fits(sky(), "a.fits.gz")
        self.assertEqual(self.conv("a.fits.gz", "png").name, "a.png")
        fits.CompImageHDU(sky()).writeto(self.d / "b.fits.fz")
        self.assertEqual(self.conv("b.fits.fz", "png").name, "b.png")

    def test_tiff_keeps_values(self):
        self.fits(sky()[::-1])
        np.testing.assert_array_equal(tifffile.imread(self.conv("m31.fits", "tif")), sky())

    def test_xisf_roundtrip(self):
        self.fits(sky()[::-1], OBJECT="M31", EXPTIME=300.5, CRPIX1=5.0)
        x = self.conv("m31.fits", "xisf")
        with Converter() as c:
            back = c.convert(x, "fits", self.d / "back")
            c.convert(x, "png", self.d / "back")
        with fits.open(back) as h:
            np.testing.assert_array_equal(h[0].data, sky()[::-1])
            self.assertEqual((h[0].header["OBJECT"], h[0].header["EXPTIME"]), ("M31", 300.5))
            self.assertNotIn("CRPIX1", h[0].header)

    def test_table_and_header(self):
        cols = [fits.Column("name", "5A", array=["a", "b"]), fits.Column("v", "2E", array=[[1, 2], [3, 4]])]
        fits.HDUList([fits.PrimaryHDU(), fits.BinTableHDU.from_columns(cols)]).writeto(self.d / "t.fits")
        self.assertEqual(self.conv("t.fits", "csv").read_text("utf-8-sig").split("\n")[1].strip(), "a,1.0 2.0")
        self.assertIn("TTYPE1", self.conv("t.fits", "txt").read_text("utf-8"))
        with self.assertRaisesRegex(ValueError, "沒有影像"):
            self.conv("t.fits", "png")


class Images(Base):
    def test_png_to_fits(self):
        a = np.zeros((30, 40, 3), np.uint8)
        a[0, 0] = (255, 10, 20)
        Image.fromarray(a).save(self.d / "p.png")
        data = fits.getdata(self.conv("p.png", "fits"))
        self.assertEqual(data.shape, (3, 30, 40))
        self.assertEqual(data[:, -1, 0].tolist(), [255, 10, 20])

    def test_16bit(self):
        Image.fromarray(sky()).save(self.d / "g.png")
        np.testing.assert_array_equal(fits.getdata(self.conv("g.png", "fits")), sky()[::-1])
        self.assertLess(np.asarray(Image.open(self.conv("g.png", "jpg")).convert("L"))[60, 80], 10)
        tifffile.imwrite(self.d / "f.tif", np.full((20, 20, 3), 0.5, np.float32), photometric="rgb")
        self.assertAlmostEqual(int(np.asarray(Image.open(self.conv("f.tif", "png")))[5, 5, 0]), 128, delta=1)

    def test_raw_dng(self):
        a = np.full((128, 128), 2000, np.uint16)
        a[::2, ::2] = 30000
        tifffile.imwrite(self.d / "r.dng", a, photometric="cfa", extratags=[
            (50706, "B", 4, (1, 4, 0, 0), True), (33421, "H", 2, (2, 2), True), (33422, "B", 4, (0, 1, 1, 2), True),
            (50708, "s", 0, "Test", True), (50717, "I", 1, 65535, True),
            (50721, "2i", 9, (1, 1, 0, 1, 0, 1, 0, 1, 1, 1, 0, 1, 0, 1, 0, 1, 1, 1), True)])
        for t in ("jpg", "png", "tif"):
            self.conv("r.dng", t)
        with fits.open(self.conv("r.dng", "fits")) as h:
            self.assertEqual(h[0].header["BAYERPAT"], "RGGB")
            self.assertEqual(int(h[0].data[0, 0]), 30000)


class Media(Base):
    def test_mp4_to_mp3(self):
        ffmpeg("-f", "lavfi", "-i", "testsrc=d=3:s=320x240", "-f", "lavfi", "-i", "sine=d=3", self.d / "影片.mp4")
        self.assertEqual(targets_for("影片.mp4")[0], "mp3")
        info = ffmpeg("-i", self.conv("影片.mp4", "mp3"))
        self.assertIn("Audio: mp3", info)
        self.assertNotIn("Video:", info)
        self.assertRegex(info, r"Duration: 00:00:0(2\.9|3\.)")

    def test_silent_video(self):
        ffmpeg("-f", "lavfi", "-i", "testsrc=d=1:s=320x240", self.d / "s.mp4")
        with self.assertRaisesRegex(ConvertError, "沒有聲音"):
            self.conv("s.mp4", "mp3")

    def ser(self, name, n=40, color=8, depth=12):
        frame = np.tile(np.linspace(0, 4095, 64, dtype="<u2"), (48, 1))
        head = b"LUCAM-RECORDER" + struct.pack("<7i", 0, color, 0, 64, 48, depth, n) + bytes(120) + bytes(16)
        stamps = np.arange(n, dtype="<i8") * 500_000  # 20 fps
        (self.d / name).write_bytes(head + frame.tobytes() * n + stamps.tobytes())

    def test_ser(self):
        self.ser("jup.ser")
        info = ffmpeg("-i", self.conv("jup.ser", "mp4"))
        self.assertIn("20 fps", info)
        self.assertIn("Duration: 00:00:02.00", info)
        self.assertGreater(Image.open(self.conv("jup.ser", "gif")).n_frames, 10)

    def test_cancel_leaves_nothing(self):
        self.ser("jup.ser")
        stop = threading.Event()
        stop.set()
        with self.assertRaises(Cancelled):
            self.conv("jup.ser", "mp4", cancel=stop)
        self.assertEqual(list((self.d / "out").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
