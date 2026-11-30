"""HTML yanit -> temiz Markdown. Kod bloklari (<pre><code>) dil etiketiyle korunur."""
from __future__ import annotations

import re
from html.parser import HTMLParser

_VOID = {"br", "hr", "img", "input", "meta", "link", "source", "wbr"}
_SKIP = {"script", "style", "button", "svg", "noscript", "mat-icon", "path"}
_BLOCK = {"p", "div", "ul", "ol", "blockquote", "section", "article", "table", "tr",
          "h1", "h2", "h3", "h4", "h5", "h6"}
_LANG_RE = re.compile(r"(?:^|\s)(?:language|lang)-([\w+#.-]+)")
# Ekran okuyucuya ozel gizli etiketler ("Claude said:" vb.) yanit metnine karismamali
_HIDDEN_RE = re.compile(r"(?:^|\s)(?:sr-only|cdk-visually-hidden|screen-reader[\w-]*)(?:\s|$)")
_LABEL_RE =re.compile(r"^[A-Za-z0-9+#._-]{1,20}$")


class _MD(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[tuple[str, str | None]] = []  # (tag, kind)
        self.skip_n = 0
        self.deco_n = 0
        self.deco_buf = ""
        self.pending_lang = ""
        self.in_pre = False
        self.pre_buf = ""
        self.pre_lang = ""
        self.lists: list[list] = []  # [tipi, sayac]
        self.hrefs: list[str] = []

    # --- yardimcilar ---
    def _text(self) -> str:
        return "".join(self.out)

    def _nl(self, n: int = 2) -> None:
        t = self._text()
        if not t:
            return
        have = len(t) - len(t.rstrip("\n"))
        if have < n:
            self.out.append("\n" * (n - have))

    # --- olaylar ---
    def handle_starttag(self, tag: str, attrs) -> None:
        a = {k: (v or "") for k, v in attrs}
        cls = a.get("class", "")
        if tag in _VOID:
            if tag == "br":
                self.out.append("\n" if not self.in_pre else "")
            return
        kind = None
        if tag in _SKIP or _HIDDEN_RE.search(cls):
            kind = "skip"
            self.skip_n += 1
        elif "code-block-decoration" in cls or "code-block-header" in cls:
            kind = "deco"
            self.deco_n += 1
            self.deco_buf = ""
        self.stack.append((tag, kind))
        if self.skip_n or self.deco_n:
            return

        if tag == "pre":
            self._nl(2)
            self.in_pre, self.pre_buf = True, ""
            m = _LANG_RE.search(cls) or _LANG_RE.search(a.get("data-language", "") and "lang-" + a["data-language"])
            self.pre_lang = m.group(1) if m else ""
        elif tag == "code":
            if self.in_pre:
                m = _LANG_RE.search(cls)
                if m:
                    self.pre_lang = m.group(1)
            else:
                self.out.append("`")
        elif self.in_pre:
            return
        elif tag in ("ul", "ol"):
            self._nl(1 if self.lists else 2)
            self.lists.append([tag, 0])
        elif tag == "li":
            self._nl(1)
            depth = max(len(self.lists) - 1, 0)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.out.append("  " * depth + f"{self.lists[-1][1]}. ")
            else:
                self.out.append("  " * depth + "- ")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("*")
        elif tag == "a":
            self.hrefs.append(a.get("href", ""))
            self.out.append("[")
        elif tag[0] == "h" and len(tag) == 2 and tag[1].isdigit():
            self._nl(2)
            self.out.append("#" * int(tag[1]) + " ")
        elif tag == "blockquote":
            self._nl(2)
            self.out.append("> ")
        elif tag in _BLOCK:
            self._nl(2 if tag == "p" else 1)

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        # eslesen aciligi bul (bozuk HTML'e toleransli)
        idx = next((i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i][0] == tag), None)
        if idx is None:
            return
        kinds = self.stack[idx:]
        del self.stack[idx:]
        for _, kind in reversed(kinds):
            if kind == "skip":
                self.skip_n -= 1
            elif kind == "deco":
                self.deco_n -= 1
                label = self.deco_buf.strip().split("\n")[0].strip()
                if _LABEL_RE.match(label):
                    self.pending_lang = label.lower()
                self.deco_buf = ""
        if self.skip_n or self.deco_n:
            return

        if tag == "pre" and self.in_pre:
            code = self.pre_buf.strip("\n")
            lang = self.pre_lang or self.pending_lang
            self.pending_lang = ""
            self._nl(2)
            self.out.append(f"```{lang}\n{code}\n```")
            self._nl(2)
            self.in_pre = False
        elif self.in_pre:
            return
        elif tag == "code":
            self.out.append("`")
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._nl(2 if not self.lists else 1)
        elif tag == "li":
            self._nl(1)
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("*")
        elif tag == "a":
            href = self.hrefs.pop() if self.hrefs else ""
            self.out.append(f"]({href})" if href else "]")
        elif tag[0] == "h" and len(tag) == 2 and tag[1].isdigit():
            self._nl(2)
        elif tag in _BLOCK:
            self._nl(2 if tag in ("p", "blockquote", "table") else 1)

    def handle_data(self, data: str) -> None:
        if self.skip_n:
            return
        if self.deco_n:
            self.deco_buf += data
            return
        if self.in_pre:
            self.pre_buf += data
            return
        text = re.sub(r"\s+", " ", data)
        if not text.strip() and (not self.out or self._text().endswith("\n")):
            return
        if self._text().endswith("\n") or not self.out:
            text = text.lstrip()
        self.out.append(text)


def html_to_markdown(html: str) -> str:
    p = _MD()
    p.feed(html or "")
    p.close()
    md = "".join(p.out)
    # Bosluk temizligi yalnizca kod citlerinin DISINDA yapilir (kod icindeki bos satirlar/girintiler korunur)
    parts = re.split(r"(```.*?```)", md, flags=re.DOTALL)
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", parts[i]))
    return "".join(parts).strip()
