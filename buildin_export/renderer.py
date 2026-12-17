"""Преобразование блоков Buildin в Markdown.

Алгоритм вдохновлён встроенным Markdown-экспортом Buildin, но расширен:
ссылки на вложенные страницы переписываются на локальные файлы, изображения
и вложения — на скачанные файлы, таблицы и коллекции собираются в GFM-таблицы.
"""

from __future__ import annotations

import json
import posixpath
import re
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import unquote, urlsplit

from .urls import (
    UUID_RE,
    BuildinUrl,
    is_safe_link,
    page_id_from_link,
)

# ---------------------------------------------------------------------------
# Числовые типы блоков внутреннего API Buildin
# ---------------------------------------------------------------------------
(DOC_PAGE, TEXTAREA, LINK_PAGE, TODO, LIST, ORDER_LIST, FOLD_LIST, HEADER,
 IMAGE, DIVIDER, COLUMN_LIST, COLUMN, QUOTE, MARK, FILE, FOLDER, REFERENCE,
 COLLECTION, COLLECTION_VIEW_PAGE, COLLECTION_VIEW, EMBED, BOOKMARK,
 COPY_INDICATOR, EQUATION, SUMMARY_PAGE, CODE, EXTERNAL_FILE, TABLE, TABLE_ROW,
 REFERENCE_COLLECTION, TEMPLATE, SYNC_CONTAINER, SYNC_REFERENCE,
 REFERENCE_COLLECTION_PAGE, PDF_PAGE, PDF_ANNOTATION, MIND_MAPPING,
 MIND_MAPPING_PAGE, TOGGLE_HEADER, AD, CHART, CHART_PAGE, WIKI, MEETING_SLOT,
 WHITEBOARD, WHITEBOARD_PAGE) = range(46)

COLLECTION_TYPES = {
    COLLECTION, COLLECTION_VIEW_PAGE, COLLECTION_VIEW,
    REFERENCE_COLLECTION, REFERENCE_COLLECTION_PAGE,
}
PAGE_LIKE_TYPES = {
    DOC_PAGE, COLLECTION_VIEW_PAGE, SUMMARY_PAGE, PDF_PAGE,
    MIND_MAPPING_PAGE, WIKI, WHITEBOARD_PAGE,
}
TRANSPARENT_TYPES = {
    COLUMN_LIST, COLUMN, TEMPLATE, SYNC_CONTAINER,
    COPY_INDICATOR, MEETING_SLOT,
}

SEG_TEXT, SEG_DATE, SEG_EMOJI, SEG_URL, SEG_PAGE_URL, SEG_CODE, SEG_DATETIME, \
    SEG_USER, SEG_EQUATION, SEG_MENTION_BLOCK = range(10)

_STYLE_ORDER = ["code", "lineThrough", "italic", "bold"]
_STYLE_MARKS = {"code": "`", "lineThrough": "~~", "italic": "*", "bold": "**"}

# Некоторые языки Buildin приятнее подсвечиваются в привычных Markdown-просмотрщиках.
_LANG_ALIASES = {
    "shell": "bash",
    "bash": "bash",
    "javascript": "javascript",
    "typescript": "typescript",
    "plain text": "text",
    "plaintext": "text",
    "c++": "cpp",
    "c#": "csharp",
    "html": "html",
    "css": "css",
    "json": "json",
    "yaml": "yaml",
    "markdown": "markdown",
    "python": "python",
    "powershell": "powershell",
    "sql": "sql",
    "go": "go",
    "rust": "rust",
    "java": "java",
    "xml": "xml",
    "dockerfile": "dockerfile",
    "mermaid": "mermaid",
    "latex": "latex",
    "php": "php",
    "ruby": "ruby",
    "swift": "swift",
    "kotlin": "kotlin",
    "c": "c",
    "csharp": "csharp",
}


def compatible_text(value: Any) -> str:
    """Поведение buildin-экспортера для старых/нестроковых rich-text значений."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple, bool, int, float)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def plain_text(segments: Any) -> str:
    if not isinstance(segments, list):
        return ""
    chunks: list[str] = []
    for segment in segments:
        if isinstance(segment, str):
            chunks.append(segment)
            continue
        if not isinstance(segment, dict):
            continue
        chunks.append(compatible_text(segment.get("text")) or compatible_text(segment.get("url")))
    return "".join(chunks)


def escape_text(value: str) -> str:
    value = value.replace("\\", "\\\\")
    value = re.sub(r"([`*_\[\]<>~])", r"\\\1", value)
    value = re.sub(r"(^|\n)(#{1,6}|-|\+)(?=\s|$)", r"\1\\\2", value)
    value = re.sub(r"(^|\n)(\d{1,9})([.)])(?=\s)", r"\1\2\\\3", value)
    return value


def escape_label(value: str) -> str:
    value = (value or "").replace("\r", " ").replace("\n", " ")
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def escape_table_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>").replace("\r", "<br>")


def _clean_link(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    # Встречается склейка «URL + подпись» после копирования из интерфейса.
    if any(ch.isspace() for ch in text):
        text = text.split()[0]
    return text


def _format_destination(dest: str) -> str:
    dest = (dest or "").replace("\n", "").replace("\r", "")
    if any(ch.isspace() or ch in "<>()" for ch in dest):
        return "<" + dest.replace("<", "%3C").replace(">", "%3E") + ">"
    return dest


def format_md_link(label: str, dest: str) -> str:
    return f"[{label}]({_format_destination(dest)})"


def indent_lines(text: str, prefix: str) -> str:
    if not prefix:
        return text
    return "\n".join((prefix + line) if line.strip() else line for line in text.split("\n"))


def blockquote(text: str) -> str:
    lines = text.split("\n")
    return "\n".join(("> " + line) if line.strip() else ">" for line in lines)


def _style_flags(enhancer: Any) -> dict[str, bool]:
    if not isinstance(enhancer, dict):
        return {key: False for key in _STYLE_ORDER}
    return {
        "code": bool(enhancer.get("code")),
        "lineThrough": bool(enhancer.get("lineThrough") or enhancer.get("strikethrough")),
        "italic": bool(enhancer.get("italic")),
        "bold": bool(enhancer.get("bold")),
    }


def normalize_language(language: Any) -> str:
    if not isinstance(language, str):
        return ""
    token = language.strip()
    if not token:
        return ""
    alias = _LANG_ALIASES.get(token.lower())
    if alias:
        return alias
    # В info-string fenced code block допустимы только «словные» символы.
    return re.sub(r"[^A-Za-z0-9_+#.\-]", "-", token).strip("-.")


class MarkdownRenderer:
    """Рендерер одной страницы документа Buildin в Markdown."""

    def __init__(
        self,
        blocks: Mapping[str, dict],
        *,
        page_id: str,
        page_path: str,
        pages: Mapping[str, Mapping[str, Any]],
        assets: Mapping[str, Mapping[str, Any]],
        url_builder: BuildinUrl,
    ) -> None:
        self.blocks = blocks
        self.page_id = page_id
        self.page_path = page_path
        self.page_dir = posixpath.dirname(page_path)
        self.pages = pages
        self.assets = assets
        self.url_builder = url_builder
        self._visited: set[str] = set()

    # --------------------------------------------------------------- public
    def render_body(self) -> str:
        root = self.blocks.get(self.page_id)
        if not isinstance(root, dict):
            return ""
        root_type = root.get("type", DOC_PAGE)
        if root_type in COLLECTION_TYPES:
            self._visited.add(self.page_id)
            collection = self._render_collection(root)
            if collection is not None:
                return collection
        return self._render_sequence(root.get("subNodes") or [])

    # -------------------------------------------------------------- blocks
    def _render_sequence(self, ids: Iterable[str]) -> str:
        parts: list[str] = []
        ordinal: Optional[int] = None
        for block_id in ids or []:
            if not isinstance(block_id, str):
                continue
            block = self.blocks.get(block_id)
            if not isinstance(block, dict):
                continue
            if block.get("status") not in (None, 1):
                continue
            if block_id in self._visited:
                continue

            # Помечаем ДО рендера: это защищает от циклов в subNodes.
            self._visited.add(block_id)
            if block.get("type") == ORDER_LIST:
                if ordinal is None:
                    fmt = (block.get("data") or {}).get("format") or {}
                    start = fmt.get("listStartIndex") if isinstance(fmt, dict) else None
                    ordinal = start if isinstance(start, int) and start > 0 else 1
                rendered = self._render_block(block, ordinal)
                if rendered:
                    parts.append(rendered)
                ordinal += 1
            else:
                ordinal = None
                rendered = self._render_block(block)
                if rendered:
                    parts.append(rendered)
        return "\n\n".join(part.strip("\n") for part in parts if part and part.strip()).strip()

    def _render_children(self, block: dict) -> str:
        return self._render_sequence(block.get("subNodes") or [])

    def _append_children(self, text: str, block: dict, *, consumed: bool = False) -> str:
        if consumed:
            return text
        children = self._render_children(block)
        if children:
            if text:
                return text + "\n\n" + children
            return children
        return text

    def _render_block(self, block: dict, ordinal: Optional[int] = None) -> str:
        btype = block.get("type", TEXTAREA)
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        inline = self.render_inline(data.get("segments") or [])

        if btype == DOC_PAGE:
            return self._page_link(block.get("uuid") or "", inline or block.get("title") or "Страница")

        if btype == TEXTAREA:
            return self._append_children(inline, block)

        if btype in (HEADER, TOGGLE_HEADER):
            try:
                level = int(data.get("level") or 1)
            except (TypeError, ValueError):
                level = 1
            level = min(max(level, 1), 6)
            heading = ("#" * level) + (" " + inline if inline else "")
            return self._append_children(heading, block)

        if btype == LIST:
            return self._render_list_item(block, "- ", inline)

        if btype == ORDER_LIST:
            num = ordinal if ordinal is not None else 1
            return self._render_list_item(block, f"{num}. ", inline)

        if btype == TODO:
            marker = "- [x] " if data.get("checked") else "- [ ] "
            return self._render_list_item(block, marker, inline)

        if btype == FOLD_LIST:
            # В Buildin это сворачиваемый список. Для переносимого Markdown
            # раскрываем его в обычный вложенный список — содержимое не теряется.
            return self._render_list_item(block, "- ", inline)

        if btype == QUOTE:
            own = inline
            children = self._render_children(block)
            body = own + ("\n\n" + children if children else "")
            return blockquote(body) if body.strip() else ""

        if btype == MARK:
            icon = data.get("icon")
            emoji = icon.get("value") if isinstance(icon, dict) and icon.get("type") == "emoji" else "💡"
            icon_text = emoji if isinstance(emoji, str) and emoji else "💡"
            own = (icon_text + " " + inline).strip() if inline else icon_text
            children = self._render_children(block)
            body = own + ("\n\n" + children if children else "")
            return blockquote(body) if body.strip() else ""

        if btype == CODE:
            code = plain_text(data.get("segments") or [])
            fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
            language = normalize_language(fmt.get("language"))
            fenced = self._code_block(code, language)
            return self._append_children(fenced, block)

        if btype == EQUATION:
            expr = plain_text(data.get("segments") or []) or compatible_text(data.get("expression"))
            if not expr:
                return ""
            fenced = "$$\n" + expr + "\n$$" if "\n" in expr else "$$" + expr + "$$"
            return self._append_children(fenced, block)

        if btype == DIVIDER:
            return "---"

        if btype == IMAGE:
            return self._render_media(block, display="image", alt_fallback=self._file_name(block))

        if btype == FILE:
            display = data.get("display") or "file"
            if display == "folder":
                return self._page_link(block.get("uuid") or "", self._file_name(block))
            if display == "image":
                return self._render_media(block, display="image", alt_fallback=self._file_name(block))
            return self._append_children(self._render_media(block, display="file", alt_fallback=self._file_name(block)), block)

        if btype == EXTERNAL_FILE:
            display = "image" if data.get("display") == "image" else "file"
            return self._append_children(self._render_media(block, display=display, alt_fallback=self._file_name(block)), block)

        if btype == BOOKMARK:
            url = _clean_link(data.get("link"))
            label = self._link_info_text(data.get("linkInfo"))
            if not label:
                label = inline or plain_text(data.get("caption") or [])
            if not label:
                label = _safe_host(url) or url
            return self._safe_link(label, url)

        if btype == EMBED:
            url = _clean_link(data.get("link"))
            label = inline or plain_text(data.get("caption") or []) or _safe_host(url) or url
            return self._safe_link(label, url)

        if btype in (REFERENCE, LINK_PAGE, REFERENCE_COLLECTION, REFERENCE_COLLECTION_PAGE, SYNC_REFERENCE):
            target = self._reference_target(block)
            label = inline or self._reference_title(target, block)
            if target and UUID_RE.fullmatch(target):
                return self._page_link(target, label)
            return self._safe_link(label or "Ссылка", _clean_link(data.get("link")))

        if btype == TABLE:
            return self._render_table(block)

        if btype == TABLE_ROW:
            return ""

        if btype in COLLECTION_TYPES:
            collection = self._render_collection(block)
            if collection is not None:
                return collection
            # Если это не таблица с распознанной схемой — ведём себя как со ссылкой.
            if btype in PAGE_LIKE_TYPES:
                return self._page_link(block.get("uuid") or "", inline or block.get("title") or "Страница")
            return self._append_children(inline, block)

        if btype in (COLLECTION_VIEW_PAGE,):
            return self._page_link(block.get("uuid") or "", inline or block.get("title") or "Страница")

        if btype in (SUMMARY_PAGE, PDF_PAGE, MIND_MAPPING_PAGE, WIKI, WHITEBOARD_PAGE):
            return self._page_link(block.get("uuid") or "", inline or block.get("title") or "Страница")

        if btype == FOLDER:
            return self._page_link(block.get("uuid") or "", inline or block.get("title") or "Папка")

        if btype in TRANSPARENT_TYPES:
            return self._render_children(block)

        if btype == MIND_MAPPING:
            own = inline or block.get("title") or ""
            return self._append_children(own, block)

        if btype == WHITEBOARD:
            own = inline or block.get("title") or "[Whiteboard]"
            return self._append_children(own, block)

        if btype == CHART or btype == CHART_PAGE:
            own = inline or plain_text(data.get("caption") or []) or _clean_link(data.get("link")) or block.get("title") or ""
            return self._append_children(own, block)

        if btype == AD:
            return ""

        if btype == PDF_ANNOTATION:
            own = inline or block.get("title") or ""
            return self._append_children(own, block)

        if btype == LINK_PAGE:
            return self._page_link(block.get("uuid") or "", inline or block.get("title") or "Страница")

        # Неизвестный тип: не теряем ни текст, ни вложенные блоки.
        own = inline or plain_text(data.get("caption") or []) or _clean_link(data.get("link")) or ""
        return self._append_children(own, block)

    # --------------------------------------------------------------- inline
    def render_inline(self, segments: Iterable[Any]) -> str:
        """Rich-text сегменты → Markdown с эмфазами и ссылками.

        Маркеры ** / * / ~~ / ` расставляются на «прогонах» стиля так же, как
        во встроенном экспорте Buildin: пробелы остаются снаружи маркеров.
        """
        segs = list(segments or [])
        tokens: list[dict[str, Any]] = []
        previous_flags = _style_flags({})
        sentinel = {"type": SEG_TEXT, "text": "", "enhancer": {}}

        for seg in [*segs, sentinel]:
            if isinstance(seg, str):
                seg = {"type": SEG_TEXT, "text": seg, "enhancer": {}}
            if not isinstance(seg, dict):
                seg = {"type": SEG_TEXT, "text": compatible_text(seg), "enhancer": {}}
            flags = _style_flags(seg.get("enhancer"))
            token: dict[str, Any] = {
                "head": [],
                "tail": [],
                "open": set(),
                "text": self._segment_text(seg),
            }
            for name in _STYLE_ORDER:
                if not previous_flags.get(name) and flags.get(name):
                    token["open"].add(name)
                if previous_flags.get(name) and not flags.get(name):
                    for earlier in reversed(tokens):
                        if name in earlier["open"]:
                            earlier["open"].remove(name)
                            earlier["head"].insert(0, _STYLE_MARKS[name])
                            token["tail"].append(_STYLE_MARKS[name])
                            break
            tokens.append(token)
            previous_flags = flags

        result = ""
        for token in tokens:
            match = re.search(r"(\s*)$", result)
            if match:
                result = result[: match.start()] + "".join(token["tail"]) + match.group(1)
            text = token["text"]
            lead = re.match(r"(\s*)", text)
            leading = lead.group(1) if lead else ""
            rest = text[len(leading):]
            result += leading + "".join(token["head"]) + rest
        return result

    def _segment_text(self, segment: dict) -> str:
        seg_type = segment.get("type", SEG_TEXT)
        text = compatible_text(segment.get("text"))
        enhancer = segment.get("enhancer") if isinstance(segment.get("enhancer"), dict) else {}

        if seg_type == SEG_DATE:
            return "@" + compatible_text(segment.get("startDate"))
        if seg_type == SEG_DATETIME:
            start = compatible_text(segment.get("startDate"))
            tim = compatible_text(segment.get("startTime"))
            return "@" + start + ((" " + tim) if tim else "")
        if seg_type == SEG_EQUATION:
            return "$" + text + "$"
        if seg_type == SEG_URL:
            url = _clean_link(compatible_text(segment.get("url")))
            label = text or url
            return self._safe_link(label, url, from_segment=True)
        if seg_type in (SEG_PAGE_URL, SEG_MENTION_BLOCK):
            target = segment.get("uuid")
            if isinstance(target, str) and target:
                label = text or (self.pages.get(target, {}) or {}).get("title") or ""
                if not label and seg_type == SEG_MENTION_BLOCK:
                    label = "Упомянутый блок"
                return self._page_link(target, label)
            return escape_label(text) if text else ""
        if seg_type == SEG_USER:
            return "@" + (text or "пользователь")
        if text == "":
            text = compatible_text(segment.get("url"))
        # Стиль code (`enhancer.code`) добавляется общим алгоритмом прогонов:
        # здесь важно не экранировать содержимое inline-кода и не оборачивать его
        # повторно — иначе получались бы двойные обратные кавычки.
        if enhancer.get("code"):
            return text
        return escape_text(text)

    @staticmethod
    def _inline_code(text: str) -> str:
        longest = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
        fence = "`" * (longest + 1)
        if text.startswith("`") or text.endswith("`") or (text.startswith(" ") and text.endswith(" ")):
            return fence + " " + text + " " + fence
        return fence + text + fence

    # ---------------------------------------------------------------- links
    def _relative_target(self, target_path: str) -> str:
        return posixpath.relpath(target_path, self.page_dir or ".")

    def _local_page_target(self, uuid: str) -> Optional[str]:
        page = self.pages.get(uuid)
        if page and page.get("path"):
            return self._relative_target(str(page["path"]))
        return None

    def _page_link(self, uuid: str, label: str = "") -> str:
        if not isinstance(uuid, str) or not uuid:
            return escape_label(label or "")
        page = self.pages.get(uuid) or {}
        display = label or page.get("title") or "Страница Buildin"
        local = self._local_page_target(uuid)
        if local:
            return format_md_link(escape_label(display), local)
        try:
            dest = self.url_builder.for_page(uuid)
        except Exception:
            dest = f"https://buildin.ai/share/{uuid}"
        return format_md_link(escape_label(display), dest)

    def _safe_link(self, label: str, url: Any, *, from_segment: bool = False) -> str:
        raw = _clean_link(url)
        clean_label = label.strip() if isinstance(label, str) and label.strip() else raw
        if not raw:
            return escape_label(clean_label)
        if not is_safe_link(raw):
            return escape_label(clean_label)
        target_page = page_id_from_link(raw)
        if target_page:
            local = self._local_page_target(target_page)
            if local:
                return format_md_link(escape_label(clean_label), local)
        escaped_label = escape_label(clean_label) if from_segment or " " in clean_label or any(ch in clean_label for ch in "[]") else escape_text(clean_label)
        return format_md_link(escaped_label, raw)

    # --------------------------------------------------------------- assets
    def _asset_target(self, block: dict) -> tuple[Optional[str], Optional[str]]:
        """Вернуть (локальный путь от текущего .md, запасной URL)."""
        asset = self.assets.get(block.get("uuid") or "") or {}
        if asset.get("archive_path") and asset.get("status") == "downloaded":
            return self._relative_target(str(asset["archive_path"])), asset.get("url")
        return None, asset.get("url") or block.get("data", {}).get("link") or None

    def _render_media(self, block: dict, *, display: str, alt_fallback: str) -> str:
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        caption_segments = data.get("caption") or []
        caption = plain_text(caption_segments) if isinstance(caption_segments, list) else ""
        alt = caption or alt_fallback or self._file_name(block) or "файл"
        local, fallback = self._asset_target(block)
        if not local and data.get("link"):
            fallback = fallback or data.get("link")
        target = local or fallback
        if not target:
            return f"*[Файл недоступен: {escape_label(alt)}]*"
        target_str = str(target)
        if display == "image":
            return "![" + escape_label(alt) + "](" + _format_destination(target_str) + ")"
        label = caption or alt or "файл"
        size = data.get("size")
        if isinstance(size, (int, float)) and size > 0 and not local:
            label += " (" + human_size(size) + ")"
        return format_md_link(escape_label(label), target_str)

    def _file_name(self, block: dict) -> str:
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        return (
            plain_text(data.get("segments") or [])
            or block.get("title")
            or plain_text(data.get("caption") or [])
            or _last_path_component(str(data.get("ossName") or ""))
            or "файл"
        )

    # -------------------------------------------------------------- tables
    def _render_table(self, block: dict) -> str:
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
        rows = [self.blocks.get(row_id) for row_id in (block.get("subNodes") or [])]
        rows = [row for row in rows if isinstance(row, dict) and row.get("type") == TABLE_ROW]

        # Вариант внутренних таблиц Buildin: строки с collectionProperties.
        column_order = fmt.get("tableBlockColumnOrder")
        table: list[list[str]] = []
        if isinstance(column_order, list) and column_order:
            for row in rows:
                self._visited.add(row.get("uuid") or "")
                props = (row.get("data") or {}).get("collectionProperties") or {}
                cells = [self._md_cell(props.get(col) or []) for col in column_order]
                table.append(cells)
        else:
            # Универсальный вариант (например, импортированные таблицы):
            # data.cells = [[RichText[], ...], ...].
            raw_cells = data.get("cells")
            if isinstance(raw_cells, list):
                for row_cells in raw_cells:
                    if isinstance(row_cells, list):
                        table.append([
                            self._md_cell(cell if isinstance(cell, list) else [{"type": 0, "text": compatible_text(cell)}])
                            for cell in row_cells
                        ])
            elif rows:
                # Запасной путь — берём union ключей collectionProperties.
                for row in rows:
                    props = (row.get("data") or {}).get("collectionProperties") or {}
                    table.append([self._md_cell(segs) for segs in props.values()])

        if not table:
            return block.get("title") or ""

        width = max(len(row) for row in table)
        table = [row + [""] * (width - len(row)) for row in table]
        header = table[0]
        separator = ["---"] * width
        lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(separator) + " |"]
        for row in table[1:]:
            lines.append("| " + " | ".join(row) + " |")
        # Содержимое, вложенное в строки таблицы, тоже не должно пропадать.
        extras: list[str] = []
        for row in rows:
            if row.get("subNodes") and row.get("uuid") not in self._visited:
                self._visited.add(row.get("uuid") or "")
                child_md = self._render_children(row)
                if child_md:
                    extras.append(child_md)
        result = "\n".join(lines)
        if extras:
            result += "\n\n" + "\n\n".join(extras)
        return result

    def _md_cell(self, segments: Any) -> str:
        return escape_table_cell(self.render_inline(segments or []).strip())

    # ----------------------------------------------------------- collections
    def _render_collection(self, block: dict) -> Optional[str]:
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        schema = data.get("schema")
        if not isinstance(schema, dict) or not schema:
            return None
        rows = [self.blocks.get(row_id) for row_id in (block.get("subNodes") or [])]
        rows = [row for row in rows if isinstance(row, dict) and row.get("type") == DOC_PAGE]
        if not rows and not schema:
            return None

        other_keys = [key for key in schema.keys() if key != "title"]
        page_props = data.get("collectionPageProperties")
        preferred: list[str] = []
        if isinstance(page_props, list):
            for item in page_props:
                if isinstance(item, dict):
                    prop = item.get("property")
                    if isinstance(prop, str) and prop != "title" and prop in schema and prop not in preferred:
                        preferred.append(prop)
        other_keys = preferred + [key for key in other_keys if key not in preferred]
        keys = ["title"] + other_keys
        title_info = schema.get("title")
        title_header = "Название"
        if isinstance(title_info, dict) and title_info.get("name"):
            title_header = str(title_info.get("name"))
        headers = [title_header]
        for key in other_keys:
            info = schema.get(key)
            headers.append(str(info.get("name") or key) if isinstance(info, dict) else str(key))

        table_lines = [
            "| " + " | ".join(escape_table_cell(escape_text(h)) for h in headers) + " |",
            "| " + " | ".join("---" for _ in headers) + " |",
        ]
        for row in rows:
            row_data = row.get("data") if isinstance(row.get("data"), dict) else {}
            title = self._collection_title(row)
            cells = [escape_table_cell(title)]
            props = row_data.get("collectionProperties") or {}
            for key in other_keys:
                prop_type = (schema.get(key) or {}).get("type") if isinstance(schema.get(key), dict) else ""
                cells.append(escape_table_cell(self._collection_cell(props.get(key) or [], prop_type)))
            table_lines.append("| " + " | ".join(cells) + " |")

        own_title = self.render_inline(data.get("segments") or []) or escape_text(block.get("title") or "")
        heading = ("#### " + own_title) if own_title else ""
        if not rows:
            empty = "*В представлении нет записей.*"
            return (heading + "\n\n" + empty).strip()

        table_md = "\n".join(table_lines)
        if not heading:
            return table_md

        # Содержимое строк-страниц выводим отдельными секциями: таблица содержит
        # только свойства, а вложенные блоки записи иначе потерялись бы.
        details: list[str] = []
        for row in rows:
            child_ids = row.get("subNodes") or []
            if not child_ids:
                continue
            row_uuid = row.get("uuid") or ""
            if row_uuid:
                self._visited.add(row_uuid)
            child_md = self._render_children(row)
            if child_md:
                row_title = self.render_inline((row.get("data") or {}).get("segments") or []) or escape_text(row.get("title") or "Запись")
                details.append("### " + row_title + "\n\n" + child_md)

        result = heading + "\n\n" + table_md
        if details:
            result += "\n\n" + "\n\n".join(details)
        return result

    @staticmethod
    def _collection_title(row: dict) -> str:
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        title = plain_text(data.get("segments") or []) or row.get("title") or ""
        return title or "Без названия"

    @staticmethod
    def _collection_cell(segments: list, prop_type: str = "") -> str:
        if prop_type == "checkbox":
            raw = plain_text(segments).strip().lower()
            return "✓" if raw in {"true", "1", "yes", "да"} else "—"
        chunks: list[str] = []
        for segment in segments or []:
            if not isinstance(segment, dict):
                chunks.append(compatible_text(segment))
                continue
            seg_type = segment.get("type", SEG_TEXT)
            text = compatible_text(segment.get("text"))
            if seg_type == SEG_DATE:
                date = compatible_text(segment.get("startDate"))
                tim = compatible_text(segment.get("startTime"))
                chunks.append(date + ((" " + tim) if tim and tim != "00:00" else ""))
            elif seg_type == SEG_DATETIME:
                date = compatible_text(segment.get("startDate"))
                tim = compatible_text(segment.get("startTime"))
                chunks.append(date + ((" " + tim) if tim else ""))
            elif seg_type == SEG_USER:
                chunks.append("@" + text)
            elif seg_type == SEG_EQUATION:
                chunks.append("$" + text + "$")
            else:
                chunks.append(text or compatible_text(segment.get("url")))
        return "".join(chunks).strip()

    # -------------------------------------------------------------- helpers
    def _render_list_item(self, block: dict, marker: str, inline: str) -> str:
        text = inline or ""
        text_lines = text.split("\n") if text else [""]
        first = marker + text_lines[0]
        if len(text_lines) > 1:
            first += "\n" + "\n".join(indent_lines(line, " " * len(marker)) for line in text_lines[1:])
        children = self._render_children(block)
        if children:
            child_indent = " " * max(len(marker), 2)
            first += "\n\n" + indent_lines(children, child_indent)
        return first

    def _reference_target(self, block: dict) -> str:
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        ref = data.get("ref")
        if isinstance(ref, dict) and isinstance(ref.get("uuid"), str) and ref["uuid"]:
            return ref["uuid"]
        for key in ("pageId", "linkPageId"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value
        return block.get("uuid") or ""

    def _reference_title(self, target: str, block: dict) -> str:
        target_block = self.blocks.get(target)
        if isinstance(target_block, dict):
            data = target_block.get("data") if isinstance(target_block.get("data"), dict) else {}
            title = plain_text(data.get("segments") or []) or target_block.get("title")
            if title:
                return title
        page = self.pages.get(target)
        if page and page.get("title"):
            return str(page["title"])
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        return plain_text(data.get("caption") or []) or block.get("title") or "Страница Buildin"

    @staticmethod
    def _link_info_text(value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return plain_text(value)
        if isinstance(value, dict):
            for key in ("title", "name", "text", "caption"):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    return candidate
            return ""
        return ""

    @staticmethod
    def _code_block(code: str, language: str) -> str:
        content = code.rstrip("\n")
        longest = max((len(m.group(0)) for m in re.finditer(r"`+", content)), default=0)
        fence = "`" * max(3, longest + 1)
        return fence + language + "\n" + content + "\n" + fence


def human_size(size: int | float) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return ""
    if value < 1024:
        return f"{int(value)} Б"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} КБ".replace(".", ",")
    return f"{value / (1024 * 1024):.1f} МБ".replace(".", ",")


def _safe_host(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _last_path_component(path: str) -> str:
    path = (path or "").split("?")[0].split("#")[0]
    if not path:
        return ""
    tail = path.rstrip("/").split("/")[-1]
    try:
        return unquote(tail)
    except Exception:
        return tail
