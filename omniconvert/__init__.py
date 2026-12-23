"""OmniConvert core package."""

from __future__ import annotations

# pypdf 6.21+ stops parsing a content stream after 2,000,000 tokens.
# Dense local PDFs can exceed that, so OmniConvert raises the budget.
_PDF_STREAM_PARSING_WORK_MAXIMUM_COUNT = 50_000_000


def _raise_pypdf_stream_token_limit() -> None:
    try:
        from pypdf import overwrite_configuration
    except Exception:
        return
    try:
        overwrite_configuration(
            stream_parsing_work_maximum_count=_PDF_STREAM_PARSING_WORK_MAXIMUM_COUNT
        )
    except TypeError:
        return


_raise_pypdf_stream_token_limit()
