"""Крошечное дерево поверх html.parser: найти элементы по классу и взять их текст."""

from __future__ import annotations

from collections.abc import Iterator
from html.parser import HTMLParser

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
         "wbr"}
MAX_DEPTH = 200  # глубже вложенность не растёт: обход рекурсивный, а HTML чужой
_BLOCK = {"p", "div", "li", "br", "ul", "ol", "h1", "h2", "h3", "h4", "section", "tr"}


class Node:
    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node | str] = []

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def find_all(self, cls: str) -> list[Node]:
        return [n for n in self.walk() if cls in n.classes]

    def first_text(self, cls: str) -> str:
        found = self.find_all(cls)
        return found[0].text() if found else ""

    def text(self) -> str:
        parts: list[str] = []
        self._collect(parts)
        lines = (" ".join(line.split()) for line in "".join(parts).split("\n"))
        return "\n".join(line for line in lines if line)

    def _collect(self, parts: list[str]) -> None:
        if self.tag in ("script", "style"):
            return
        if self.tag in _BLOCK:
            parts.append("\n")
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            else:
                child._collect(parts)
        if self.tag in _BLOCK:
            parts.append("\n")


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list) -> None:
        node = Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in _VOID and len(self.stack) < MAX_DEPTH:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def parse(markup: str) -> Node:
    builder = _Builder()
    builder.feed(markup or "")
    builder.close()
    return builder.root


def to_text(markup: str) -> str:
    """HTML (описание из RSS или API) → обычный текст."""
    return parse(markup).text()
