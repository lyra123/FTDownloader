
import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urljoin

import aiohttp

from http_compat import apply_encoding_fallback


BASE_URL = "https://faptap.net"
TIMEOUT = aiohttp.ClientTimeout(total=30)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

SAVE_CSV = True


# ============================================================
# GENERAL HELPERS
# ============================================================

def heading(title):
    print("\n" + "=" * 75)
    print(title)
    print("=" * 75)


def extract_video_id(url):
    match = re.search(r"/v/(\d+)", url)

    if not match:
        raise ValueError("Could not extract video ID from URL")

    return match.group(1)


def print_json(data, limit=12000):
    output = json.dumps(
        data,
        indent=4,
        ensure_ascii=False
    )

    if len(output) > limit:
        print(output[:limit])
        print("\n... JSON OUTPUT TRUNCATED ...")
    else:
        print(output)


def get_cookie_names(session):
    return sorted({
        cookie.key
        for cookie in session.cookie_jar
    })


def create_session():
    return aiohttp.ClientSession(
        headers=apply_encoding_fallback(HEADERS),
        cookie_jar=aiohttp.CookieJar()
    )


# ============================================================
# SCRIPT URL DISCOVERY
# ============================================================

def find_script_url(obj, path="root"):

    if isinstance(obj, dict):

        script = obj.get("script")

        if isinstance(script, dict):
            url = script.get("url")

            if isinstance(url, str) and url.strip():
                print(f"Found script URL at: {path}.script.url")
                return url.strip()

        for key in (
            "script_url",
            "csv_url",
            "funscript_url"
        ):
            value = obj.get(key)

            if isinstance(value, str) and value.strip():
                print(f"Found script URL at: {path}.{key}")
                return value.strip()

        for key, value in obj.items():
            result = find_script_url(
                value,
                f"{path}.{key}"
            )

            if result:
                return result

    elif isinstance(obj, list):

        for index, value in enumerate(obj):
            result = find_script_url(
                value,
                f"{path}[{index}]"
            )

            if result:
                return result

    return None


def build_csv_url(script_url):

    if script_url.startswith(("http://", "https://")):
        return script_url

    if script_url.startswith("/api/"):
        return urljoin(BASE_URL, script_url)

    return urljoin(
        BASE_URL + "/api/assets/",
        script_url.lstrip("/")
    )


# ============================================================
# HTTP REQUEST DIAGNOSTICS
# ============================================================

async def request_endpoint(
    session,
    url,
    label,
    headers=None
):

    heading(label)

    print("REQUEST URL:", url)

    try:
        async with session.get(
            url,
            headers=headers,
            timeout=TIMEOUT,
            allow_redirects=True
        ) as response:

            body = await response.read()

            print("\nRESPONSE DETAILS")
            print("-" * 50)

            print("HTTP STATUS:       ", response.status)
            print("REQUEST URL:       ", response.request_info.url)
            print("FINAL URL:         ", response.url)
            print("REDIRECT HISTORY:  ", len(response.history))
            print("CONTENT TYPE:      ", response.headers.get("Content-Type"))
            print("CONTENT LENGTH:    ", len(body))
            print("SERVER:            ", response.headers.get("Server"))
            print("LOCATION:          ", response.headers.get("Location"))
            print("WWW-AUTHENTICATE:  ", response.headers.get("WWW-Authenticate"))

            print("\nRESPONSE HEADERS")

            for key, value in response.headers.items():
                if key.lower() == "set-cookie":
                    print(f"{key}: [REDACTED]")
                else:
                    print(f"{key}: {value}")

            print("\nREDIRECT HISTORY")

            for previous in response.history:
                print(previous.status, previous.url)

            print("\nSESSION COOKIE NAMES:")
            print(get_cookie_names(session))

            if body:
                print("\nBODY PREVIEW")
                print("-" * 50)

                print(
                    body[:1000].decode(
                        "utf-8",
                        errors="replace"
                    )
                )

            return response.status, body, response.headers

    except Exception as exc:
        print("REQUEST FAILED:", type(exc).__name__, str(exc))
        return None, b"", {}


# ============================================================
# METADATA API
# ============================================================

async def fetch_metadata(session, video_id):

    url = f"{BASE_URL}/api/videos/{video_id}"

    status, body, _ = await request_endpoint(
        session,
        url,
        "[2] VIDEO METADATA API"
    )

    if status != 200:
        return None, None

    try:
        data = json.loads(body.decode("utf-8"))

    except Exception as exc:
        print("Metadata JSON error:", repr(exc))
        return None, None

    heading("[3] COMPLETE METADATA JSON")
    print_json(data)

    heading("[4] SCRIPT / CSV URL DISCOVERY")

    script_url = find_script_url(data)

    if not script_url:
        print("No script URL found.")
        return data, None

    csv_url = build_csv_url(script_url)

    print("SCRIPT VALUE:", script_url)
    print("CSV URL:", csv_url)

    return data, csv_url


# ============================================================
# BUNNY SOURCES API
# ============================================================

async def discover_bunny_sources(session, video_id):

    url = f"{BASE_URL}/api/videos/{video_id}/bunny-sources"

    status, body, _ = await request_endpoint(
        session,
        url,
        "[5] BUNNY SOURCES API"
    )

    if status != 200:
        return None

    try:
        data = json.loads(body.decode("utf-8"))

    except Exception:
        print("Bunny response was not valid JSON.")
        return None

    heading("[6] BUNNY SOURCE JSON")
    print_json(data)

    return data


# ============================================================
# VIDEO QUALITY DISCOVERY
# ============================================================

def discover_qualities(data):

    urls = []

    def walk(obj):

        if isinstance(obj, dict):
            for value in obj.values():
                walk(value)

        elif isinstance(obj, list):
            for value in obj:
                walk(value)

        elif isinstance(obj, str):
            if ".m3u8" in obj or ".mp4" in obj:
                urls.append(obj)

    walk(data)

    results = []

    for url in dict.fromkeys(urls):

        match = re.search(r"/(\d+)p/", url)

        if not match:
            match = re.search(r"play_(\d+)p\.mp4", url)

        quality = int(match.group(1)) if match else None

        results.append({
            "quality": quality,
            "url": url,
            "format": "hls" if ".m3u8" in url else "mp4"
        })

    return results


def build_candidate_urls(qualities):

    heading("[7] VIDEO QUALITY AND CANDIDATE URLS")

    for item in qualities:

        quality = item["quality"]
        url = item["url"]
        fmt = item["format"]

        print("\nQuality:", f"{quality}p" if quality else "Unknown")
        print("Format:", fmt)
        print("URL:", url)

        if fmt == "hls" and quality:

            mp4_url = re.sub(
                r"/\d+p/video\.m3u8$",
                f"/play_{quality}p.mp4",
                url
            )

            print({
                "hls_url": url,
                "mp4_url": mp4_url
            })


# ============================================================
# CSV VALIDATION AND SAVING
# ============================================================

def validate_csv(body, headers):

    content_type = headers.get("Content-Type", "").lower()

    preview = body[:1000].decode(
        "utf-8",
        errors="replace"
    )

    heading("CSV CONTENT VALIDATION")

    print("Content-Type:", content_type)
    print("Bytes received:", len(body))

    if not body:
        print("INVALID: Empty response.")
        return False

    if "text/html" in content_type or "<html" in preview.lower():
        print("INVALID: HTML response.")
        return False

    if "json" in content_type or preview.lstrip().startswith(("{", "[")):
        print("INVALID: JSON response.")
        return False

    print("Response is not obviously HTML or JSON.")

    if "," in preview or "\n" in preview:
        print("LIKELY CSV/TEXT DATA.")
        return True

    print("CSV format not confirmed. Inspect body manually.")
    return False


def save_csv(body, video_id, test_name):

    if not SAVE_CSV:
        return

    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", test_name)

    filename = Path(
        f"faptap_{video_id}_{safe_name}.csv"
    )

    filename.write_bytes(body)

    print("SAVED RESPONSE:", filename.resolve())


async def test_csv(
    session,
    csv_url,
    video_id,
    label,
    headers=None
):

    status, body, response_headers = await request_endpoint(
        session,
        csv_url,
        label,
        headers=headers
    )

    if status == 200:

        print("\nCSV TEST RESULT: HTTP 200")

        valid = validate_csv(
            body,
            response_headers
        )

        if valid:
            save_csv(
                body,
                video_id,
                label
            )

    elif status == 401:
        print("\nCSV TEST RESULT: UNAUTHORIZED (401)")

    elif status == 403:
        print("\nCSV TEST RESULT: FORBIDDEN (403)")

    else:
        print("\nCSV TEST RESULT:", status)

    return status


# ============================================================
# SESSION INITIALIZATION
# ============================================================

async def initialize_homepage(session):

    heading("HOMEPAGE SESSION INITIALIZATION")

    print("Cookies before homepage:", get_cookie_names(session))

    status, _, _ = await request_endpoint(
        session,
        BASE_URL,
        "HOMEPAGE REQUEST"
    )

    print("\nCookies after homepage:", get_cookie_names(session))

    return status


# ============================================================
# CSV TESTS 1-4
# ============================================================

async def run_csv_tests(csv_url, video_id):

    heading("[8] PRIMARY CSV TESTS")

    results = {}

    # Test 1: Cold request.
    async with create_session() as session:

        results["cold"] = await test_csv(
            session,
            csv_url,
            video_id,
            "CSV_COLD"
        )

    # Test 2: Homepage first, no additional headers.
    async with create_session() as session:

        await initialize_homepage(session)

        results["homepage"] = await test_csv(
            session,
            csv_url,
            video_id,
            "CSV_HOMEPAGE"
        )

    # Test 3: Metadata first.
    async with create_session() as session:

        await fetch_metadata(session, video_id)

        results["metadata"] = await test_csv(
            session,
            csv_url,
            video_id,
            "CSV_METADATA"
        )

    # Test 4: Homepage + Referer + Origin.
    async with create_session() as session:

        await initialize_homepage(session)

        results["browser_headers"] = await test_csv(
            session,
            csv_url,
            video_id,
            "CSV_BROWSER_HEADERS",
            headers={
                "Referer": BASE_URL + "/",
                "Origin": BASE_URL,
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin"
            }
        )

    return results


# ============================================================
# CSV HEADER ISOLATION TESTS
# ============================================================

async def isolate_csv_headers(csv_url, video_id):

    heading("[9] HEADER ISOLATION TESTS")

    results = {}

    tests = {
        "referer_only": {
            "Referer": BASE_URL + "/"
        },
        "origin_only": {
            "Origin": BASE_URL
        }
    }

    for name, extra_headers in tests.items():

        # These tests deliberately do NOT visit the homepage.
        async with create_session() as session:

            results[name] = await test_csv(
                session,
                csv_url,
                video_id,
                f"CSV_{name.upper()}_NO_WARMUP",
                headers=extra_headers
            )

    return results


# ============================================================
# FINAL RESULTS
# ============================================================

def print_results(primary, isolation):

    heading("[10] FINAL COMPARISON")

    results = {
        **primary,
        **isolation
    }

    for name, status in results.items():
        print(f"{name:25} HTTP {status}")

    print("\nOBSERVATIONS")

    if primary.get("cold") == 401 and primary.get("homepage") == 200:
        print("- Homepage initialization changes CSV access.")

    if primary.get("metadata") == 401:
        print("- Metadata alone does not establish CSV access.")

    if isolation.get("referer_only") == 200:
        print("- Referer works without homepage initialization.")

    if isolation.get("origin_only") == 200:
        print("- Origin works without homepage initialization.")

    if (
        isolation.get("referer_only") == 401
        and isolation.get("origin_only") == 401
        and primary.get("homepage") == 200
    ):
        print("- Homepage session state appears important.")

    if any(status == 200 for status in results.values()):
        print("- At least one request returned HTTP 200.")
        print("- Check saved files to inspect actual CSV content.")

    print("\nThese observations do not prove the server's")
    print("internal authorization mechanism.")


# ============================================================
# MAIN
# ============================================================

async def main():

    heading("FAPTAP ADAPTER DEBUGGER")

    print("Paste a video URL, or type 'exit' to quit.")

    while True:

        video_url = input("\nFapTap URL > ").strip()

        if video_url.lower() == "exit":
            break

        try:
            video_id = extract_video_id(video_url)

        except ValueError as exc:
            print(exc)
            continue

        heading("VIDEO TEST")

        print("VIDEO URL:", video_url)
        print("VIDEO ID:", video_id)

        async with create_session() as session:

            metadata, csv_url = await fetch_metadata(
                session,
                video_id
            )

            bunny_data = await discover_bunny_sources(
                session,
                video_id
            )

            if bunny_data:
                qualities = discover_qualities(bunny_data)
                build_candidate_urls(qualities)
            else:
                print("No Bunny source data available.")

        if not csv_url:

            heading("CSV TEST SKIPPED")
            print("No CSV URL found in metadata.")
            print("Inspect metadata JSON above.")

            continue

        print("\nDISCOVERED CSV URL:")
        print(csv_url)

        primary = await run_csv_tests(
            csv_url,
            video_id
        )

        isolation = await isolate_csv_headers(
            csv_url,
            video_id
        )

        print_results(
            primary,
            isolation
        )

        heading("VIDEO TEST COMPLETE")


if __name__ == "__main__":
    asyncio.run(main())
