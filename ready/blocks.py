"""Read the YAML of a workflow file, each part with the line it is on.

The standard library reads none, and a line is what an operator is told to change.
It is as much of YAML as workflow files use: a text it cannot read is a
`ValueError`, never a guess. A scalar stays the text it is, `on` and `true` too.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import NoReturn

_QUOTED = r""""(?:[^"\\]|\\.)*"|'(?:[^']|'')*'"""
_KEY = re.compile(
    rf"({_QUOTED}|(?!\?\s)[^\s\"'\[\]{{}}#&*!|>%@`,](?:(?!\s#)[^\n])*?)\s*:(?=\s|$)"
)
_STRING = re.compile(_QUOTED, re.DOTALL)
_BLOCK = re.compile(r"[|>][-+0-9]*\s*(?:\s#.*)?$")
_MARK = re.compile(r"(?:&(?P<anchor>[^\s,\[\]{}]+)|!\S*)(?:\s+|$)")
_ITEM = re.compile(r"-(?:\s|$)")
_COMMENT = re.compile(r"(?:^|\s)#.*")
_START = re.compile(r"(?:[^\S\n]*(?:#[^\n]*)?\n)*---[^\S\n]*(?=#|\n|$)")
# What opens no text that has no quotes, or ends one that a key would have to.
_NO_PLAIN = re.compile(r"[?-](?:\s|$)|[\]},%@`]|.*:(?:\s|$)")
_BLANK = re.compile(r"(?:\s+|(?:^|(?<=\s))#[^\n]*)*")
# A text of a flow, which no quote opens: up to what ends it there.
_PLAIN = re.compile(
    r"(?![?-]\s|[&*!|>%@`])(?:[^\s,\[\]{}:#]|:(?![\s,\[\]{}]|$)|(?<!\s)#|[^\S\n]+(?![\s#]))+"
)
_ESCAPED = re.compile(
    r"\\(x[\da-fA-F]{2}|u[\da-fA-F]{4}|U00(?:0[\da-fA-F]|10)[\da-fA-F]{4}|.)", re.DOTALL
)
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\n": ""}


@dataclass(frozen=True)
class Node:
    """A part of the file: a text, a list, a map, or None for nothing."""

    line: int
    value: "str | list[Node] | dict[str, Node] | None" = None

    @property
    def text(self) -> str:
        """The text it is, empty where it is none."""
        return self.value if isinstance(self.value, str) else ""

    @property
    def items(self) -> "list[Node]":
        """The parts of a list, none where it is none."""
        return self.value if isinstance(self.value, list) else []

    @property
    def fields(self) -> "dict[str, Node]":
        """The parts of a map by their keys, none where it is none."""
        return self.value if isinstance(self.value, dict) else {}

    def get(self, key: str) -> "Node":
        """Return the part under *key*, nothing where there is none."""
        return self.fields.get(key, Node(0))


def read(text: str) -> Node:
    """Read *text*, the whole of a file of one document."""
    text = text.removeprefix("\ufeff")
    # The mark a document may start with, taken out without moving a line.
    if start := _START.match(text):
        text = "\n" * start[0].count("\n") + text[start.end() :]
    reader = _Reader(text.splitlines())
    found = reader.block(0)
    if reader.peek() is not None:
        reader.refuse()
    return found


def _no_yaml(line: int) -> ValueError:
    return ValueError(f"line {line} is no YAML that is read here")


def _unquoted(text: str) -> str:
    if text.startswith("'"):
        return text[1:-1].replace("''", "'")
    return _ESCAPED.sub(
        lambda escaped: (
            chr(int(escaped[1][1:], 16))
            if len(escaped[1]) > 1
            else _ESCAPES.get(escaped[1], escaped[1])
        ),
        text[1:-1],
    )


@dataclass
class _Reader:
    """The lines of a file, and the next one to read."""

    lines: list[str]
    at: int = 0
    anchors: dict[str, Node] = field(default_factory=dict[str, Node])

    def refuse(self, line: int | None = None) -> NoReturn:
        raise _no_yaml(line or self.at + 1)

    def peek(self) -> tuple[int, str] | None:
        """Return the next line that says something, and how far in it starts."""
        while self.at < len(self.lines):
            line = self.lines[self.at]
            said = line.strip()
            if said and not said.startswith("#"):
                if line.lstrip(" ").startswith("\t"):
                    self.refuse()
                return len(line) - len(line.lstrip(" ")), said
            self.at += 1
        return None

    def block(self, least: int) -> Node:
        """Read what starts on the next line, nothing unless it is *least* far in."""
        found = self.peek()
        if found is None or found[0] < least:
            return Node(self.at)
        indent, said = found
        line = self.at + 1
        if _ITEM.match(said):
            return Node(line, list(self._items(indent)))
        if _KEY.match(said):
            return Node(line, dict(self._entries(indent)))
        self.at += 1
        return self._value(said, indent - 1, line)

    def _items(self, indent: int) -> Iterator[Node]:
        """Read the list whose dashes are *indent* far in."""
        while (found := self.peek()) and found[0] == indent and _ITEM.match(found[1]):
            line = self.at + 1
            # What follows the dash stands where it would on a line of its own.
            rest = " " + self.lines[self.at][indent + 1 :]
            said = rest.strip()
            nests = _ITEM.match(said) or _KEY.match(said)
            if not nests or _MARK.match(said):
                self.at += 1
                yield self._value(said, indent, line)
            else:
                self.lines[self.at] = " " * indent + rest
                yield self.block(indent + 1)

    def _entries(self, indent: int) -> Iterator[tuple[str, Node]]:
        """Read the map whose keys are *indent* far in."""
        while (found := self.peek()) and found[0] == indent:
            key = _KEY.match(found[1])
            if key is None:
                self.refuse()
            line = self.at + 1
            self.at += 1
            name = _unquoted(key[1]) if key[1][0] in "\"'" else key[1]
            rest = found[1][key.end() :].strip()
            yield name, self._value(rest, indent, line, in_map=True)

    def _value(
        self, said: str, indent: int, line: int, *, in_map: bool = False
    ) -> Node:
        """Read *said*, the rest of the line before this one, and what goes on it.

        That is each line further in than *indent*. *in_map*, a list may be as far
        in as its key.
        """
        anchor = None
        while mark := _MARK.match(said):
            anchor = mark["anchor"] or anchor
            said = said[mark.end() :]
        said = "" if said.startswith("#") else said
        if not said:
            found = self.peek()
            level = in_map and found is not None and _ITEM.match(found[1])
            nested = self.block(indent if level else indent + 1)
            node = Node(line, nested.value)
        elif said.startswith("*"):
            alias = _COMMENT.sub("", said)[1:].strip()
            if alias not in self.anchors:
                self.refuse(line)
            node = Node(line, self.anchors[alias].value)
        elif _BLOCK.match(said):
            node = Node(line, self._raw(indent, folded=said[0] == ">"))
        elif said[0] in "[{\"'":
            node = self._flow(said, line)
        else:
            node = Node(line, self._plain(said, indent, line))
        if anchor:
            self.anchors[anchor] = node
        return node

    def _raw(self, indent: int, *, folded: bool) -> str:
        """Read the lines of a `|` or a `>`, all further in than *indent*."""
        taken: list[str] = []
        while self.at < len(self.lines):
            line = self.lines[self.at]
            if line.strip() and len(line) - len(line.lstrip(" ")) <= indent:
                break
            taken.append(line.strip())
            self.at += 1
        return (" " if folded else "\n").join(taken).strip()

    def _plain(self, said: str, indent: int, line: int) -> str:
        """Read a text without quotes from *line* on, which may go on over lines."""
        taken = [_COMMENT.sub("", said).strip()]
        if _NO_PLAIN.match(taken[0]):
            self.refuse(line)
        while (found := self.peek()) and found[0] > indent:
            taken.append(_COMMENT.sub("", found[1]).strip())
            if _KEY.match(found[1]) or taken[-1].endswith(":"):
                self.refuse()
            self.at += 1
        return " ".join(taken)

    def _flow(self, said: str, line: int) -> Node:
        """Read a quoted text, a `[…]` or a `{…}`, which may go on over lines."""
        flow = _Flow("\n".join([said, *self.lines[self.at :]]), line)
        node = flow.part()
        self.at = flow.line - 1
        # Nothing but a comment may follow it on its last line.
        rest = flow.text[flow.at :].partition("\n")[0]
        if _COMMENT.sub("", rest).strip():
            self.refuse()
        self.at += 1
        return node


@dataclass
class _Flow:
    """A text that opens on a flow, and how far it is read."""

    text: str
    first: int
    at: int = 0

    @property
    def line(self) -> int:
        """The line of the file it has come to."""
        return self.first + self.text.count("\n", 0, self.at)

    def _next(self) -> str:
        """Pass the blanks, and return the next character."""
        blank = _BLANK.match(self.text, self.at)
        self.at = blank.end() if blank else self.at
        if self.at == len(self.text):
            msg = f"line {self.first} opens what nothing closes"
            raise ValueError(msg)
        return self.text[self.at]

    def part(self) -> Node:
        """Read the next part."""
        opens = self._next()
        line = self.line
        if opens == "[":
            return Node(line, [node for _, node in self._parts("]")])
        if opens == "{":
            return Node(line, {key.text: value for key, value in self._parts("}")})
        found = (_STRING if opens in "\"'" else _PLAIN).match(self.text, self.at)
        if found is None:
            raise _no_yaml(line)
        self.at = found.end()
        text = _unquoted(found[0]) if opens in "\"'" else found[0].strip()
        return Node(line, text)

    def _parts(self, closes: str) -> Iterator[tuple[Node, Node]]:
        """Read up to *closes*, each part beside its value, itself in a list."""
        self.at += 1
        while self._next() != closes:
            part = self.part()
            value = Node(part.line) if closes == "}" else part
            if self._next() == ":":
                self.at += 1
                value = Node(part.line) if self._next() in ",]}" else self.part()
                if closes == "]":
                    value = Node(part.line, {part.text: value})
            yield part, value
            if self._next() == ",":
                self.at += 1
            elif self._next() != closes:
                raise _no_yaml(self.line)
        self.at += 1
