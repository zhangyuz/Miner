"""A process of its own: a hostile page can keep trafilatura busy for hours, and only a process can be stopped."""
import json
import resource
import sys

from trafilatura import bare_extraction
from trafilatura.utils import detect_encoding


def article(body: bytes, url: str) -> dict[str, str | None] | None:
    """trafilatura gets no bytes: it would unpack a compressed body to any size."""
    page = body.decode(next(iter(detect_encoding(body)), 'utf-8'), 'replace')
    found = bare_extraction(page, url=url, with_metadata=True)
    return found and {name: getattr(found, name) for name in ('title', 'author', 'text', 'date')}


if __name__ == '__main__':
    address, seconds = sys.argv[1], int(sys.argv[2])
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    print(json.dumps(article(sys.stdin.buffer.read(), address)))
