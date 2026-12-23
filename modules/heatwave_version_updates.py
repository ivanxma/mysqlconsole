import re
from functools import lru_cache
from html import unescape
from time import monotonic
from urllib.request import urlopen


HEATWAVE_RELEASE_NOTES_URL = "https://docs.oracle.com/en-us/iaas/releasenotes/services/mysql-database/index.htm"
_CSPU_VERSION_LIST = re.compile(
    r"HeatWave\s+now\s+includes\s+the\s+MySQL\s+Critical\s+Security\s+Patch\s+Updates"
    r"\s*\(CSPUs?\)\s+([^<]{1,300}?)(?:\s+in\s+versions?\b|<)",
    re.IGNORECASE,
)
_PUBLISHED_VERSION = re.compile(r"\b(\d+)\.(\d+)\.(\d+)\.(\d+)\b")
_INSTALLED_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:\.|-u)(\d+)-cloud", re.IGNORECASE)


@lru_cache(maxsize=1)
def _heatwave_published_patches(_cache_window):
    try:
        with urlopen(HEATWAVE_RELEASE_NOTES_URL, timeout=2) as response:
            page = response.read(1024 * 1024).decode("utf-8", errors="replace")
    except OSError:
        return set()

    text = re.sub(r"</?(?:a|code|strong|span)\b[^>]*>", "", page, flags=re.IGNORECASE)
    return {
        tuple(map(int, version))
        for version_list in _CSPU_VERSION_LIST.findall(unescape(text))
        for version in _PUBLISHED_VERSION.findall(version_list)
    }


def heatwave_patch_status(installed_version):
    if not installed_version.lower().endswith("-cloud"):
        return ""

    match = _INSTALLED_VERSION.fullmatch(installed_version)
    if not match:
        return "Installed update level unavailable"
    installed = tuple(map(int, match.groups()))
    patches = _heatwave_published_patches(int(monotonic() // 300))
    latest = max((patch for patch in patches if patch[:3] == installed[:3]), default=None)
    if latest is None:
        return "Update availability unknown"
    if latest > installed:
        return "Update available — " + ".".join(map(str, latest))
    return "No newer patch in OCI release notes"
