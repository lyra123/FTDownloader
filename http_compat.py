"""HTTP compatibility helpers shared by downloader.py and debug.py."""


def brotli_supported():
    # aiohttp advertises "br" whenever a Brotli library is importable, but
    # aiohttp >= 3.13 needs Brotli >= 1.2.0. Probe the real decode path so
    # an old install falls back to gzip/deflate instead of failing.
    try:
        from aiohttp.compression_utils import HAS_BROTLI, BrotliDecompressor
        if not HAS_BROTLI:
            return False
        try:
            import brotlicffi as brotli
        except ImportError:
            import brotli
        sample = b"brotli-check"
        return BrotliDecompressor().decompress_sync(brotli.compress(sample)) == sample
    except Exception:
        return False


def apply_encoding_fallback(headers):
    """Return a copy of headers that avoids Brotli when it can't be decoded."""
    headers = dict(headers)
    if not brotli_supported():
        headers["Accept-Encoding"] = "gzip, deflate"
    return headers
