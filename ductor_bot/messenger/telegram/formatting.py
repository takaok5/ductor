"""Convert standard Markdown to Telegram-compatible HTML.

Telegram HTML supports: <b>, <i>, <s>, <u>, <code>, <pre>, <a href>,
<blockquote>, <tg-spoiler>.  This module converts Claude's Markdown output
into that subset so messages render properly in Telegram clients.
"""

from __future__ import annotations

import html
import re

from ductor_bot.files.tags import is_local_file_reference, normalize_file_reference_target
from ductor_bot.messenger.telegram.buttons import strip_button_syntax
from ductor_bot.text.response_format import split_tool_label

TELEGRAM_MSG_LIMIT = 4096
"""Maximum characters per Telegram message."""

_SENTINEL = "\x00"
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\n]+)\)")


def _placeholder(kind: str, idx: int) -> str:
    return f"{_SENTINEL}{kind}{idx}{_SENTINEL}"


def _parse_table_row(line: str) -> list[str]:
    """Split a Markdown table row into stripped cell values."""
    stripped = line.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator_row(line: str) -> bool:
    """Check if a line is a Markdown table separator (e.g. |---|---|)."""
    return bool(re.match(r"^\s*\|?[\s:]*-{2,}[\s:]*(\|[\s:]*-{2,}[\s:]*)*\|?\s*$", line))


def _format_table(lines: list[str]) -> str:
    """Convert parsed Markdown table lines into a column-aligned monospace block."""
    rows: list[list[str]] = []
    for line in lines:
        if _is_separator_row(line):
            continue
        rows.append(_parse_table_row(line))

    if not rows:
        return "\n".join(lines)

    n_cols = max(len(r) for r in rows)
    for row in rows:
        row.extend("" for _ in range(n_cols - len(row)))

    widths = [max(len(row[c]) for row in rows) for c in range(n_cols)]

    out: list[str] = []
    for i, row in enumerate(rows):
        cells = [cell.ljust(widths[c]) for c, cell in enumerate(row)]
        out.append("  ".join(cells))
        if i == 0 and len(rows) > 1:
            out.append("  ".join("\u2500" * w for w in widths))
    return "\n".join(out)


def _convert_blockquotes(text: str) -> str:
    """Wrap consecutive ``> `` lines in ``<blockquote>`` tags."""
    lines = text.split("\n")
    result: list[str] = []
    quote_buf: list[str] = []
    escaped_gt = "&gt; "

    for line in lines:
        if line.startswith(escaped_gt):
            quote_buf.append(line[len(escaped_gt) :])
        else:
            if quote_buf:
                result.append("<blockquote>" + "\n".join(quote_buf) + "</blockquote>")
                quote_buf = []
            result.append(line)
    if quote_buf:
        result.append("<blockquote>" + "\n".join(quote_buf) + "</blockquote>")
    return "\n".join(result)


def _extract_tables(src: str) -> tuple[str, list[str]]:
    """Find consecutive Markdown table rows and replace with placeholders."""
    table_blocks: list[str] = []
    out_lines: list[str] = []
    table_buf: list[str] = []

    def _flush() -> None:
        if len(table_buf) >= 2:
            idx = len(table_blocks)
            table_blocks.append(_format_table(table_buf))
            out_lines.append(_placeholder("TB", idx))
        else:
            out_lines.extend(table_buf)
        table_buf.clear()

    for line in src.split("\n"):
        if "|" in line and re.search(r"\|.*\|", line.strip()):
            table_buf.append(line)
        else:
            if table_buf:
                _flush()
            out_lines.append(line)
    if table_buf:
        _flush()
    return "\n".join(out_lines), table_blocks


def markdown_to_telegram_html(text: str) -> str:
    """Convert Markdown text to Telegram-compatible HTML.

    Handles: code blocks, inline code, bold, italic, strikethrough,
    links, headings, blockquotes, horizontal rules, tables, and list bullets.
    """
    text = strip_button_syntax(text)

    code_blocks: list[tuple[str, str]] = []
    inline_codes: list[str] = []

    def _save_code_block(m: re.Match[str]) -> str:
        lang = m.group(1) or ""
        code = m.group(2)
        idx = len(code_blocks)
        code_blocks.append((lang, code))
        return _placeholder("CB", idx)

    text = re.sub(r"```(\w*)\n(.*?)```", _save_code_block, text, flags=re.DOTALL)
    text, table_blocks = _extract_tables(text)

    def _save_inline_code(m: re.Match[str]) -> str:
        idx = len(inline_codes)
        inline_codes.append(m.group(1))
        return _placeholder("IC", idx)

    text = re.sub(r"`([^`\n]+)`", _save_inline_code, text)
    text = _strip_local_file_link_targets(text)
    text = html.escape(text)

    text = re.sub(r"^#{1,6}\s+(.+)$", r"<b>\1</b>", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.DOTALL)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"(?<!\w)_(?!_)(.+?)(?<!_)_(?!\w)", r"<i>\1</i>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text)
    text = _convert_blockquotes(text)
    text = re.sub(r"^[-*]{3,}$", "\u2014\u2014\u2014", text, flags=re.MULTILINE)
    text = re.sub(r"^- ", "\u2022 ", text, flags=re.MULTILINE)

    for i, code in enumerate(inline_codes):
        text = text.replace(_placeholder("IC", i), f"<code>{html.escape(code)}</code>")

    for i, table_text in enumerate(table_blocks):
        text = text.replace(_placeholder("TB", i), f"<pre>{html.escape(table_text)}</pre>")

    for i, (lang, code) in enumerate(code_blocks):
        escaped = html.escape(code)
        if lang:
            block = f'<pre><code class="language-{html.escape(lang)}">{escaped}</code></pre>'
        else:
            block = f"<pre>{escaped}</pre>"
        text = text.replace(_placeholder("CB", i), block)

    return text


def format_tool_indicator_html(tool_name: str, *, count: int = 1) -> str:
    """Render a Telegram tool indicator, compacting long shell commands."""
    display_name, detail = split_tool_label(tool_name)
    suffix = f" x{count}" if count > 1 else ""
    indicator = f"<b>[TOOL: {html.escape(display_name)}]{suffix}</b>"
    if not detail:
        return indicator
    escaped_detail = html.escape(detail)
    return f"{indicator}\n<blockquote expandable><code>{escaped_detail}</code></blockquote>"


def _strip_local_file_link_targets(text: str) -> str:
    """Render local file links as plain text instead of unreachable hrefs."""

    def replace(match: re.Match[str]) -> str:
        label = match.group(1)
        target = match.group(2)
        if not is_local_file_reference(target):
            return match.group(0)
        return f"{label} ({normalize_file_reference_target(target)})"

    return _MARKDOWN_LINK_RE.sub(replace, text)


def _hard_split(text: str, max_len: int) -> list[str]:
    return [text[offset : offset + max_len] for offset in range(0, len(text), max_len)]


def _split_oversized_paragraph(text: str, max_len: int) -> list[str]:
    """Split one oversized paragraph while preserving line order."""
    chunks: list[str] = []
    current = ""

    for line in text.split("\n"):
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= max_len:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(line) <= max_len:
            current = line
        else:
            chunks.extend(_hard_split(line, max_len))

    if current:
        chunks.append(current)
    return chunks


def split_html_message(text: str, max_len: int = TELEGRAM_MSG_LIMIT) -> list[str]:
    """Split an HTML message into chunks that fit Telegram's limit.

    Splits on paragraph boundaries (double newline) first, then single
    newlines, then hard character splits as a last resort.
    """
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current = ""

    for para in text.split("\n\n"):
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= max_len:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(para) <= max_len:
            current = para
        else:
            chunks.extend(_split_oversized_paragraph(para, max_len))

    if current:
        chunks.append(current)

    return chunks
