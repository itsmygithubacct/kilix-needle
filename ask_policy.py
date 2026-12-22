"""Human Ask consent and preview intent, independent of routing and models."""
from __future__ import annotations

import re


_PREFIX = re.compile(
    r"^\s*(?:(?:please|just|only|can you|could you|would you)[ ,]+)*"
    r"(?:(?:show\s+(?:me\s+)?(?:a\s+|the\s+)?)?"
    r"(?:plan|preview|dry[- ]run)(?:\s+only)?(?:\s+(?:of|for))?|--(?:plan|preview|dry-run))"
    r"(?:\s*[:,]\s*|\s+|$)", re.I)
_SUFFIX = re.compile(
    r"(?:\s*[,;]\s*|\s+)(?:--(?:preview|dry-run|plan)|(?:as\s+a\s+)?dry[- ]run(?:\s+only)?"
    r"|(?:plan|preview)\s+only|as\s+a\s+(?:plan|preview))[\s.!]*$", re.I)


def preview(request: str) -> tuple[str, bool]:
    """Strip a plan directive, preserving a scoped file preview and payloads."""
    if match := _PREFIX.match(request):
        import files_job
        try:
            if any(a.kind == "preview_file" for a in files_job.parse(request)):
                return request, False
        except ValueError:
            pass
        return request[match.end():].strip(), True
    if match := _SUFFIX.search(request):
        # An unpunctuated ending can be the literal payload itself. A
        # comma, semicolon or explicit flag makes the outer request a plan.
        if not match[0].lstrip().startswith((",", ";", "--")):
            import commands_contract
            for call in commands_contract.exact_calls(request) or []:
                if {"task", "text"} & call["arguments"].keys():
                    return request, False
        return request[:match.start()].strip(), True
    return request, False
