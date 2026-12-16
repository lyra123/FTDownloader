import logging
import re
import aiohttp

from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urljoin

logger = logging.getLogger("Downloader.Providers.FapTap")

class FapTapAdapter:
    BASE_URL = "https://faptap.net"
    URL_PATTERN = re.compile(r"/v/(\d+)")

    def __init__(
        self,
        clean_title_fn: Callable[[str], str],
        safe_filename_fn: Callable[[str], str],
    ):
        self.clean_title = clean_title_fn
        self.safe_filename = safe_filename_fn

    @classmethod
    def supports(cls, video_url: str) -> bool:
        return bool(cls.URL_PATTERN.search(video_url))

    @classmethod
    def extract_video_id(cls, video_url: str) -> Optional[str]:
        match = cls.URL_PATTERN.search(video_url)
        return match.group(1) if match else None

#Visit the homepage before requesting protected script assets to retain cookies throughout session. 

    async def _initialize_session(self, session: aiohttp.ClientSession) -> None:
        logger.info("Initializing FapTap homepage session...")
        try:
            async with session.get(f"{self.BASE_URL}/") as resp:
                await resp.read()
                if resp.status != 200:
                    raise RuntimeError(
                        f"FapTap homepage initialization failed "
                        f"(HTTP {resp.status})"
                    )
                logger.info("FapTap homepage session initialized (HTTP %s)", resp.status)
        except Exception:
            logger.exception("Failed to initialize FapTap session")
            raise

    async def resolve(
        self,
        session: aiohttp.ClientSession,
        video_url: str,
        highest_quality: bool = True,
    ) -> Dict[str, Any]:

        #Resolve title, script CSV URL, and ranked video stream candidates

        video_id = self.extract_video_id(video_url)
        if not video_id:
            raise ValueError("Invalid FapTap video URL format")

        # IMPORTANT: Use the same session

        await self._initialize_session(session)
        api_url = f"{self.BASE_URL}/api/videos/{video_id}"
        logger.info("Fetching metadata for video ID: %s", video_id)
        async with session.get(api_url) as resp:
            if resp.status != 200:
                raise RuntimeError(
                    f"Failed to fetch metadata (HTTP {resp.status})"
                )
            payload = await resp.json()
            data = payload.get("data", {})
        logger.info("Metadata successfully retrieved for %s", video_id)
        raw_title = data.get("name") or video_id
        title = self.safe_filename(self.clean_title(raw_title))
        script_info = data.get("script") or {}
        script_rel = script_info.get("url")
        if not script_rel:
            raise RuntimeError("Missing script URL in video metadata")
        csv_base = f"{self.BASE_URL}/api/assets/"
        csv_url = urljoin(csv_base, script_rel.lstrip("/"))
        logger.info("Resolved script CSV URL for %s", video_id)
        qualities = await self._discover_sources(
            session,
            video_id,
            data,
            highest_quality,
        )
        return {
            "video_id": video_id,
            "source_url": f"{self.BASE_URL}/v/{video_id}",
            "title": title,
            "csv_url": csv_url,
            "qualities": qualities,
        }

    async def _discover_sources(
        self,
        session: aiohttp.ClientSession,
        video_id: str,
        metadata: Dict[str, Any],
        highest_quality: bool,
    ) -> List[Dict[str, Any]]:
        available_qualities: List[Dict[str, Any]] = []

        # 1. Primary source discovery via bunny-sources API

        bunny_url = f"{self.BASE_URL}/api/videos/{video_id}/bunny-sources"
        try:
            async with session.get(bunny_url) as b_resp:
                if b_resp.status == 200:
                    b_data = await b_resp.json()
                    for src in b_data.get("data", []):
                        q = src.get("quality")
                        u = src.get("url")
                        if q and u:
                            available_qualities.append({
                                "quality": int(q),
                                "url": u,
                                "format": src.get("format"),
                            })
                else:
                    logger.warning(
                        "Bunny source request returned HTTP %s for %s",
                        b_resp.status,
                        video_id,
                    )
        except Exception as exc:
            logger.warning(
                "Failed to fetch bunny-sources for %s: %s",
                video_id,
                exc,
            )

        # 2. Fallback discovery via self-hosted iframe / playlist.m3u8

        if not available_qualities:
            iframe_url = metadata.get("stream_url_selfhosted")
            if iframe_url:
                try:
                    async with session.get(iframe_url) as iframe_resp:
                        iframe_html = await iframe_resp.text()
                    base_match = re.search(
                        r'(https://[^"]+)/play_\d+p\.mp4',
                        iframe_html,
                    )
                    base_video_url = (
                        base_match.group(1) if base_match else None
                    )
                    if base_video_url:
                        try:
                            async with session.get(
                                f"{base_video_url}/playlist.m3u8",
                                headers={
                                    "Referer": f"{self.BASE_URL}/"
                                },
                            ) as pl_resp:
                                if pl_resp.status == 200:
                                    pl_text = await pl_resp.text()
                                    for q in set(
                                        re.findall(
                                            r"(\d+)p/video\.m3u8",
                                            pl_text,
                                        )
                                    ):
                                        available_qualities.append({
                                            "quality": int(q),
                                            "url": (
                                                f"{base_video_url}/"
                                                f"{q}p/video.m3u8"
                                            ),
                                            "format": "hls",
                                        })
                        except Exception as exc:
                            logger.warning(
                                "Failed to scrape playlist.m3u8 "
                                "for %s: %s",
                                video_id,
                                exc,
                            )
                    # MP4 fallback if playlist discovery failed
                    if not available_qualities and base_video_url:
                        for q in set(
                            re.findall(
                                r'https://[^"]+/play_(\d+)p\.mp4',
                                iframe_html,
                            )
                        ):
                            available_qualities.append({
                                "quality": int(q),
                                "url": (
                                    f"{base_video_url}/play_{q}p.mp4"
                                ),
                                "format": "mp4",
                            })
                except Exception as exc:
                    logger.warning(
                        "Failed iframe fallback discovery for %s: %s",
                        video_id,
                        exc,
                    )
        available_qualities.sort(
            key=lambda item: item["quality"],
            reverse=highest_quality,
        )
        return available_qualities
    
    @staticmethod
    def build_candidate_urls(
        q_info: Dict[str, Any],
    ) -> Dict[str, Optional[str]]:
        """Return direct MP4 candidate URL and HLS playlist candidate URL."""
        q_val = q_info["quality"]
        q_url = q_info.get("url")
        fmt = q_info.get("format")
        mp4_url = q_url if fmt == "mp4" else None
        hls_url = (
            q_url
            if (fmt == "hls" or (q_url and "video.m3u8" in q_url))
            else None
        )
        if not mp4_url and q_url:
            q_match = re.search(r"/(\d+)p/", q_url)
            label = q_match.group(1) if q_match else str(q_val)
            if "/video.m3u8" in q_url:
                mp4_url = (
                    q_url.split("/video.m3u8")[0].rsplit("/", 1)[0]
                    + f"/play_{label}p.mp4"
                )
            else:
                mp4_url = (
                    q_url.rsplit("/", 1)[0]
                    + f"/play_{label}p.mp4"
                )
        return {
            "mp4_url": mp4_url,
            "hls_url": hls_url,
        }