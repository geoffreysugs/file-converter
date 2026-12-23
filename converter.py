"""檔案轉換核心。也可當指令使用：python converter.py 檔案... --to pdf [--out 資料夾]"""
import argparse
import csv
import io
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import warnings
from pathlib import Path

import numpy as np

import astro

warnings.filterwarnings("ignore", category=FutureWarning)

WORD = {"docx", "doc", "rtf", "odt", "txt", "html", "htm"}
EXCEL = {"xlsx", "xls", "xlsm", "ods", "csv"}
PPT = {"pptx", "ppt", "odp"}
IMAGE = {"jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff", "ico", "heic", "heif", "avif"}
VIDEO = {"mp4", "mkv", "mov", "avi", "webm", "wmv", "flv", "m4v", "mpg", "mpeg", "ts", "3gp"}
AUDIO = {"mp3", "wav", "m4a", "aac", "flac", "ogg", "opus", "wma"}

AUDIO_OUT = ["mp3", "wav", "m4a", "flac", "ogg"]
VIDEO_OUT = ["mp4", "mkv", "mov", "webm", "avi"]
ALIAS = {"jpeg": "jpg", "tiff": "tif", "htm": "html", "heif": "heic"}

AUDIO_ARGS = {
    "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
    "wav": ["-c:a", "pcm_s16le"],
    "m4a": ["-c:a", "aac", "-b:a", "192k"],
    "flac": ["-c:a", "flac"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "6"],
}
H264 = ["-c:v", "libx264", "-crf", "20", "-preset", "medium", "-pix_fmt", "yuv420p",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
VIDEO_ARGS = {
    "mp4": H264 + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"],
    "mov": H264 + ["-c:a", "aac", "-b:a", "192k"],
    "mkv": H264 + ["-c:a", "aac", "-b:a", "192k"],
    "avi": H264 + ["-c:a", "libmp3lame", "-q:a", "2"],
    "webm": ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-cpu-used", "4",
             "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "128k"],
}


class ConvertError(Exception):
    """訊息可直接顯示給使用者的錯誤。"""


class Cancelled(Exception):
    pass


PACKED_FITS = re.compile(r"\.(fits|fit|fts)\.(gz|fz)$|\.fz$", re.I)


def ext_of(path):
    """副檔名；壓縮的 .fits.gz、.fits.fz 視為 fits。"""
    if PACKED_FITS.search(Path(path).name):
        return "fits"
    return Path(path).suffix.lower().lstrip(".")


def stem_of(path):
    name = PACKED_FITS.sub("", Path(path).name)
    return name if name != Path(path).name else Path(path).stem


def targets_for(path):
    """這個檔案可以轉成哪些格式，第一個是預設值。"""
    ext = ext_of(path)
    if ext in WORD:
        out = ["pdf", "docx", "txt", "rtf", "html", "odt"]
    elif ext in EXCEL:
        out = ["pdf", "xlsx", "csv"]
    elif ext in PPT:
        out = ["pdf", "pptx", "png", "jpg"]
    elif ext == "pdf":
        out = ["docx", "txt", "png", "jpg"]
    elif ext in IMAGE:
        out = ["jpg", "png", "webp", "pdf", "gif", "bmp", "tif", "ico", "fits"]
        if ext == "gif":
            out.append("mp4")
    elif ext in VIDEO:
        out = ["mp3", "mp4"] + VIDEO_OUT[1:] + ["gif"] + AUDIO_OUT[1:]
    elif ext in AUDIO:
        out = list(AUDIO_OUT)
    elif ext in astro.FITS:
        return ["png", "jpg", "tif", "xisf", "csv", "txt"]
    elif ext == "xisf":
        out = ["png", "jpg", "tif", "fits"]
    elif ext in astro.RAW:
        out = ["jpg", "png", "tif", "fits"]
    elif ext == "ser":
        out = ["mp4", "gif"]
    else:
        return []
    return [t for t in out if t != ALIAS.get(ext, ext)]


def read_text(path):
    data = Path(path).read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "cp950", "mbcs"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace")


def is_encrypted(path):
    """先檢查密碼，否則 Office 會在看不見的視窗裡等使用者輸入而卡住。"""
    import msoffcrypto

    with open(path, "rb") as f:
        try:
            return bool(msoffcrypto.OfficeFile(f).is_encrypted())
        except Exception:  # 純文字、ODF 等 msoffcrypto 不認得的格式
            return False


def unique(path):
    """不覆蓋既有檔案：a.pdf 已存在就用 a (1).pdf。"""
    candidate, n = path, 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return candidate


class Converter:
    """在同一個執行緒中建立、使用並 close()；Office 會在整批檔案間重複使用。"""

    def __init__(self, cancel=None, stretch="auto"):
        self.stretch = stretch  # FITS / XISF 轉 PNG、JPG 的亮度："auto" 自動拉伸，"linear" 維持原樣
        self.cancel = cancel or threading.Event()
        self._apps = {}
        self._com = False
        self._excel_proc = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def convert(self, src, target, out_dir=None, progress=lambda fraction: None):
        """轉換一個檔案，回傳產生的檔案（多頁或多工作表時為資料夾）。"""
        src = Path(src).resolve()
        if not src.is_file():
            raise ConvertError("找不到檔案")
        if target not in targets_for(src):
            raise ConvertError(f"不支援 {ext_of(src) or '此格式'} → {target}")
        out_dir = Path(out_dir) if out_dir else src.parent
        out_dir.mkdir(parents=True, exist_ok=True)

        # 先寫到暫存資料夾，成功才搬過去，失敗或取消不會留下半成品
        with tempfile.TemporaryDirectory(prefix="converter-", ignore_cleanup_errors=True) as tmp:
            work, result = Path(tmp) / "work", Path(tmp) / "out"
            work.mkdir()
            result.mkdir()
            self._run(src, target, work, result, progress)
            files = sorted(result.iterdir())
            if not files:
                raise ConvertError("沒有產生任何檔案")
            if len(files) == 1:
                dest = unique(out_dir / f"{stem_of(src)}.{target}")
                shutil.move(files[0], dest)
            else:
                dest = unique(out_dir / f"{stem_of(src)}_{target}")
                dest.mkdir()
                for f in files:
                    shutil.move(f, dest / f.name)
        progress(1.0)
        return dest

    def _run(self, src, target, work, result, progress):
        ext, out = ext_of(src), result / f"{src.stem}.{target}"
        if ext in WORD | EXCEL | PPT and is_encrypted(src):
            raise ConvertError("檔案有密碼保護，請先移除密碼")
        if ext in WORD:
            self._word(src, target, work, out)
        elif ext in EXCEL:
            self._excel(src, target, result, out)
        elif ext in PPT:
            if target in ("png", "jpg"):
                pdf = work / f"{src.stem}.pdf"
                self._powerpoint(src, "pdf", pdf)
                self._pdf_images(pdf, target, result, progress)
            else:
                self._powerpoint(src, target, out)
        elif ext == "pdf":
            self._pdf(src, target, result, out, progress)
        elif ext in astro.ASTRO:
            astro.convert_astro(src, ext, target, stem_of(src), result, self.stretch)
        elif ext in astro.RAW:
            astro.convert_raw(src, target, out)
        elif ext == "ser":
            import imageio_ffmpeg

            if not astro.convert_ser(src, target, out, imageio_ffmpeg.get_ffmpeg_exe(), H264,
                                     self.cancel.is_set, progress):
                raise Cancelled
        elif ext in IMAGE and target == "fits":
            astro.image_to_fits(src, out)
        elif ext in IMAGE and target != "mp4":
            self._image(src, target, out)
        else:
            self._ffmpeg(src, target, out, progress)

    # ---------- Microsoft Office ----------
    def _office(self, name):
        if name in self._apps:
            app = self._apps[name][0]
            try:
                app.Version
                return app
            except Exception:  # Office 中途當掉或被關閉，重開一個
                del self._apps[name]
        import pythoncom
        import win32com.client as w32

        if not self._com:
            pythoncom.CoInitialize()
            self._com = True
        owned = True
        if name == "PowerPoint":  # PowerPoint 只有單一實例，別關掉使用者開著的
            try:
                w32.GetActiveObject("PowerPoint.Application")
                owned = False
            except pythoncom.com_error:
                pass
        try:
            app = w32.DispatchEx(f"{name}.Application")
        except pythoncom.com_error as e:
            raise ConvertError(f"無法啟動 Microsoft {name}，請確認已安裝") from e
        self._apps[name] = (app, owned)
        if owned:
            app.AutomationSecurity = 3  # 停用巨集
        if name != "PowerPoint":
            app.Visible = False
            app.DisplayAlerts = 0
        if name == "Excel":
            import win32api
            import win32process

            pid = win32process.GetWindowThreadProcessId(app.Hwnd)[1]
            self._excel_proc = win32api.OpenProcess(0x100001, False, pid)  # SYNCHRONIZE | TERMINATE
        return app

    def _word(self, src, target, work, out):
        app = self._office("Word")
        kwargs = {}
        if ext_of(src) == "txt":  # 統一成 UTF-8，避免 Word 猜錯編碼變亂碼
            text = read_text(src)
            src = work / "input.txt"
            src.write_text(text, encoding="utf-8-sig", newline="")
            kwargs = {"Format": 5, "Encoding": 65001}
        # 給一個假密碼：沒加密的檔案會忽略，加密的會直接報錯而不是跳出視窗卡住
        doc = app.Documents.Open(str(src), ConfirmConversions=False, ReadOnly=True,
                                 AddToRecentFiles=False, PasswordDocument="?", Visible=False, **kwargs)
        try:
            if target == "pdf":
                doc.ExportAsFixedFormat(str(out), 17)
            elif target == "txt":  # Word 自己存 txt 會用 Big5，遺失簡體字與表情符號
                doc.ConvertNumbersToText()  # 保留自動編號
                text = doc.Content.Text
                for old, new in (("\r\x07\r\x07", "\n"), ("\r\x07", "\t"),  # 表格的列與欄
                                 ("\r", "\n"), ("\x0b", "\n"), ("\x0c", "\n")):
                    text = text.replace(old, new)
                out.write_text(text, encoding="utf-8")
            else:
                fmt = {"docx": 16, "rtf": 6, "html": 10, "odt": 23}[target]
                if target == "html":
                    doc.WebOptions.Encoding = 65001
                doc.SaveAs2(str(out), FileFormat=fmt, AddToRecentFiles=False)
        finally:
            doc.Close(0)

    def _excel(self, src, target, result, out):
        app = self._office("Excel")
        if ext_of(src) == "csv":
            book = self._load_csv(app, src)
        else:
            book = app.Workbooks.Open(str(src), UpdateLinks=0, ReadOnly=True, Password="?",
                                      AddToMru=False)
        try:
            if target == "pdf":
                book.ExportAsFixedFormat(0, str(out))
            elif target == "xlsx":
                book.SaveAs(str(out), 51)
            else:  # CSV 只能存一張表，所以每張可見的工作表各存一個
                sheets = [s for s in book.Worksheets if s.Visible == -1]
                names = [s.Name for s in sheets]
                for sheet, name in zip(sheets, names):
                    safe = re.sub(r'[<>:"/\\|?*]', "_", name)
                    path = out if len(sheets) == 1 else result / f"{src.stem}_{safe}.csv"
                    sheet.Activate()
                    book.SaveAs(str(path), 62)
        finally:
            book.Close(False)

    @staticmethod
    def _load_csv(app, src):
        """自行解析 CSV：中文不亂碼，且保留 00123、身分證號、長卡號等原始文字。"""
        text = read_text(src)
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(text, newline=""), dialect))
        width = max((len(r) for r in rows), default=0)
        if not width:
            raise ConvertError("CSV 是空的")
        number = re.compile(r"-?(0|[1-9]\d{0,14})(\.\d{1,10})?")

        def is_num(v):
            return bool(number.fullmatch(v))

        rows = [r + [""] * (width - len(r)) for r in rows]
        numeric = [all(is_num(r[c]) or r[c] == "" for r in rows[1:]) for c in range(width)]
        book = app.Workbooks.Add()
        try:
            sheet = book.Worksheets(1)
            for c in range(width):
                if not numeric[c]:
                    sheet.Columns(c + 1).NumberFormat = "@"
                elif not is_num(rows[0][c]):
                    sheet.Cells(1, c + 1).NumberFormat = "@"
            data = tuple(tuple(None if v == "" else float(v) if numeric[c] and is_num(v) else v
                               for c, v in enumerate(r)) for r in rows)
            sheet.Range(sheet.Cells(1, 1), sheet.Cells(len(rows), width)).Value = data
            sheet.UsedRange.Columns.AutoFit()
        except Exception:
            book.Close(False)
            raise
        return book

    def _powerpoint(self, src, target, out):
        app = self._office("PowerPoint")
        deck = app.Presentations.Open(str(src), ReadOnly=True, Untitled=False, WithWindow=False)
        try:
            deck.SaveAs(str(out), {"pdf": 32, "pptx": 24}[target])
        finally:
            deck.Close()

    # ---------- PDF ----------
    def _pdf(self, src, target, result, out, progress):
        import pymupdf

        with pymupdf.open(src) as doc:
            if doc.needs_pass:
                raise ConvertError("PDF 有密碼保護")
            if target == "txt":
                text = "\n\n".join(page.get_text() for page in doc)
                if not text.strip():
                    raise ConvertError("PDF 裡沒有文字（可能是掃描檔）")
                out.write_text(text, encoding="utf-8")
                return
        if target == "docx":
            from pdf2docx import Converter as PdfToDocx

            cv = PdfToDocx(str(src))
            try:
                cv.convert(str(out))
            finally:
                cv.close()
        else:
            self._pdf_images(src, target, result, progress)

    def _pdf_images(self, pdf, target, result, progress):
        import pymupdf

        with pymupdf.open(pdf) as doc:
            digits = len(str(len(doc)))
            for i, page in enumerate(doc, 1):
                if self.cancel.is_set():
                    raise Cancelled
                page.get_pixmap(dpi=200).save(result / f"{Path(pdf).stem}_{i:0{digits}}.{target}")
                progress(i / len(doc))

    # ---------- 圖片 ----------
    def _image(self, src, target, out):
        from PIL import Image, ImageOps, ImageSequence
        import pillow_heif

        pillow_heif.register_heif_opener()
        deep = ext_of(src) in ("tif", "tiff") and astro.tiff_is_deep(src)
        with Image.fromarray(astro.to_8bit(astro.read_tiff(src))) if deep else Image.open(src) as im:
            if im.mode.startswith("I;16"):  # 16-bit 灰階，直接 convert 會過曝
                im = Image.fromarray(astro.to_8bit(np.asarray(im).astype(np.uint16)))
            if target in ("gif", "webp", "pdf", "tif") and getattr(im, "n_frames", 1) > 1:
                frames = [f.convert("RGB" if target == "pdf" else "RGBA")
                          for f in ImageSequence.Iterator(im)]
                extra = {}
                if target in ("gif", "webp"):
                    extra = {"duration": im.info.get("duration", 100), "loop": 0}
                frames[0].save(out, save_all=True, append_images=frames[1:], **extra)
                return
            icc = im.info.get("icc_profile")
            im = ImageOps.exif_transpose(im)  # 手機照片轉正
            alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
            if target in ("jpg", "pdf", "bmp"):
                if alpha:  # 這些格式不支援透明，墊白底
                    rgba = im.convert("RGBA")
                    im = Image.new("RGB", im.size, "white")
                    im.paste(rgba, mask=rgba.getchannel("A"))
                elif im.mode != "RGB":
                    im, icc = im.convert("RGB"), icc if im.mode == "RGB" else None
            elif im.mode not in ("RGB", "RGBA"):
                im, icc = im.convert("RGBA" if alpha else "RGB"), None
            opts = {"jpg": {"quality": 93}, "webp": {"quality": 90}, "pdf": {"resolution": 150}}.get(target, {})
            if icc and target in ("jpg", "png", "webp", "tif"):
                opts["icc_profile"] = icc
            if target == "ico":
                im = ImageOps.pad(im.convert("RGBA"), (256, 256), color=(0, 0, 0, 0))
            im.save(out, **opts)

    # ---------- 影音 ----------
    def _ffmpeg(self, src, target, out, progress):
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        no_window = subprocess.CREATE_NO_WINDOW
        info = subprocess.run([exe, "-hide_banner", "-i", str(src)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", creationflags=no_window).stderr
        vcodec = re.search(r"Stream #.*?: Video: (\w+)(?!.*attached pic)", info)
        acodec = re.search(r"Stream #.*?: Audio: (\w+)", info)
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info)
        duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0

        if target in AUDIO_ARGS:
            if not acodec:
                raise ConvertError("這個檔案沒有聲音")
            args = ["-map", "0:a:0", "-vn"] + AUDIO_ARGS[target]
        elif not vcodec:
            raise ConvertError("這個檔案沒有影像")
        elif target == "gif":
            args = ["-an", "-filter_complex",
                    "[0:v:0]fps=12,scale='min(640,iw)':-1:flags=lanczos,split[a][b];"
                    "[a]palettegen[p];[b][p]paletteuse"]
        else:
            args = ["-map", "0:v:0", "-map", "0:a:0?"]
            if (target in ("mp4", "mov", "mkv") and vcodec[1] == "h264"
                    and (not acodec or acodec[1] in ("aac", "mp3"))):
                args += ["-c", "copy"]  # 編碼已相容，只換容器：快速且無畫質損失
            else:
                args += VIDEO_ARGS[target]

        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen([exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(src),
                                     *args, "-progress", "pipe:1", str(out)],
                                    stdout=subprocess.PIPE, stderr=err, text=True, creationflags=no_window)
            with proc:
                for line in proc.stdout:  # ffmpeg 約每 0.5 秒回報一次
                    if self.cancel.is_set():
                        proc.kill()
                        break
                    if duration and line.startswith("out_time_us=") and line[12:].strip().isdigit():
                        progress(min(int(line[12:]) / 1e6 / duration, 0.99))
            if self.cancel.is_set():
                raise Cancelled
            if proc.returncode:
                err.seek(0)
                lines = err.read().decode("utf-8", "replace").strip().splitlines()
                raise ConvertError(lines[-1] if lines else "ffmpeg 轉換失敗")

    def _reap_excel(self):
        """Excel 有時不理會 Quit；只終止我們自己啟動的那一個（活頁簿都已關閉）。"""
        import win32event
        import win32process

        if win32event.WaitForSingleObject(self._excel_proc, 5000) == win32event.WAIT_TIMEOUT:
            try:
                win32process.TerminateProcess(self._excel_proc, 0)
            except Exception:
                pass

    def close(self):
        reaper = None
        if self._excel_proc:  # 另開執行緒，因為 Quit() 本身也可能卡住
            reaper = threading.Thread(target=self._reap_excel)
            reaper.start()
        app = None
        for app, owned in self._apps.values():
            if owned:
                try:
                    app.Quit()
                except Exception:
                    pass
        app = None
        self._apps.clear()
        if reaper:
            reaper.join()
            self._excel_proc = None
        if self._com:
            import pythoncom

            pythoncom.CoUninitialize()
            self._com = False


def describe_error(e):
    """把例外轉成使用者看得懂的一行訊息。"""
    info = getattr(e, "excepinfo", None)  # Office COM 錯誤
    if info and info[2]:
        return info[2].strip().splitlines()[0]
    return str(e).strip() or type(e).__name__


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="檔案轉換器")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--to", required=True, help="目標格式，例如 pdf、mp3")
    ap.add_argument("--out", help="輸出資料夾（預設與原檔相同）")
    ap.add_argument("--stretch", choices=["auto", "linear"], default="auto",
                    help="FITS/XISF 轉 PNG、JPG 的亮度：auto 自動拉伸（預設），linear 維持原樣")
    args = ap.parse_args()
    failed = 0
    with Converter(stretch=args.stretch) as conv:
        for f in args.files:
            try:
                print(f"OK    {f} -> {conv.convert(f, args.to.lower().lstrip('.'), args.out)}")
            except Exception as e:
                failed += 1
                print(f"FAIL  {f}: {describe_error(e)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
