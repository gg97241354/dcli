class DCInsideError(Exception):
    """A network, access, or page-format error suitable for CLI display."""


class EmptyPageError(DCInsideError):
    """The server answered an HTML page request without a document."""

    def __init__(self, context, status, *, retried=True):
        retry = ", 재조회 1회" if retried else ""
        super().__init__(f"{context}: 서버 응답 본문이 비어 있습니다 (HTTP {status}{retry}). 잠시 후 다시 시도하세요.")


class EndOfGalleryError(DCInsideError):
    """The gallery redirected an out-of-range list page back to its first page."""
