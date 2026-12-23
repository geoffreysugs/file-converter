# 檔案轉換器

Windows 桌面程式，把檔案拖進視窗就能批次轉換。全部在本機處理，不會上傳檔案。

## 使用

需要 Windows 與 [Python 3.12 以上](https://www.python.org/downloads/)。雙擊 `檔案轉換器.bat`，第一次執行會自動安裝所需套件。

## 支援格式

| 來源 | 可以轉成 |
|---|---|
| MP4、MKV、MOV、AVI、WebM、WMV 等影片 | **MP3**、WAV、M4A、FLAC、OGG、MP4、MKV、MOV、WebM、AVI、GIF |
| MP3、WAV、M4A、FLAC、OGG 等音訊 | MP3、WAV、M4A、FLAC、OGG |
| FITS（含 `.fits.gz`、`.fits.fz`） | PNG、JPG、TIF、XISF、CSV（表格與一維光譜）、TXT（標頭） |
| XISF（PixInsight） | PNG、JPG、TIF、FITS |
| SER（行星錄影） | MP4、GIF |
| 相機 RAW（CR2、CR3、NEF、ARW、DNG 等） | JPG、PNG、TIF、FITS |
| JPG、PNG、WebP、HEIC、TIF 等圖片 | JPG、PNG、WebP、PDF、GIF、BMP、TIF、ICO、FITS |
| PDF | DOCX、TXT、PNG、JPG |
| Word、RTF、ODT、TXT、HTML * | PDF、DOCX、TXT、RTF、HTML、ODT |
| Excel、ODS、CSV * | PDF、XLSX、CSV |
| PowerPoint、ODP * | PDF、PPTX、PNG、JPG |

\* 需要安裝 Microsoft Office。

## 天文影像說明

- **亮度**：FITS、XISF 轉 PNG、JPG 預設會自動拉伸，讓暗淡的天體看得見。影像若已經拉伸過，請改選「維持原始亮度」。
- **保留數值**：TIF、XISF、FITS 不做拉伸。TIF 會保留 8/16-bit 整數，其他型別存成 32-bit 浮點。
- **彩色相機**：FITS 標頭有 `BAYERPAT` 時，轉成圖片會自動還原彩色。RAW 轉 FITS 保留未解 Bayer 的原始值，可供疊圖。
- **方向**：依 `ROWORDER` 判斷；沒有標示時採 FITS 慣例（由下往上），有 `BAYERPAT` 的相機原始檔則視為由上往下。
- **多張影像**：資料立方體或多個影像層會各存一張，放在同一個資料夾。
- **限制**：FITS 與 XISF 互轉會保留拍攝資訊，但不保留天球座標（WCS）。

## 指令

```powershell
.venv\Scripts\python converter.py 影片.mp4 --to mp3
.venv\Scripts\python converter.py m31.fits --to png --stretch linear --out D:\輸出
```

## 測試

```powershell
.venv\Scripts\python -m unittest discover tests
```
