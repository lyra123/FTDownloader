import asyncio
import aiohttp
import csv
import json
import logging
import os
import re
import shutil
import tempfile
import time

from dataclasses import dataclass
from pathlib import Path
from colorama import Fore, init
from tqdm import tqdm

from http_compat import apply_encoding_fallback
from providers import FapTapAdapter

# Config

@dataclass
class Config:
    max_concurrent: int = 3
    max_retries: int = 3
    chunk_size: int = 65536
    connection_limit: int = 30
    connection_limit_per_host: int = 10
    connect_timeout: int = 30
    read_timeout: int = 1800
    hls_segment_concurrency: int = 10
CONFIG = Config()
init(autoreset=True)
logger = logging.getLogger("Downloader")
# Logs
def setup_logging(output_dir):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(
                Path(output_dir) / "debug.txt",
                encoding="utf-8"
            )
        ],
        force=True
    )

# Utility functions

def clean_title(title):
    return re.sub(r"\s*FapTap\s*", "", title).strip()
def safe_filename(name):
    name = re.sub(
        r'[<>:"/\\|?*\x00-\x1f]',
        "",
        name
    )
    name = name.rstrip(". ").strip()
    reserved = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10))
    }
    if name.upper() in reserved:
        name = "_" + name
    return name or "untitled"

def get_output_directory():
    while True:
        value = input(
            f"{Fore.CYAN}Enter output directory "
            "(press Enter for current directory): "
        ).strip()
        if not value:
            value = "."
        directory = Path(value).expanduser()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            return directory
        except OSError as exc:
            print(f"{Fore.RED}Directory error: {exc}")

def get_concurrent_count():
    while True:
        value = input(
            f"{Fore.CYAN}Number of concurrent downloads "
            f"(default {CONFIG.max_concurrent}): "
        ).strip()
        if not value:
            return CONFIG.max_concurrent
        try:
            count = int(value)
            if count < 1:
                print(f"{Fore.RED}Must be at least 1.")
                continue
            if count > 10:
                confirm = input(
                    f"{Fore.YELLOW}High concurrency. Continue? (Y/N): "
                ).strip().lower()
                if confirm != "y":
                    continue
            return count
        except ValueError:
            print(f"{Fore.RED}Enter a valid number.")

# HTTP Session

def create_session():
    timeout = aiohttp.ClientTimeout(
        total=None,
        sock_connect=CONFIG.connect_timeout,
        sock_read=CONFIG.read_timeout
    )
    connector = aiohttp.TCPConnector(
        limit=CONFIG.connection_limit,
        limit_per_host=CONFIG.connection_limit_per_host,
        ttl_dns_cache=300,
        keepalive_timeout=30
    )
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        )
    }
    return aiohttp.ClientSession(
        timeout=timeout,
        connector=connector,
        cookie_jar=aiohttp.CookieJar(unsafe=True),
        headers=apply_encoding_fallback(headers)
    )

# File Download Using Session

async def download_file(
    session,
    url,
    filename,
    semaphore,
    show_progress=True
):
    filename = Path(filename)
    filename.parent.mkdir(parents=True, exist_ok=True)
    temp_file = filename.with_name(filename.name + ".part")
    async with semaphore:
        logger.info("Starting: %s", filename.name)
        for attempt in range(CONFIG.max_retries):
            try:
                async with session.get(url) as response:
                    response.raise_for_status()
                    total_size = int(
                        response.headers.get("Content-Length", 0)
                    )
                    downloaded = 0
                    start = time.monotonic()
                    progress = None
                    if show_progress and total_size:
                        progress = tqdm(
                            total=total_size,
                            unit="B",
                            unit_scale=True,
                            desc=filename.name
                        )
                    try:
                        with temp_file.open("wb") as file:
                            async for chunk in response.content.iter_chunked(
                                CONFIG.chunk_size
                            ):
                                file.write(chunk)
                                downloaded += len(chunk)
                                if progress:
                                    progress.update(len(chunk))
                        if total_size and downloaded != total_size:
                            raise IOError("Incomplete download")
                        os.replace(temp_file, filename)
                    finally:
                        if progress:
                            progress.close()
                    elapsed = time.monotonic() - start
                    speed = downloaded / max(elapsed, 0.001)
                    logger.info(
                        "Completed %s: %.2f MB at %.2f MB/s",
                        filename.name,
                        downloaded / 1048576,
                        speed / 1048576
                    )
                    if show_progress:
                        print(f"{Fore.GREEN}Finished: {filename.name}")
                    return filename
            except aiohttp.ClientResponseError as exc:
                temp_file.unlink(missing_ok=True)
                if (
                    exc.status in (401, 403)
                    or attempt == CONFIG.max_retries - 1
                ):
                    raise
                delay = 2 ** attempt
                logger.warning(
                    "Download failed (%s): %s. "
                    "Retrying in %s seconds: %s",
                    exc.status,
                    filename.name,
                    delay,
                    exc
                )
                await asyncio.sleep(delay)
            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                OSError
            ) as exc:
                temp_file.unlink(missing_ok=True)
                if attempt == CONFIG.max_retries - 1:
                    raise
                delay = 2 ** attempt
                logger.warning(
                    "Download failed: %s. "
                    "Retrying in %s seconds: %s",
                    filename.name,
                    delay,
                    exc
                )
                await asyncio.sleep(delay)

# HLS Video fallback download

async def download_hls(
    session,
    playlist_url,
    output_file,
    show_progress=True
):
    base_url = playlist_url.rsplit("/", 1)[0]
    async with session.get(playlist_url) as resp:
        resp.raise_for_status()
        playlist_text = await resp.text()
    segments = [
        line.strip()
        for line in playlist_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not segments:
        raise ValueError("No segments found in HLS playlist")
    output_path = Path(output_file)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output_path.with_name(output_path.name + ".part")
    progress = tqdm(
        total=len(segments),
        unit="seg",
        desc=output_path.name,
        disable=not show_progress
    )
    seg_semaphore = asyncio.Semaphore(
        CONFIG.hls_segment_concurrency
    )

    async def fetch_segment(segment_url, index):
        full_url = (
            segment_url
            if segment_url.startswith("http")
            else f"{base_url}/{segment_url}"
        )
        async with seg_semaphore:
            for attempt in range(CONFIG.max_retries):
                try:
                    async with session.get(full_url) as seg_resp:
                        seg_resp.raise_for_status()
                        data = await seg_resp.read()
                        progress.update(1)
                        return index, data
                except (
                    aiohttp.ClientError,
                    asyncio.TimeoutError,
                    OSError
                ):
                    if attempt == CONFIG.max_retries - 1:
                        raise
                    await asyncio.sleep(2 ** attempt)
    try:
        chunks = await asyncio.gather(
            *(
                fetch_segment(seg, idx)
                for idx, seg in enumerate(segments)
            )
        )
        chunks.sort(key=lambda item: item[0])
        with temp_path.open("wb") as out:
            for _, data in chunks:
                out.write(data)
        os.replace(temp_path, output_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    finally:
        progress.close()
    logger.info("Completed HLS stream: %s", output_path.name)
    if show_progress:
        print(
            f"{Fore.GREEN}Finished HLS stream: "
            f"{output_path.name}"
        )
    return output_path

# CSV to Funscript converter

def csv_to_funscript(
    csv_file,
    output_file,
    show_message=True
):
    with open(
        csv_file,
        "r",
        encoding="utf-8-sig",
        newline=""
    ) as file:
        rows = list(csv.reader(file))
    if not rows:
        raise ValueError("Empty CSV file")
    if (
        len(rows[0]) >= 2
        and rows[0][0].strip().lower() == "time"
        and rows[0][1].strip().lower() == "value"
    ):
        rows = rows[1:]
    actions = []
    for index, row in enumerate(rows, 1):
        if len(row) < 2:
            continue
        try:
            at = int(row[0])
            pos = int(row[1])
            if at < 0 or not 0 <= pos <= 100:
                raise ValueError(
                    "Invalid timestamp or position"
                )
            actions.append({
                "pos": pos,
                "at": at
            })
        except ValueError as exc:
            raise ValueError(
                f"Invalid CSV row {index}: {exc}"
            ) from exc
    actions.sort(key=lambda item: item["at"])
    data = {
        "version": "1.1",
        "inverted": False,
        "range": 100,
        "actions": actions
    }
    output_file = Path(output_file)
    temp_file = output_file.with_name(
        output_file.name + ".tmp"
    )
    try:
        with temp_file.open("w", encoding="utf-8") as file:
            json.dump(
                data,
                file,
                separators=(",", ":")
            )
        os.replace(temp_file, output_file)
    except Exception:
        temp_file.unlink(missing_ok=True)
        raise
    if show_message:
        print(
            f"{Fore.GREEN}Converted {csv_file} "
            f"to {output_file}"
        )

# Adapters (for support with other Video/Funscript syncing providers in future)

ADAPTERS = [
    FapTapAdapter(clean_title, safe_filename),
]
def get_adapter(video_url):
    for adapter in ADAPTERS:
        if adapter.supports(video_url):
            return adapter
    return None

# Single-mode downloader

async def process_video(
    session,
    video_url,
    auto_download,
    highest_quality,
    semaphore,
    output_dir,
    show_progress=True
):
    adapter = get_adapter(video_url)
    if not adapter:
        return {
            "title": None,
            "funscript": False,
            "video": False,
            "quality": None,
            "error": (
                "No authorized provider adapter "
                "configured for URL"
            )
        }
    result = {
        "title": None,
        "funscript": False,
        "video": False,
        "quality": None,
        "error": None
    }
    try:
        resolved = await adapter.resolve(
            session,
            video_url,
            highest_quality=highest_quality
        )
    except Exception as exc:
        result["error"] = str(exc)
        if show_progress:
            print(f"{Fore.RED}{result['error']}")
        return result
    title = resolved["title"]
    result["title"] = title
    out_dir = Path(output_dir)
    csv_path = out_dir / f"{title}.csv"
    funscript_path = out_dir / f"{title}.funscript"
    inner_semaphore = asyncio.Semaphore(1)
    if show_progress:
        print(
            f"{Fore.CYAN}Downloading Funscript "
            f"for {title}..."
        )
    try:
        await download_file(
            session,
            resolved["csv_url"],
            csv_path,
            inner_semaphore,
            show_progress=show_progress
        )
        csv_to_funscript(
            csv_path,
            funscript_path,
            show_message=show_progress
        )
        csv_path.unlink(missing_ok=True)
        result["funscript"] = True
    except Exception as exc:
        csv_path.unlink(missing_ok=True)
        result["error"] = (
            f"Funscript download failed: {exc}"
        )
        if show_progress:
            print(f"{Fore.RED}{result['error']}")
        return result
    qualities = resolved.get("qualities", [])
    if not qualities:
        result["error"] = "No downloadable video found"
        if show_progress:
            print(f"{Fore.RED}{result['error']}")
        return result
    should_download = auto_download
    if not should_download and show_progress:
        should_download = (
            input(
                f"{Fore.YELLOW}Self-hosted video found "
                f"for {title}. Download video? (Y/N): "
            ).strip().lower() == "y"
        )
    if not should_download:
        return result
    video_path = out_dir / f"{title}.mp4"
    for q_info in qualities:
        q_val = q_info["quality"]
        result["quality"] = f"{q_val}p"
        candidates = adapter.build_candidate_urls(q_info)
        if candidates["mp4_url"]:
            try:
                logger.info(
                    "Attempting direct MP4 (%sp): %s",
                    q_val,
                    candidates["mp4_url"]
                )
                await download_file(
                    session,
                    candidates["mp4_url"],
                    video_path,
                    inner_semaphore,
                    show_progress=show_progress
                )
                result["video"] = True
                result["error"] = None
                return result
            except Exception as exc:
                logger.warning(
                    "Direct MP4 failed (%sp): %s",
                    q_val,
                    exc
                )
        if candidates["hls_url"]:
            try:
                logger.info(
                    "Attempting HLS download (%sp): %s",
                    q_val,
                    candidates["hls_url"]
                )
                if show_progress:
                    print(
                        f"{Fore.YELLOW}Direct MP4 unavailable "
                        f"for {q_val}p. Downloading via HLS segments..."
                    )
                await download_hls(
                    session,
                    candidates["hls_url"],
                    video_path,
                    show_progress=show_progress
                )
                result["video"] = True
                result["error"] = None
                return result
            except Exception as exc:
                logger.warning(
                    "HLS download failed (%sp): %s",
                    q_val,
                    exc
                )
        result["error"] = (
            f"Failed to download at {q_val}p"
        )
        if show_progress:
            print(
                f"{Fore.RED}Failed to download "
                f"{q_val}p. Trying next quality..."
            )
    return result

# Bulk list management

ARCHIVE_HEADER = "# Archive - completed downloads"
_bulk_file_lock = asyncio.Lock()

def read_bulk_urls(path):
    path = Path(path)
    if not path.exists():
        path.touch()
        return []
    urls = []
    seen = set()
    with path.open("r", encoding="utf-8-sig") as file:
        for line_number, line in enumerate(file, 1):
            value = line.strip()
            if not value or value.startswith("#"):
                continue
            if not value.startswith(("https://", "http://")):
                logger.warning(
                    "Ignoring non-URL entry in %s at line %s: %s",
                    path,
                    line_number,
                    value
                )
                continue
            if value not in seen:
                urls.append(value)
                seen.add(value)
    return urls

async def archive_bulk_url(path, url):

    """
    Move a completed URL from the active list into the archive.
    Creates a .bak backup and uses atomic replacement to protect bulk.txt.
    """

    path = Path(path)
    async with _bulk_file_lock:
        if not path.exists():
            logger.error("Cannot archive URL; %s does not exist.", path)
            return False
        temp_path = None
        try:
            original_text = path.read_text(encoding="utf-8-sig")
            lines = original_text.splitlines()
            archive_index = next(
                (
                    index
                    for index, line in enumerate(lines)
                    if line.strip() == ARCHIVE_HEADER
                ),
                None
            )
            if archive_index is None:
                active_lines = lines
                archive_lines = []
            else:
                active_lines = lines[:archive_index]
                archive_lines = lines[archive_index + 1:]

            active_lines = [
                line for line in active_lines
                if line.strip() != url
            ]

            already_archived = any(
                line.strip().removeprefix("#").strip() == url
                for line in archive_lines
            )
            if not already_archived:
                archive_lines.append(f"# {url}")
            output_lines = list(active_lines)
            if output_lines and output_lines[-1].strip():
                output_lines.append("")
            output_lines.append(ARCHIVE_HEADER)
            output_lines.extend(archive_lines)
            new_text = "\n".join(output_lines).rstrip() + "\n"

            # Preserve the last known-good version before replacing the file.

            backup_path = path.with_suffix(path.suffix + ".bak")
            shutil.copy2(path, backup_path)

            # Write the replacement beside bulk.txt so os.replace is atomic.

            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False
            ) as temp_file:
                temp_path = Path(temp_file.name)
                temp_file.write(new_text)
                temp_file.flush()
                os.fsync(temp_file.fileno())
            os.replace(temp_path, path)
            temp_path = None
            logger.info("Archived completed URL: %s", url)
            return True
        except Exception:
            logger.exception("Failed to archive URL: %s", url)
            return False
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

# Bulk download logic

async def bulk_download(
    session,
    file_name,
    auto_download,
    highest_quality,
    max_concurrent,
    output_dir
):
    path = Path(file_name)
    links = read_bulk_urls(path)
    total = len(links)
    if not total:
        print(
            f"{Fore.YELLOW}No active URLs found in {file_name}."
        )
        return
    batch_start = time.monotonic()
    print(
        f"{Fore.CYAN}Processing {total} videos "
        f"with {max_concurrent} concurrent workers."
    )
    semaphore = asyncio.Semaphore(max_concurrent)
    results = {}

    async def worker(link):
        async with semaphore:
            try:
                result = await process_video(
                    session,
                    link,
                    auto_download,
                    highest_quality,
                    semaphore,
                    output_dir,
                    show_progress=False
                )
            except Exception as exc:
                result = {
                    "title": None,
                    "funscript": False,
                    "video": False,
                    "quality": None,
                    "error": str(exc)
                }
            results[link] = result

            # Match the previous success policy:
            # the funscript must exist, and if auto-download is enabled,
            # the video must also have downloaded successfully.

            successful = bool(
                result.get("funscript")
                and (not auto_download or result.get("video"))
            )
            if successful:
                archived = await archive_bulk_url(path, link)
                quality_tag = (
                    f" [{result['quality']}]"
                    if result.get("quality")
                    else ""
                )
                print(
                    f"{Fore.GREEN}SUCCESS: "
                    f"{result.get('title')}{quality_tag}"
                )
                if not archived:
                    print(
                        f"{Fore.YELLOW}WARNING: Download succeeded, "
                        f"but the URL could not be archived and remains "
                        f"in {path}: {link}"
                    )
            else:
                print(
                    f"{Fore.RED}FAILED: {link} - "
                    f"{result.get('error') or 'Download did not complete'}"
                )
    await asyncio.gather(
        *(worker(link) for link in links)
    )
    successful_count = sum(
        1
        for result in results.values()
        if result.get("funscript")
        and (not auto_download or result.get("video"))
    )
    elapsed = max(
        time.monotonic() - batch_start,
        0.001
    )
    minutes, seconds = divmod(int(elapsed), 60)
    logger.info(
        "Bulk download finished: %s/%s successful "
        "in %dm %02ds",
        successful_count,
        total,
        minutes,
        seconds
    )
    print(
        f"\n{Fore.GREEN}Bulk processing complete: "
        f"{successful_count}/{total} successful "
        f"in {minutes}m {seconds:02d}s."
    )

# Main loop

async def main():
    print(
        f"{Fore.MAGENTA}\n"
        "Welcome to the FapTap Video Downloader!\n"
        f"{'=' * 45}\n"
    )
    choice = input(
        f"{Fore.CYAN}Enter 'bulk' for bulk download, "
        "or provide a video URL: "
    ).strip()
    output_dir = get_output_directory()
    setup_logging(output_dir)
    async with create_session() as session:
        # Initialize provider sessions once.
        # The same session is reused for all subsequent requests.
        for adapter in ADAPTERS:
            initialize = getattr(
                adapter,
                "initialize_session",
                None
            )
            if initialize:
                try:
                    await initialize(session)
                except Exception as exc:
                    logger.exception(
                        "Provider session initialization failed"
                    )
                    print(
                        f"{Fore.RED}Provider initialization failed: "
                        f"{exc}"
                    )
                    return
        if choice.lower() == "bulk":
            max_concurrent = get_concurrent_count()
            auto_download = (
                input(
                    f"{Fore.CYAN}Auto-download video "
                    "if available? (Y/n): "
                ).strip().lower() != "n"
            )
            highest_quality = True
            await bulk_download(
                session,
                "bulk.txt",
                auto_download,
                highest_quality,
                max_concurrent,
                output_dir
            )
        else:
            if not get_adapter(choice):
                print(
                    f"{Fore.RED}Invalid video URL format."
                )
                return
            semaphore = asyncio.Semaphore(1)
            await process_video(
                session,
                choice,
                False,
                True,
                semaphore,
                output_dir,
                show_progress=True
            )

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print(
            f"\n{Fore.YELLOW}Program interrupted."
        )