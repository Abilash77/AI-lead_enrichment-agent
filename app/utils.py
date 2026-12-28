from urllib.parse import urljoin, urlsplit, urlunsplit


def canonical(url: str, base: str = "") -> str | None:
    try:
        parts = urlsplit(urljoin(base, url))
        host = parts.hostname
        if (parts.scheme not in {"https", "http"} or not host
                or parts.username or parts.password or parts.port is not None
                or "\\" in parts.netloc or "%" in parts.netloc):
            return None
        return urlunsplit((parts.scheme, host.lower(), parts.path or "/", parts.query, ""))
    except ValueError:
        return None


def internal(url: str, domain: str) -> bool:
    normalized = canonical(url)
    if normalized is None:
        return False
    host = urlsplit(normalized).hostname or ""
    return host == domain or host.endswith("." + domain)


def domain_name(value: str) -> str:
    url = canonical(value if "://" in value else "https://" + value)
    if url is None:
        raise ValueError(f"Invalid domain: {value}")
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    labels = host.split(".")
    if (len(labels) < 2 or not labels[-1].isalpha() or any(
        not label or not label.isascii() or not label.replace("-", "").isalnum()
        or label.startswith("-") or label.endswith("-") for label in labels
    )):
        raise ValueError(f"Invalid public domain: {value}")
    return host
