import re
from urllib.parse import urlsplit

import tldextract

from constants import IRAN_TLDS

DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# The bundled Public Suffix List keeps extraction independent of a network request.
extract_suffix = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)


def domain_hostname(value: str) -> str:
    """Return a normalized DNS hostname from a domain or HTTP(S) URL."""
    value = value.strip()
    try:
        url = urlsplit(value if "://" in value else f"//{value}")
        if url.scheme not in ("", "http", "https") or not url.hostname:
            return ""
        hostname = url.hostname.encode("idna").decode("ascii").lower().removesuffix(".")
    except (UnicodeError, ValueError):
        return ""

    labels = hostname.split(".")
    if len(labels) < 2 or labels[-1].isdigit() or len(hostname) > 253:
        return ""
    if not all(DNS_LABEL.fullmatch(label) for label in labels):
        return ""
    return hostname


def is_ir(hostname: str) -> bool:
    return hostname.rpartition(".")[2] in IRAN_TLDS


def extract_registered_domain(hostname: str) -> str:
    result = extract_suffix(hostname)
    return f"{result.domain}.{result.suffix}" if result.domain and result.suffix else ""


def save_to_file(path: str, content: str):
    with open(path, "w", encoding="utf-8") as file:
        file.write(content)
