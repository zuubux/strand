"""Pure Markdown/command helpers for the chat transcript (no Qt imports)."""

from __future__ import annotations

import re
from typing import Any

TABLE_LINE_RE = re.compile(r"^[ \t]*\|.*\|[ \t]*$")
KV_LINE_RE = re.compile(r"^[ \t]*[A-Za-z_][\w.-]*[ \t]*(?::|=)[ \t]+\S")
PARAGRAPH_SPLIT_RE = re.compile(r"\n[ \t]*\n")
PIVOT_RE = re.compile(r"\?[\s*_`~\"')\]]*$")  # a trailing question mark (past closing markup)
COMMAND_RE = re.compile(r"^/([A-Za-z]+)(?:[ \t]+(.*))?$", re.DOTALL)
FENCE_RE = re.compile(r"^[ \t]{0,3}```[ \t]*([\w+.#-]*)[ \t]*$")
# Markdown images (`![alt](url)`, `![alt][ref]`, `![alt]`): Qt Quick fetches these over the network.
IMAGE_RE = re.compile(r"!\[([^\]]*)\](?:\((?:[^()]|\([^()]*\))*\)|\[[^\]]*\])?")
# Single source of truth for client-side slash commands: `Bridge.runCommand` dispatch, `HELP_TEXT`
# and the QML autocomplete popover (`Bridge.commands`) all derive from this table.
COMMANDS: tuple[dict[str, Any], ...] = (
    {"name": "new", "syntax": "/new", "summary": "fresh session", "takesArg": False},
    {
        "name": "private",
        "syntax": "/private on|off",
        "summary": "send X-Strand-Allow-Private",
        "takesArg": True,
    },
    {"name": "model", "syntax": "/model <name>", "summary": "switch model", "takesArg": True},
    {
        "name": "remember",
        "syntax": "/remember <note>",
        "summary": "anchor a note into memory",
        "takesArg": True,
    },
    {"name": "help", "syntax": "/help", "summary": "list commands", "takesArg": False},
)
HELP_TEXT = (
    "Commands: "
    + ", ".join(f"{c['syntax']} ({c['summary']})" for c in COMMANDS)
    + ". Ctrl+L new session, Ctrl+D diagnostics, Esc stop/clear."
)


def parse_command(text: str) -> tuple[str, str] | None:
    """Split a client-side slash command into `(name, argument)`, or None for normal prompts.

    Only a single leading `/word` counts, so paths such as `/etc/hosts` are sent upstream.
    """
    match = COMMAND_RE.match(text.strip())
    if not match:
        return None
    return match.group(1).lower(), (match.group(2) or "").strip()


def neutralize_images(text: str) -> str:
    """Replace Markdown image syntax with inert text so Qt Quick never fetches a remote URL.

    `![alt](url)` becomes `[image: alt]` (`[image]` without alt text). The URL is dropped.
    Regular links (`[label](url)`) are untouched.
    """

    def repl(match: re.Match[str]) -> str:
        alt = " ".join(match.group(1).split())
        return f"[image: {alt}]" if alt else "[image]"

    return IMAGE_RE.sub(repl, text)


def split_markdown(text: str) -> list[dict[str, Any]]:
    """Split text into `{code, lang, text}` segments on ``` fences.

    An unclosed fence (a stream still in progress) stays a code segment to the end.
    """
    segments: list[dict[str, Any]] = []
    buf: list[str] = []
    in_code = False
    lang = ""

    def flush() -> None:
        body = "\n".join(buf)
        if in_code or body.strip():
            segments.append({"code": in_code, "lang": lang if in_code else "", "text": body})
        buf.clear()

    for line in text.split("\n"):
        fence = FENCE_RE.match(line)
        if fence and not in_code:
            flush()
            in_code, lang = True, fence.group(1)
        elif fence and in_code and not fence.group(1):
            flush()
            in_code, lang = False, ""
        else:
            buf.append(line)
    flush()
    for segment in segments:
        if not segment["code"]:
            segment["text"] = neutralize_images(segment["text"])
    return segments


def is_diff_block(lang: str, text: str) -> bool:
    """True for a fenced block tagged diff/patch or whose body is a unified diff."""
    if lang.strip().lower() in ("diff", "patch"):
        return True
    return text.startswith("diff --git") or (
        re.search(r"^--- .+\n\+\+\+ .+\n@@ ", text, re.M) is not None
    )


def split_blocks(text: str) -> list[dict[str, Any]]:
    """Presentation blocks `{type, kind, code, lang, text, is_pivot}` for an assistant reply.

    `prose` renders in a conversational bubble; `code` (fences), `table` (markdown pipe tables)
    and `data` (multi-line structured data) break out onto the canvas. `is_pivot` marks a prose
    paragraph ending in a question mark (the volley handing the turn back); QML gives it a wider gap.
    """
    blocks: list[dict[str, Any]] = []

    def add(kind: str, body: str, lang: str = "") -> None:
        pivot = kind == "prose" and PIVOT_RE.search(body.rstrip()) is not None
        if kind == "prose":
            btype = "prose"
        elif kind == "code" and is_diff_block(lang, body):
            btype = "diff"
        else:
            btype = "code"
        blocks.append(
            {
                "type": btype,
                "kind": kind,
                "code": kind in ("code", "data"),
                "lang": lang,
                "text": body,
                "is_pivot": pivot,
            }
        )

    for segment in split_markdown(text):
        if segment["code"]:
            add("code", segment["text"], segment["lang"])
            continue
        lines = segment["text"].split("\n")
        prose: list[str] = []

        def flush_prose() -> None:
            body = "\n".join(prose)
            # Blank-line separated paragraphs are individual conversational bubbles.
            for paragraph in PARAGRAPH_SPLIT_RE.split(body):
                if paragraph.strip():
                    add("prose", paragraph.strip("\n"))
            prose.clear()

        i = 0
        while i < len(lines):
            line = lines[i]
            run, kind, minimum = i, "", 0
            if TABLE_LINE_RE.match(line):
                while run < len(lines) and TABLE_LINE_RE.match(lines[run]):
                    run += 1
                kind, minimum = "table", 2
            elif KV_LINE_RE.match(line):
                while run < len(lines) and KV_LINE_RE.match(lines[run]):
                    run += 1
                kind, minimum = "data", 3
            elif line.strip() in ("{", "["):
                while run < len(lines) and lines[run].strip():
                    run += 1
                kind, minimum = "data", 3
            if kind and run - i >= minimum:
                flush_prose()
                add(kind, "\n".join(lines[i:run]), kind)
                i = run
            else:
                prose.append(line)
                i += 1
        flush_prose()
    return blocks


__all__ = [
    "COMMAND_RE",
    "FENCE_RE",
    "COMMANDS",
    "HELP_TEXT",
    "IMAGE_RE",
    "KV_LINE_RE",
    "PARAGRAPH_SPLIT_RE",
    "PIVOT_RE",
    "TABLE_LINE_RE",
    "is_diff_block",
    "neutralize_images",
    "parse_command",
    "split_blocks",
    "split_markdown",
]
