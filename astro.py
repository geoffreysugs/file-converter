"""天文與高位元深度影像：FITS、XISF、SER、相機 RAW、16/32-bit TIFF。

程式內的影像陣列一律是「最上面一列在前」，形狀為 (高, 寬) 或 (高, 寬, 3)。
"""
import re
import struct
import subprocess
import tempfile
import warnings
from pathlib import Path

import numpy as np

FITS = {"fits", "fit", "fts"}
RAW = {"cr2", "cr3", "nef", "arw", "dng", "raf", "orf", "rw2", "pef"}
ASTRO = FITS | {"xisf"}

BAYER = {"RGGB", "BGGR", "GRBG", "GBRG"}
# 影像翻轉或換格式後不再正確的關鍵字：結構、縮放、天球座標 (WCS)
DROP = re.compile(r"SIMPLE|BITPIX|NAXIS\d*|EXTEND|XTENSION|PCOUNT|GCOUNT|GROUPS|END|BZERO|BSCALE|BLANK|"
                  r"CHECKSUM|DATASUM|ROWORDER|COMMENT|HISTORY|CONTINUE|"
                  r"WCSAXES|C(RVAL|RPIX|DELT|ROTA|TYPE|UNIT)\d+|(CD|PC|PV)\d+_\d+|(A|B|AP|BP)_(ORDER|\d+_\d+)|"
                  r"LONPOLE|LATPOLE|RADESYS|PLTSOLVD|")


def native(a):
    return a.astype(a.dtype.newbyteorder("="), copy=False)


# ---------- 讀取 ----------
def read_fits(path):
    """回傳 [(影像, 關鍵字)]；資料立方體的每一層各算一張。"""
    from astropy.io import fits

    images = []
    with fits.open(path, memmap=False) as hdul:
        hdus = [h for h in hdul if h.is_image and h.header.get("NAXIS", 0) >= 2 and h.data is not None]
        # HST/JWST 類檔案另含誤差與品質層，只取科學影像
        hdus = [h for h in hdus if h.name == "SCI"] or hdus
        for h in hdus:
            data = native(h.data)
            header = {**dict(hdul[0].header), **dict(h.header)}
            keys = {k: v for k, v in header.items()
                    if not DROP.fullmatch(k) and isinstance(v, (str, int, float, bool))}
            pattern = str(header.get("BAYERPAT", "")).strip().upper()
            # FITS 慣例是由下往上存；相機原始檔沒註明時多半是由上往下
            order = str(header.get("ROWORDER", "TOP-DOWN" if pattern in BAYER else "BOTTOM-UP")).upper()
            if data.ndim > 2:
                data = data.reshape([n for n in data.shape[:-2] if n > 1] + list(data.shape[-2:]))
            if data.ndim == 3 and data.shape[0] == 3:
                planes = [np.moveaxis(data, 0, -1)]
            elif data.ndim == 3 and data.shape[2] == 3:
                planes = [data]
            else:
                planes = list(data.reshape(-1, *data.shape[-2:]))
            images += [(p if order.startswith("TOP") else p[::-1], keys) for p in planes]
    return images


def read_xisf(path):
    from xisf import XISF

    f = XISF(str(path))
    images = []
    for i, meta in enumerate(f.get_images_metadata()):
        a = native(f.read_image(i))
        a = a[..., 0] if a.ndim == 3 and a.shape[2] < 3 else a[..., :3]
        keys = {}
        for k, entries in meta.get("FITSKeywords", {}).items():
            if entries and not DROP.fullmatch(k):
                keys[k] = parse_value(entries[0].get("value", ""))
        images.append((a, keys))
    return images


def parse_value(text):
    text = str(text).strip()
    if text.startswith("'"):
        return text.strip("'").strip()
    if text in ("T", "F"):
        return text == "T"
    for kind in (int, float):
        try:
            return kind(text)
        except ValueError:
            pass
    return text


def read_tiff(path):
    import tifffile

    with tifffile.TiffFile(path) as t:
        page = t.pages[0]
        a = page.asarray()
        if page.planarconfig == 2 and a.ndim == 3:
            a = np.moveaxis(a, 0, -1)
        if page.photometric == 0:  # WhiteIsZero
            a = a.max() - a
    return native(a[..., 0] if a.ndim == 3 and a.shape[2] < 3 else a[..., :3])


def tiff_is_deep(path):
    """超過 8-bit 的 TIFF，Pillow 會讀不了或截斷亮度。"""
    import tifffile

    try:
        with tifffile.TiffFile(path) as t:
            page = t.pages[0]
            return page.photometric in (0, 1, 2) and page.dtype is not None and page.dtype.itemsize > 1
    except tifffile.TiffFileError:
        return False


# ---------- 顯示用處理 ----------
def debayer(a, keys):
    """彩色相機的單張原始檔（有 BAYERPAT）還原成彩色。"""
    pattern = str(keys.get("BAYERPAT", "")).strip().upper()
    if a.ndim != 2 or pattern not in BAYER or min(a.shape) < 4:
        return a
    import cv2

    dx, dy = int(keys.get("XBAYROFF", 0)) % 2, int(keys.get("YBAYROFF", 0)) % 2
    grid = [pattern[:2], pattern[2:]]
    pattern = "".join(grid[(y + dy) % 2][(x + dx) % 2] for y in (0, 1) for x in (0, 1))
    if a.dtype not in (np.uint8, np.uint16):
        a = (normalize(a) * 65535).astype(np.uint16)
    return cv2.cvtColor(np.ascontiguousarray(a), getattr(cv2, f"COLOR_Bayer{pattern}2RGB"))


def normalize(a):
    """依有效像素的最小、最大值縮放到 0–1，NaN 視為黑。"""
    a = a.astype(np.float32)
    good = np.isfinite(a)
    if not good.any():
        return np.zeros_like(a)
    lo, hi = float(a[good].min()), float(a[good].max())
    a = (a - lo) / (hi - lo) if hi > lo else np.zeros_like(a)
    return np.where(good, a, 0)


def linear(a):
    """保持原本亮度比例。"""
    if a.dtype in (np.uint8, np.uint16):
        return a.astype(np.float32) / np.iinfo(a.dtype).max
    if a.dtype.kind == "f":
        with np.errstate(invalid="ignore"):
            if np.nanmin(a) >= 0 and np.nanmax(a) <= 1:
                return np.nan_to_num(a.astype(np.float32))
    return normalize(a)


def mtf(m, x):
    """Midtones transfer function，與 PixInsight / Siril 的自動拉伸相同。"""
    return (m - 1) * x / ((2 * m - 1) * x - m)


def autostretch(a, background=0.25, clip=-2.8):
    """讓暗淡的星雲、星系可見；各色版獨立計算以中和背景偏色。"""
    x = normalize(a)
    channels = x[..., None] if x.ndim == 2 else x
    out = np.empty_like(channels)
    step = max(1, int((x.shape[0] * x.shape[1] / 2e6) ** 0.5))  # 統計值取樣即可
    raw = a[..., None] if a.ndim == 2 else a
    for c in range(channels.shape[2]):
        ch, valid = channels[..., c], np.isfinite(raw[..., c])
        sample = ch[::step, ::step][valid[::step, ::step]]
        if not sample.size:
            sample = np.zeros(1, np.float32)
        median = float(np.median(sample))
        spread = 1.4826 * float(np.median(np.abs(sample - median)))
        shadow = max(0.0, median + clip * spread)
        ch = np.clip((ch - shadow) / (1 - shadow), 0, 1) if shadow < 1 else ch
        level = (median - shadow) / (1 - shadow) if shadow < 1 else 0
        out[..., c] = mtf(mtf(background, level), ch) if 0 < level < background else ch
    return out[..., 0] if x.ndim == 2 else out


def to_8bit(a, stretch="linear"):
    x = autostretch(a) if stretch == "auto" else linear(a)
    return (np.clip(x, 0, 1) * 255 + 0.5).astype(np.uint8)


# ---------- 寫入 ----------
def save_fits(a, out, keys=None):
    from astropy.io import fits

    keys = keys or {}
    top_down = "BAYERPAT" in keys  # 翻轉會打亂 Bayer 排列
    a = a if top_down else a[::-1]
    if a.ndim == 3:
        a = np.moveaxis(a, -1, 0)
    if a.dtype == np.bool_ or a.dtype == np.float16:
        a = a.astype(np.float32)
    hdu = fits.PrimaryHDU(np.ascontiguousarray(a))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for k, v in keys.items():
            try:
                hdu.header[k] = v
            except ValueError:  # 非 ASCII 或 NaN，FITS 標頭不允許
                pass
        hdu.header["ROWORDER"] = "TOP-DOWN" if top_down else "BOTTOM-UP"
        hdu.writeto(out)


def save_xisf(a, out, keys):
    from xisf import XISF

    if a.dtype not in (np.uint8, np.uint16, np.uint32, np.float32, np.float64):
        a = a.astype(np.float32)
    words = {k: [{"value": ("T" if v else "F") if isinstance(v, bool) else f"'{v}'" if isinstance(v, str) else str(v),
                  "comment": ""}] for k, v in keys.items()}
    XISF.write(str(out), np.ascontiguousarray(a if a.ndim == 3 else a[..., None]),
               image_metadata={"FITSKeywords": words})


def save_tiff(a, out):
    """保留原始數值：整數存 8/16-bit，其餘存 32-bit 浮點。"""
    import tifffile

    if a.dtype not in (np.uint8, np.uint16):
        a = a.astype(np.float32)
    tifffile.imwrite(out, np.ascontiguousarray(a), photometric="rgb" if a.ndim == 3 else "minisblack",
                     compression="zlib")


def save_8bit(a, out):
    from PIL import Image

    Image.fromarray(np.ascontiguousarray(a)).save(out, **({"quality": 95} if out.suffix == ".jpg" else {}))


# ---------- 轉換 ----------
def convert_astro(src, kind, target, stem, result, stretch):
    """FITS / XISF → 圖片、互轉、標頭文字、表格 CSV。"""
    if target == "txt":
        return fits_header(src, result / f"{stem}.txt")
    if target == "csv":
        return fits_tables(src, stem, result)
    images = read_xisf(src) if kind == "xisf" else read_fits(src)
    if not images:
        raise ValueError("這個檔案沒有影像，可能是表格或光譜，請改轉 CSV")
    digits = len(str(len(images)))
    for i, (a, keys) in enumerate(images, 1):
        out = result / (f"{stem}.{target}" if len(images) == 1 else f"{stem}_{i:0{digits}}.{target}")
        if target == "fits":
            save_fits(a, out, keys)
        elif target == "xisf":
            save_xisf(a, out, keys)
        elif target == "tif":
            save_tiff(debayer(a, keys), out)
        else:
            save_8bit(to_8bit(debayer(a, keys), stretch), out)


def fits_header(src, out):
    from astropy.io import fits

    with fits.open(src) as hdul:
        parts = [f"=== HDU {i} {h.name} ===\n{h.header.tostring(sep=chr(10), endcard=False, padding=False)}"
                 for i, h in enumerate(hdul)]
    out.write_text("\n\n".join(parts) + "\n", encoding="utf-8")


def fits_tables(src, stem, result):
    from astropy.io import fits
    from astropy.table import Table

    tables = []
    with fits.open(src, memmap=False) as hdul:
        for i, h in enumerate(hdul):
            if isinstance(h, (fits.BinTableHDU, fits.TableHDU)) and not isinstance(h, fits.CompImageHDU):
                t = Table.read(h)
                t.convert_bytestring_to_unicode()
                for name in t.colnames:  # CSV 一格只能放一個值，陣列欄位以空白分隔
                    if t[name].ndim > 1 or t[name].dtype == object:
                        t[name] = [" ".join(map(str, np.ravel(v))) for v in t[name]]
                tables.append((i, t))
            elif h.is_image and h.header.get("NAXIS") == 1:  # 一維光譜
                tables.append((i, Table({"pixel": np.arange(1, len(h.data) + 1), "value": native(h.data)})))
    if not tables:
        raise ValueError("這個 FITS 沒有表格資料")
    for i, t in tables:
        name = f"{stem}.csv" if len(tables) == 1 else f"{stem}_{i}.csv"
        with open(result / name, "w", encoding="utf-8-sig", newline="") as f:
            t.write(f, format="ascii.csv")


def image_to_fits(src, out):
    """一般圖片 → FITS，盡量保留 16/32-bit。"""
    ext = src.suffix.lower()
    if ext in (".tif", ".tiff") and tiff_is_deep(src):
        return save_fits(read_tiff(src), out)
    if ext == ".png":
        import imagecodecs

        a = imagecodecs.png_decode(src.read_bytes())
        if a.dtype == np.uint16:
            if a.ndim == 3:
                a = a[..., 0] if a.shape[2] < 3 else a[..., :3]
            return save_fits(a, out)
    from PIL import Image, ImageOps
    import pillow_heif

    pillow_heif.register_heif_opener()
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        save_fits(np.asarray(im.convert("L" if im.mode in ("1", "L", "LA") else "RGB")), out)


def convert_raw(src, target, out):
    """相機 RAW。轉 FITS 時保留未解 Bayer 的原始值，供疊圖軟體使用。"""
    import rawpy

    with rawpy.imread(str(src)) as raw:
        if target == "fits":
            cfa = raw.raw_image_visible
            pattern = ""
            if cfa.ndim == 2 and raw.raw_pattern is not None and raw.raw_pattern.shape == (2, 2):
                pattern = "".join(chr(raw.color_desc[i]) for i in raw.raw_colors_visible[:2, :2].ravel())
            if pattern in BAYER:
                save_fits(cfa.copy(), out, {"BAYERPAT": pattern})
            else:  # X-Trans 等特殊排列：輸出線性彩色
                save_fits(raw.postprocess(use_camera_wb=True, output_bps=16, gamma=(1, 1), no_auto_bright=True), out)
        elif target == "tif":
            save_tiff(raw.postprocess(use_camera_wb=True, output_bps=16), out)
        else:
            save_8bit(raw.postprocess(use_camera_wb=True), out)


def convert_ser(src, target, out, ffmpeg, video_args, cancelled, progress):
    """SER 行星錄影 → MP4 / GIF。回傳 False 表示已取消。"""
    size = Path(src).stat().st_size
    with open(src, "rb") as f:
        head = f.read(178)
        if len(head) < 178 or not head.startswith(b"LUCAM"):
            raise ValueError("不是有效的 SER 檔")
        color, _, w, h, depth, count = struct.unpack("<6i", head[18:42])
        channels = 3 if color in (100, 101) else 1
        width = 2 if depth > 8 else 1
        if w <= 0 or h <= 0 or not 1 <= depth <= 16:
            raise ValueError("SER 標頭損毀")
        frame = w * h * channels * width
        count = min(count, (size - 178) // frame)
        if count < 1:
            raise ValueError("SER 裡沒有影格")

        fps = 30.0
        if size >= 178 + frame * count + 8 * count and count > 1:  # 檔尾有每格時間戳 (100 ns)
            f.seek(178 + frame * count)
            stamps = np.frombuffer(f.read(8 * count), "<i8")
            seconds = float(stamps[-1] - stamps[0]) / 1e7
            if seconds > 0:
                fps = min(max((count - 1) / seconds, 1), 60)

        dtype = np.dtype("u1")
        if width == 2:  # 各軟體對位元組順序旗標解讀不一，改看哪種讀法較平滑
            f.seek(178)
            data = f.read(frame)

            def roughness(d):
                x = np.frombuffer(data, d).reshape(h, w, channels).astype(np.float32)
                return float(np.abs(x[:, 2:] - x[:, :-2]).mean())

            dtype = np.dtype("<u2") if roughness("<u2") <= roughness(">u2") else np.dtype(">u2")

        pattern = {8: "RGGB", 9: "GRBG", 10: "GBRG", 11: "BGGR"}.get(color, "")
        if target == "gif":
            args = ["-filter_complex", "fps=12,scale='min(640,iw)':-1:flags=lanczos,split[a][b];"
                                       "[a]palettegen[p];[b][p]paletteuse"]
        else:
            args = ["-an", *video_args]
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen([ffmpeg, "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                     "-s", f"{w}x{h}", "-r", f"{fps:.4f}", "-i", "pipe:0", *args, str(out)],
                                    stdin=subprocess.PIPE, stderr=err, creationflags=subprocess.CREATE_NO_WINDOW)
            f.seek(178)
            stopped = False
            try:
                for i in range(count):
                    if cancelled():
                        stopped = True
                        proc.kill()
                        break
                    a = np.frombuffer(f.read(frame), dtype).reshape(h, w, channels)
                    if width == 2:
                        a = np.minimum(native(a).astype(np.uint32) * 255 // (2 ** depth - 1), 255).astype(np.uint8)
                    if channels == 1:
                        a = debayer(a[..., 0], {"BAYERPAT": pattern})
                        if a.ndim == 2:
                            a = np.repeat(a[..., None], 3, axis=2)
                    elif color == 101:
                        a = a[..., ::-1]
                    proc.stdin.write(a.tobytes())
                    if i % 10 == 0:
                        progress(min(i / count, 0.99))
                proc.stdin.close()
            except OSError:  # ffmpeg 提早結束，下面會讀出原因
                pass
            code = proc.wait()
            if stopped:
                return False
            if code:
                err.seek(0)
                raise ValueError(err.read().decode("utf-8", "replace").strip() or "ffmpeg 轉換失敗")
    return True
