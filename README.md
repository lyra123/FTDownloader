# FapTap Video Downloader

A Python downloader for videos and funscripts from FapTap.net. Supports individual video URLs and bulk processing from a `bulk.txt` list.

## Features

- **Single & Bulk Downloads**: Process an individual FapTap URL or a list of URLs.
- **Funscript Conversion**: Downloads the source script and converts it into compact `.funscript` JSON format.
- **Video Downloads**:
  - Supports available MP4 and HLS streams.
  - Attempts available quality options, falling back when a download fails.
  - Option to download the video alongside its funscript.
- **Bulk List Management**:
  - Uses `bulk.txt` as the single source of truth for pending and completed URLs.
  - Automatically moves successful URLs into a commented archive section.
  - Failed URLs remain active for another attempt.
  - Existing comments and archived entries are preserved.
  - Creates a `bulk.txt.bak` backup before updating the list.
- **Logging**: Writes detailed operation and error information to `debug.txt`.
- **Reliability**:
  - Reuses an initialized HTTP session.
  - Uses connection and read timeouts.
  - Retries failed downloads.
  - Supports concurrent bulk processing.
  - Uses atomic file replacement when updating the bulk list.

## Requirements

- Python 3.9 or newer
- `aiohttp`
- `colorama`
- `tqdm`

## Installation

1. Clone the repository:

   ```bash
   git clone https://github.com/lyra123/FTDownloader.git
   cd FTDownloader
   ```

2. Install the dependencies:

   ```bash
   pip install -r requirements.txt
   ```

3. Make sure `downloader.py` and `providers.py` are in the same directory.

## Usage

Start the downloader:

```bash
python downloader.py
```

Choose between the two available modes when prompted.

### Single Video

1. Paste a FapTap video URL.
2. Choose an output directory.
3. The downloader retrieves and converts the funscript.
4. If a downloadable self-hosted video is available, you can choose whether to download it.

### Bulk Download

1. Create a file named `bulk.txt` in the same directory as `downloader.py`.
2. Add one FapTap URL per line:

   ```text
   https://faptap.net/v/123456
   https://faptap.net/v/234567
   https://faptap.net/v/345678
   ```

3. Run the downloader and enter `bulk` when prompted.
4. Choose the output directory and number of concurrent downloads.
5. Choose whether to automatically download available videos.

The downloader processes active URLs and updates `bulk.txt` as each item completes.

## Bulk List Management

`bulk.txt` contains both pending URLs and an archive of completed downloads.

Example:

```text
https://faptap.net/v/456789

# Archive - completed downloads
# https://faptap.net/v/123456
# https://faptap.net/v/234567
```

- **Active URLs** are downloaded when bulk mode runs.
- **Archived URLs** are commented out and skipped.
- **Failed URLs** remain active so they can be retried.
- To retry a completed URL, remove the `#` from its archived line and move it above the archive header.

A backup named `bulk.txt.bak` is created before the list is updated.

**Important:** Run only one instance of the downloader at a time when using the same `bulk.txt` file.

## Output Structure

Files are saved to the output directory you choose.

| File | Description |
|---|---|
| `[Title].funscript` | Converted funscript |
| `[Title].mp4` | Downloaded video, when requested and available |
| `debug.txt` | Detailed operation and error log |
| `bulk.txt` | Active URLs and completed-download archive |
| `bulk.txt.bak` | Backup of the bulk list before an archive update |

Temporary CSV script files are removed after successful conversion.

## Troubleshooting

**Downloads appear stuck**

Check `debug.txt` for errors and the latest logged activity. The downloader uses a 30-minute socket read timeout to help prevent stalled requests from hanging indefinitely.

**A video is not downloaded**

A funscript may download successfully even when no downloadable video stream is available. Check the console output and `debug.txt` for details.

**A URL is still in the active bulk list**

The URL remains active if processing fails or if the downloader cannot safely update `bulk.txt`. You can run bulk mode again to retry it.

**Reporting an issue**

When reporting a problem, include the relevant error output and the corresponding section of `debug.txt`. Avoid sharing session cookies or other private authentication information.