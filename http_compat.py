"""HTTP compatibility helpers shared by downloader.py and debug.py."""


def brotli_supported():
    # aiohttp advertises "br" whenever a Brotli module is importable, but
    # aiohttp >= 3.13.3 decodes responses with a bounded-output call
    # (max_length), which needs Brotli >= 1.2.0. Older Brotli fails only once
    # a "br" response arrives, so exercise that exact call path up front.
    try:
        from aiohttp.compression_utils import HAS_BROTLI, BrotliDecompressor
        if not HAS_BROTLI:
            return False
        try:
            import brotlicffi as brotli
        except ImportError:
            import brotli
        sample = b"brotli-check"
        # Mirrors aiohttp's HTTP parser: decompress_sync(chunk, max_length=limit + 1)
        out = BrotliDecompressor().decompress_sync(
            brotli.compress(sample), max_length=len(sample) + 1
        )
        return out == sample
    except Exception:
        return False


def apply_encoding_fallback(headers):
    """Return a copy of headers that avoids Brotli when it can't be decoded."""
    headers = dict(headers)
    if not brotli_supported():
        headers["Accept-Encoding"] = "gzip, deflate"
    return headers
