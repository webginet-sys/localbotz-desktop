"""LocalBotz Planner: pages, blocks and databases, offline-first.

Original implementation by the Webginet Team. Data lives in a local
SQLite database under the app data folder; nothing leaves the PC.
Every database row is a page, so rows open in the same block editor.
"""
from __future__ import annotations

import ast
import base64
import csv
import html
import io
import json
import re
import sqlite3
import time
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

BLOCK_TYPES = ("text", "h1", "h2", "h3", "todo", "code", "quote",
               "callout", "toggle", "table", "divider", "image",
               "bullet", "numbered")
PROP_TYPES = ("text", "number", "select", "multi", "status", "date",
              "checkbox", "url", "email", "phone", "person",
              "formula", "relation", "rollup", "button")
VIEW_TYPES = ("table", "board", "list", "gallery", "calendar",
              "timeline", "chart", "form", "feed")
TRASH_DAYS = 30


class PlannerError(Exception):
    pass


def _id() -> str:
    return uuid.uuid4().hex[:16]


def _now() -> float:
    return time.time()


def _block(btype="text", text="", **kw):
    b = {"id": _id(), "type": btype if btype in BLOCK_TYPES else "text",
         "text": str(text or ""), "checked": bool(kw.get("checked")),
         "children": kw.get("children") or [],
         "rows": kw.get("rows") or [], "url": kw.get("url") or "",
         "collapsed": bool(kw.get("collapsed"))}
    return b


def _prop(name, ptype="text", options=None, **kw):
    p = {"id": _id(), "name": name,
         "type": ptype if ptype in PROP_TYPES else "text",
         "options": options or []}
    p.update(kw)
    return p


# -- formula -------------------------------------------------------------

class _Formula:
    """Safe formula evaluator: arithmetic, comparisons, if(), and
    prop("Name") lookups. No attribute access, no imports."""

    def __init__(self, values: dict):
        self.values = values

    def eval(self, expr: str):
        expr = re.sub(r"\bif\s*\(", "if_(", str(expr or "0"))
        tree = ast.parse(expr, mode="eval")
        return self._node(tree.body)

    def _node(self, n):
        if isinstance(n, ast.Constant):
            if isinstance(n.value, (int, float, str, bool)) or n.value is None:
                return n.value
            raise PlannerError("Unsupported value in formula.")
        if isinstance(n, ast.BinOp):
            a, b = self._node(n.left), self._node(n.right)
            ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b,
                   ast.Mult: lambda: a * b,
                   ast.Div: lambda: a / b if b else 0,
                   ast.Mod: lambda: a % b if b else 0,
                   ast.Pow: lambda: a ** b}
            fn = ops.get(type(n.op))
            if not fn:
                raise PlannerError("Unsupported operator in formula.")
            return fn()
        if isinstance(n, ast.UnaryOp):
            v = self._node(n.operand)
            return -v if isinstance(n.op, ast.USub) else (not v)
        if isinstance(n, ast.BoolOp):
            vals = [self._node(v) for v in n.values]
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.Compare):
            left = self._node(n.left)
            for op, comp in zip(n.ops, n.comparators):
                right = self._node(comp)
                ok = {ast.Eq: left == right, ast.NotEq: left != right,
                      ast.Lt: left < right, ast.LtE: left <= right,
                      ast.Gt: left > right, ast.GtE: left >= right}.get(type(op))
                if ok is None:
                    raise PlannerError("Unsupported comparison in formula.")
                if not ok:
                    return False
                left = right
            return True
        if isinstance(n, ast.IfExp):
            return self._node(n.body if self._node(n.test) else n.orelse)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            name = n.func.id
            args = [self._node(a) for a in n.args]
            if name == "prop":
                return self.values.get(str(args[0]), "")
            if name in ("if", "if_"):
                return args[1] if args and args[0] else (args[2] if len(args) > 2 else "")
            fns = {"round": round, "abs": abs, "min": min, "max": max,
                   "len": len, "upper": lambda s: str(s).upper(),
                   "lower": lambda s: str(s).lower(),
                   "concat": lambda *a: "".join(str(x) for x in a)}
            if name in fns:
                return fns[name](*args)
        if isinstance(n, ast.Name):
            return self.values.get(n.id, "")
        raise PlannerError("Unsupported formula.")


def eval_formula(expr, values):
    try:
        return _Formula(values).eval(expr)
    except PlannerError:
        raise
    except Exception as exc:
        raise PlannerError(f"Formula error: {exc}") from exc


# -- markdown ------------------------------------------------------------

def blocks_to_markdown(blocks, depth=0):
    lines = []
    for b in blocks or []:
        t, text = b.get("type"), b.get("text", "")
        pad = "  " * depth
        if t == "h1":
            lines.append(f"# {text}")
        elif t == "h2":
            lines.append(f"## {text}")
        elif t == "h3":
            lines.append(f"### {text}")
        elif t == "todo":
            lines.append(f"{pad}- [{'x' if b.get('checked') else ' '}] {text}")
        elif t == "bullet":
            lines.append(f"{pad}- {text}")
        elif t == "numbered":
            lines.append(f"{pad}1. {text}")
        elif t == "code":
            lines += ["```", text, "```"]
        elif t == "quote":
            lines.append(f"> {text}")
        elif t == "callout":
            lines.append(f"> 💡 {text}")
        elif t == "divider":
            lines.append("---")
        elif t == "image":
            lines.append(f"![{text}]({b.get('url','')})")
        elif t == "table":
            for i, row in enumerate(b.get("rows") or []):
                lines.append("| " + " | ".join(str(c) for c in row) + " |")
                if i == 0:
                    lines.append("|" + "---|" * len(row))
        elif t == "toggle":
            lines.append(f"{pad}- ▸ {text}")
        else:
            lines.append(f"{pad}{text}")
        if b.get("children"):
            lines.append(blocks_to_markdown(b["children"], depth + 1))
    return "\n".join(lines)


def markdown_to_blocks(md: str):
    blocks, lines, i = [], (md or "").splitlines(), 0
    while i < len(lines):
        line = lines[i].rstrip()
        i += 1
        if not line.strip():
            continue
        m = re.match(r"^(#{1,3})\s+(.*)", line)
        if m:
            blocks.append(_block(f"h{len(m.group(1))}", m.group(2)))
            continue
        m = re.match(r"^\s*-\s+\[( |x|X)\]\s+(.*)", line)
        if m:
            blocks.append(_block("todo", m.group(2),
                                 checked=m.group(1).lower() == "x"))
            continue
        if line.strip() == "---":
            blocks.append(_block("divider"))
            continue
        if line.strip().startswith("```"):
            buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i]); i += 1
            i += 1
            blocks.append(_block("code", "\n".join(buf)))
            continue
        if line.lstrip().startswith("> "):
            blocks.append(_block("quote", line.lstrip()[2:]))
            continue
        m = re.match(r"^\s*[-*]\s+(.*)", line)
        if m:
            blocks.append(_block("bullet", m.group(1)))
            continue
        m = re.match(r"^\s*\d+\.\s+(.*)", line)
        if m:
            blocks.append(_block("numbered", m.group(1)))
            continue
        m = re.match(r"^!\[(.*?)\]\((.*?)\)", line.strip())
        if m:
            blocks.append(_block("image", m.group(1), url=m.group(2)))
            continue
        if line.strip().startswith("|") and i < len(lines) \
                and re.match(r"^\|[\s:|-]+\|$", lines[i].strip()):
            rows = [[c.strip() for c in line.strip().strip("|").split("|")]]
            i += 1
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in
                             lines[i].strip().strip("|").split("|")])
                i += 1
            blocks.append(_block("table", rows=rows))
            continue
        blocks.append(_block("text", line.strip()))
    return blocks


def _inline_html(text):
    s = html.escape(str(text or ""))
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"==(.+?)==", r"<mark>\1</mark>", s)
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
               r'<a href="\2">\1</a>', s)
    return s


def blocks_to_html(blocks):
    out = []
    for b in blocks or []:
        t, text = b.get("type"), _inline_html(b.get("text", ""))
        if t in ("h1", "h2", "h3"):
            out.append(f"<{t}>{text}</{t}>")
        elif t == "todo":
            out.append(f'<p><input type="checkbox" disabled'
                       f'{" checked" if b.get("checked") else ""}> {text}</p>')
        elif t in ("bullet", "numbered"):
            out.append(f"<li>{text}</li>")
        elif t == "code":
            out.append(f"<pre><code>{html.escape(b.get('text',''))}</code></pre>")
        elif t == "quote":
            out.append(f"<blockquote>{text}</blockquote>")
        elif t == "callout":
            out.append(f'<div class="callout">💡 {text}</div>')
        elif t == "divider":
            out.append("<hr>")
        elif t == "image":
            out.append(f'<img alt="{html.escape(b.get("text",""))}" '
                       f'src="{html.escape(b.get("url",""))}">')
        elif t == "table":
            rows = "".join("<tr>" + "".join(
                f"<td>{_inline_html(c)}</td>" for c in row) + "</tr>"
                for row in b.get("rows") or [])
            out.append(f"<table>{rows}</table>")
        elif t == "toggle":
            out.append(f"<details><summary>{text}</summary>"
                       f"{blocks_to_html(b.get('children'))}</details>")
        else:
            out.append(f"<p>{text}</p>")
        if b.get("children") and t != "toggle":
            out.append(blocks_to_html(b["children"]))
    return "\n".join(out)


def html_to_blocks(text):
    text = re.sub(r"(?is)<(script|style).*?</\1>", "", text or "")
    blocks = []
    for m in re.finditer(
            r"(?is)<(h1|h2|h3|p|li|blockquote|pre)[^>]*>(.*?)</\1>|<hr\s*/?>",
            text):
        if m.group(0).lower().startswith("<hr"):
            blocks.append(_block("divider"))
            continue
        inner = re.sub(r"(?is)<br\s*/?>", "\n", m.group(2))
        inner = re.sub(r"(?s)<[^>]+>", "", inner)
        inner = html.unescape(inner).strip()
        if not inner:
            continue
        tag = m.group(1).lower()
        kind = {"h1": "h1", "h2": "h2", "h3": "h3", "li": "bullet",
                "blockquote": "quote", "pre": "code"}.get(tag, "text")
        blocks.append(_block(kind, inner))
    if not blocks and text.strip():
        plain = html.unescape(re.sub(r"(?s)<[^>]+>", "\n", text))
        blocks = markdown_to_blocks(plain)
    return blocks


# -- store ---------------------------------------------------------------

class PlannerStore:
    def __init__(self, data_dir, sidecar=None):
        self.sidecar = sidecar
        self.dir = Path(data_dir) / "planner"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "planner.db"
        self.db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS pages(
              id TEXT PRIMARY KEY, parent_id TEXT, title TEXT,
              icon TEXT, kind TEXT, favorite INTEGER, trashed_at REAL,
              created REAL, updated REAL, data TEXT);
            CREATE TABLE IF NOT EXISTS versions(
              id TEXT PRIMARY KEY, page_id TEXT, created REAL, data TEXT);
            CREATE TABLE IF NOT EXISTS comments(
              id TEXT PRIMARY KEY, page_id TEXT, block_id TEXT,
              author TEXT, text TEXT, created REAL, resolved INTEGER);
        """)
        self.db.commit()
        if not self._all(include_trash=True):
            self._seed()

    # -- persistence helpers
    def _save(self, page):
        page["updated"] = _now()
        self.db.execute(
            "INSERT OR REPLACE INTO pages VALUES (?,?,?,?,?,?,?,?,?,?)",
            (page["id"], page.get("parent_id"), page["title"],
             page.get("icon", "📄"), page.get("kind", "page"),
             1 if page.get("favorite") else 0, page.get("trashed_at"),
             page.get("created", _now()), page["updated"],
             json.dumps(page.get("data") or {})))
        self.db.commit()
        return page

    def _row(self, r):
        return {"id": r["id"], "parent_id": r["parent_id"],
                "title": r["title"], "icon": r["icon"], "kind": r["kind"],
                "favorite": bool(r["favorite"]),
                "trashed_at": r["trashed_at"], "created": r["created"],
                "updated": r["updated"],
                "data": json.loads(r["data"] or "{}")}

    def _all(self, include_trash=False):
        rows = self.db.execute("SELECT * FROM pages ORDER BY created").fetchall()
        pages = [self._row(r) for r in rows]
        if not include_trash:
            pages = [p for p in pages if not p["trashed_at"]]
        return pages

    def get(self, page_id, include_trash=True):
        r = self.db.execute("SELECT * FROM pages WHERE id=?",
                            (page_id,)).fetchone()
        if not r:
            raise PlannerError("Page not found.")
        page = self._row(r)
        if page["trashed_at"] and not include_trash:
            raise PlannerError("Page is in trash.")
        return page

    def _snapshot(self, page):
        self.db.execute("INSERT INTO versions VALUES (?,?,?,?)",
                        (_id(), page["id"], _now(),
                         json.dumps({"title": page["title"],
                                     "data": page.get("data") or {}})))
        # keep newest 50 per page
        self.db.execute(
            "DELETE FROM versions WHERE page_id=? AND id NOT IN "
            "(SELECT id FROM versions WHERE page_id=? "
            " ORDER BY created DESC LIMIT 50)", (page["id"], page["id"]))
        self.db.commit()

    # -- seed / templates
    def _seed(self):
        content = self.create_page("Content plan", icon="🗓️", kind="database")
        props = [_prop("Name"), _prop("Status", "status",
                                      ["Idea", "Draft", "Review", "Published"]),
                 _prop("Channel", "select", ["Facebook", "YouTube", "Instagram"]),
                 _prop("Publish date", "date"), _prop("Views", "number")]
        content["data"].update({
            "properties": props,
            "views": [{"id": _id(), "name": "Board", "type": "board",
                       "group_by": props[1]["id"]},
                      {"id": _id(), "name": "Table", "type": "table"}],
            "blocks": [_block("text", "Plan content here. Drag cards "
                              "between status columns on the Board view.")]})
        self._save(content)
        for title, status in (("First video idea", "Idea"),
                              ("Welcome post", "Draft")):
            self.add_row(content["id"], title,
                         {props[1]["id"]: status})
        clients = self.create_page("Clients", icon="🤝", kind="database")
        cprops = [_prop("Name"), _prop("Company"), _prop("Email", "email"),
                  _prop("Phone", "phone"),
                  _prop("Stage", "status", ["Lead", "Quoted", "Won", "Lost"]),
                  _prop("Value", "number")]
        clients["data"].update({
            "properties": cprops,
            "views": [{"id": _id(), "name": "Table", "type": "table"}],
            "blocks": []})
        self._save(clients)
        self.add_row(clients["id"], "Example client",
                     {cprops[4]["id"]: "Lead"})
        week = self.create_page("This week", icon="✅")
        week["data"]["blocks"] = [
            _block("h2", "This week"),
            _block("todo", "Plan 3 posts"),
            _block("todo", "Reply to clients"),
            _block("todo", "Review quotations")]
        self._save(week)

    def templates(self):
        return [
            {"id": "meeting", "name": "Meeting notes", "icon": "📝",
             "blocks": [_block("h2", "Agenda"), _block("bullet", "Topic 1"),
                        _block("h2", "Decisions"), _block("text", ""),
                        _block("h2", "Action items"),
                        _block("todo", "Follow up")]},
            {"id": "project", "name": "Project plan", "icon": "🚀",
             "blocks": [_block("callout", "Goal: "),
                        _block("h2", "Milestones"),
                        _block("todo", "Milestone 1"),
                        _block("h2", "Risks"), _block("bullet", "")]},
            {"id": "weekly", "name": "Weekly review", "icon": "🔁",
             "blocks": [_block("h2", "Wins"), _block("bullet", ""),
                        _block("h2", "Lessons"), _block("bullet", ""),
                        _block("h2", "Next week"), _block("todo", "")]},
            {"id": "tasks-db", "name": "Task database", "icon": "🗂️",
             "database": True},
        ]

    # -- pages
    def create_page(self, title="Untitled", parent_id=None, icon="📄",
                    kind="page", template=None):
        page = {"id": _id(), "parent_id": parent_id,
                "title": str(title or "Untitled")[:200], "icon": icon,
                "kind": kind if kind in ("page", "database", "row") else "page",
                "favorite": False, "trashed_at": None,
                "created": _now(), "updated": _now(),
                "data": {"blocks": [], "props": {}, "properties": [],
                         "views": [], "row_templates": []}}
        if kind == "database":
            name_prop = _prop("Name")
            status = _prop("Status", "status",
                           ["Not started", "In progress", "Done"])
            page["data"]["properties"] = [name_prop, status]
            page["data"]["views"] = [
                {"id": _id(), "name": "Table", "type": "table"},
                {"id": _id(), "name": "Board", "type": "board",
                 "group_by": status["id"]}]
        if template:
            for t in self.templates():
                if t["id"] == template:
                    page["title"] = page["title"] if title != "Untitled" \
                        else t["name"]
                    page["icon"] = t["icon"]
                    if t.get("database"):
                        page["kind"] = "database"
                        name_prop = _prop("Name")
                        status = _prop("Status", "status",
                                       ["To do", "Doing", "Done"])
                        due = _prop("Due", "date")
                        page["data"]["properties"] = [name_prop, status, due]
                        page["data"]["views"] = [
                            {"id": _id(), "name": "Board", "type": "board",
                             "group_by": status["id"]},
                            {"id": _id(), "name": "Table", "type": "table"}]
                    else:
                        page["data"]["blocks"] = json.loads(
                            json.dumps(t["blocks"]))
                    break
        return self._save(page)

    def update_page(self, page_id, **fields):
        page = self.get(page_id)
        self._snapshot(page)
        for key in ("title", "icon", "parent_id", "favorite"):
            if key in fields and fields[key] is not None:
                page[key] = fields[key]
        if "blocks" in fields and fields["blocks"] is not None:
            page["data"]["blocks"] = self._clean_blocks(fields["blocks"])
        if "props" in fields and fields["props"] is not None:
            page["data"]["props"] = fields["props"]
        if "properties" in fields and fields["properties"] is not None:
            page["data"]["properties"] = fields["properties"]
        if "views" in fields and fields["views"] is not None:
            page["data"]["views"] = fields["views"]
        if "row_templates" in fields and fields["row_templates"] is not None:
            page["data"]["row_templates"] = fields["row_templates"]
        return self._save(page)

    def _clean_blocks(self, blocks):
        out = []
        for b in blocks or []:
            if not isinstance(b, dict):
                continue
            nb = _block(b.get("type", "text"), b.get("text", ""),
                        checked=b.get("checked"), rows=b.get("rows"),
                        url=b.get("url"), collapsed=b.get("collapsed"))
            if b.get("id"):
                nb["id"] = str(b["id"])[:32]
            nb["children"] = self._clean_blocks(b.get("children") or [])
            out.append(nb)
        return out

    def block_op(self, page_id, op, block_id=None, block=None,
                 index=None, text=None):
        page = self.get(page_id)
        blocks = page["data"].get("blocks") or []
        if op == "add":
            nb = self._clean_blocks([block or {}])[0]
            if index is None or index >= len(blocks):
                blocks.append(nb)
            else:
                blocks.insert(max(0, index), nb)
            result = nb
        elif op == "update":
            result = None
            for b in blocks:
                if b["id"] == block_id:
                    if block:
                        b.update(self._clean_blocks([block])[0])
                        b["id"] = block_id
                    if text is not None:
                        b["text"] = text
                    result = b
            if result is None:
                raise PlannerError("Block not found.")
        elif op == "delete":
            before = len(blocks)
            blocks = [b for b in blocks if b["id"] != block_id]
            if len(blocks) == before:
                raise PlannerError("Block not found.")
            result = {"deleted": block_id}
        elif op == "move":
            pos = next((i for i, b in enumerate(blocks)
                        if b["id"] == block_id), None)
            if pos is None:
                raise PlannerError("Block not found.")
            item = blocks.pop(pos)
            blocks.insert(max(0, min(index or 0, len(blocks))), item)
            result = item
        else:
            raise PlannerError(f"Unknown block operation: {op}")
        page["data"]["blocks"] = blocks
        self._snapshot(page)
        self._save(page)
        return {"block": result, "blocks": blocks}

    def trash(self, page_id, restore=False):
        page = self.get(page_id)
        page["trashed_at"] = None if restore else _now()
        self._save(page)
        # children follow the parent into / out of trash
        for child in self._all(include_trash=True):
            if child["parent_id"] == page_id:
                child["trashed_at"] = page["trashed_at"]
                self._save(child)
        return page

    def purge_trash(self):
        cutoff = _now() - TRASH_DAYS * 86400
        old = [p for p in self._all(include_trash=True)
               if p["trashed_at"] and p["trashed_at"] < cutoff]
        for p in old:
            self.db.execute("DELETE FROM pages WHERE id=?", (p["id"],))
        self.db.commit()
        return {"purged": len(old)}

    def delete_forever(self, page_id):
        self.get(page_id)
        self.db.execute("DELETE FROM pages WHERE id=?", (page_id,))
        self.db.commit()
        return {"deleted": page_id}

    def versions(self, page_id):
        rows = self.db.execute(
            "SELECT id, created FROM versions WHERE page_id=? "
            "ORDER BY created DESC", (page_id,)).fetchall()
        return [{"id": r["id"], "created": r["created"]} for r in rows]

    def restore_version(self, page_id, version_id):
        r = self.db.execute(
            "SELECT data FROM versions WHERE id=? AND page_id=?",
            (version_id, page_id)).fetchone()
        if not r:
            raise PlannerError("Version not found.")
        snap = json.loads(r["data"])
        page = self.get(page_id)
        self._snapshot(page)
        page["title"] = snap.get("title", page["title"])
        page["data"] = snap.get("data") or page["data"]
        return self._save(page)

    def search(self, q):
        q = (q or "").lower().strip()
        out = []
        for p in self._all():
            hay = p["title"].lower() + " " + " ".join(
                b.get("text", "") for b in p["data"].get("blocks") or [])
            if not q or q in hay.lower():
                out.append(self._summary(p))
        return out[:50]

    def _summary(self, p):
        return {k: p[k] for k in ("id", "parent_id", "title", "icon",
                                  "kind", "favorite", "trashed_at",
                                  "created", "updated")}

    def overview(self):
        self.purge_trash()
        pages = self._all(include_trash=True)
        live = [p for p in pages if not p["trashed_at"]]
        return {
            "pages": [self._summary(p) for p in live],
            "favorites": [self._summary(p) for p in live if p["favorite"]],
            "recent": [self._summary(p) for p in
                       sorted(live, key=lambda x: -x["updated"])[:10]],
            "trash": [self._summary(p) for p in pages if p["trashed_at"]],
            "templates": [{k: t[k] for k in ("id", "name", "icon")}
                          for t in self.templates()],
        }

    def breadcrumbs(self, page_id):
        chain, seen, cur = [], set(), self.get(page_id)
        while cur and cur["id"] not in seen:
            seen.add(cur["id"])
            chain.append(self._summary(cur))
            cur = None
            if chain[-1]["parent_id"]:
                try:
                    cur = self.get(chain[-1]["parent_id"])
                except PlannerError:
                    cur = None
        return list(reversed(chain))

    def backlinks(self, page_id):
        target = self.get(page_id)
        out = []
        for p in self._all():
            if p["id"] == page_id:
                continue
            text = " ".join(b.get("text", "")
                            for b in p["data"].get("blocks") or [])
            if f"[[{target['title']}]]" in text or page_id in text:
                out.append(self._summary(p))
        return out

    def comments(self, page_id):
        rows = self.db.execute(
            "SELECT * FROM comments WHERE page_id=? ORDER BY created",
            (page_id,)).fetchall()
        return [dict(r) for r in rows]

    def add_comment(self, page_id, text, block_id="", author="David"):
        self.get(page_id)
        cid = _id()
        self.db.execute("INSERT INTO comments VALUES (?,?,?,?,?,?,0)",
                        (cid, page_id, block_id or "", author,
                         str(text or "")[:2000], _now()))
        self.db.commit()
        return {"id": cid}

    def resolve_comment(self, comment_id):
        self.db.execute("UPDATE comments SET resolved=1 WHERE id=?",
                        (comment_id,))
        self.db.commit()
        return {"resolved": comment_id}

    # -- databases
    def add_row(self, db_id, title="Untitled", props=None,
                parent_row=None, template=None):
        db = self.get(db_id)
        if db["kind"] != "database":
            raise PlannerError("That page is not a database.")
        if template:
            for t in db["data"].get("row_templates") or []:
                if t.get("id") == template:
                    title = t.get("title", title)
                    props = {**(t.get("props") or {}), **(props or {})}
        row = self.create_page(title, parent_id=db_id, icon="📄",
                               kind="row")
        row["data"]["props"] = props or {}
        row["data"]["parent_row"] = parent_row
        return self._save(row)

    def _computed(self, db, row):
        props = dict(row["data"].get("props") or {})
        by_name = {}
        for p in db["data"].get("properties") or []:
            by_name[p["name"]] = props.get(p["id"], "")
        by_name["Name"] = row["title"]
        for p in db["data"].get("properties") or []:
            if p["type"] == "formula" and p.get("formula"):
                try:
                    props[p["id"]] = eval_formula(p["formula"], by_name)
                except PlannerError as exc:
                    props[p["id"]] = f"⚠ {exc}"
            elif p["type"] == "rollup" and p.get("relation_prop"):
                related = props.get(p["relation_prop"]) or []
                vals = []
                for rid in related if isinstance(related, list) else []:
                    try:
                        r = self.get(rid)
                        vals.append((r["data"].get("props") or {}).get(
                            p.get("rollup_prop"), 0))
                    except PlannerError:
                        pass
                nums = [v for v in vals if isinstance(v, (int, float))]
                agg = p.get("rollup_agg", "count")
                props[p["id"]] = (len(vals) if agg == "count" else
                                  sum(nums) if agg == "sum" else
                                  (sum(nums) / len(nums) if nums else 0)
                                  if agg == "average" else len(vals))
        return props

    def query_db(self, db_id, view=None):
        db = self.get(db_id)
        if db["kind"] != "database":
            raise PlannerError("That page is not a database.")
        view = view or {}
        rows = [p for p in self._all()
                if p["parent_id"] == db_id and p["kind"] == "row"]
        out = []
        for r in rows:
            item = self._summary(r)
            item["props"] = self._computed(db, r)
            item["parent_row"] = r["data"].get("parent_row")
            out.append(item)
        # filters: [{prop, op, value}], logic and/or
        filters = view.get("filters") or []
        if filters:
            def match(item, f):
                val = item["props"].get(f.get("prop"), "")
                if f.get("prop") == "title":
                    val = item["title"]
                op, want = f.get("op", "contains"), f.get("value", "")
                if op == "is":
                    return str(val) == str(want)
                if op == "is_not":
                    return str(val) != str(want)
                if op == "empty":
                    return val in ("", None, [])
                if op == "not_empty":
                    return val not in ("", None, [])
                if op in ("gt", "lt", "gte", "lte"):
                    try:
                        a, b = float(val), float(want)
                    except (TypeError, ValueError):
                        return False
                    return {"gt": a > b, "lt": a < b,
                            "gte": a >= b, "lte": a <= b}[op]
                if op == "checked":
                    return bool(val) == bool(want)
                return str(want).lower() in str(val).lower()
            if view.get("filter_logic") == "or":
                out = [r for r in out if any(match(r, f) for f in filters)]
            else:
                out = [r for r in out if all(match(r, f) for f in filters)]
        for s in reversed(view.get("sorts") or []):
            prop, desc = s.get("prop"), s.get("dir") == "desc"
            out.sort(key=lambda r: (str(r["title"]) if prop == "title"
                                    else str(r["props"].get(prop, ""))),
                     reverse=desc)
        totals = {}
        for p in db["data"].get("properties") or []:
            if p["type"] == "number" or p["type"] == "formula":
                nums = [r["props"].get(p["id"]) for r in out]
                nums = [n for n in nums if isinstance(n, (int, float))]
                totals[p["id"]] = {
                    "count": len(out), "sum": sum(nums),
                    "average": (sum(nums) / len(nums)) if nums else 0}
        groups = {}
        group_by = view.get("group_by")
        if group_by:
            for r in out:
                key = str(r["props"].get(group_by) or "No value")
                groups.setdefault(key, []).append(r["id"])
        return {"database": self._summary(db),
                "properties": db["data"].get("properties") or [],
                "views": db["data"].get("views") or [],
                "row_templates": db["data"].get("row_templates") or [],
                "rows": out, "totals": totals, "groups": groups}

    def button_action(self, db_id, row_id, prop_id):
        db, row = self.get(db_id), self.get(row_id)
        prop = next((p for p in db["data"].get("properties") or []
                     if p["id"] == prop_id), None)
        if not prop or prop["type"] != "button":
            raise PlannerError("Button property not found.")
        action = prop.get("action") or {}
        if action.get("set_prop"):
            row["data"].setdefault("props", {})[action["set_prop"]] = \
                action.get("set_value", True)
            self._save(row)
        return {"done": True, "label": prop["name"]}

    # -- import / export
    def import_data(self, filename, content_b64, parent_id=None):
        raw = base64.b64decode(content_b64 or "")
        name = (filename or "import").lower()
        created = []
        if name.endswith((".md", ".markdown", ".txt")):
            title = Path(filename).stem or "Imported"
            page = self.create_page(title, parent_id=parent_id)
            page["data"]["blocks"] = markdown_to_blocks(
                raw.decode("utf-8", "replace"))
            created.append(self._save(page))
        elif name.endswith((".html", ".htm")):
            text = raw.decode("utf-8", "replace")
            m = re.search(r"(?is)<title>(.*?)</title>", text)
            page = self.create_page(
                html.unescape(m.group(1)).strip() if m
                else Path(filename).stem, parent_id=parent_id)
            page["data"]["blocks"] = html_to_blocks(text)
            created.append(self._save(page))
        elif name.endswith((".csv", ".tsv")):
            created.append(self._import_csv(
                raw.decode("utf-8-sig", "replace"),
                "\t" if name.endswith(".tsv") else ",",
                Path(filename).stem, parent_id))
        elif name.endswith(".docx"):
            page = self.create_page(Path(filename).stem,
                                    parent_id=parent_id)
            page["data"]["blocks"] = markdown_to_blocks(
                self._docx_text(raw))
            created.append(self._save(page))
        elif name.endswith(".zip"):
            created.extend(self._import_zip(raw, parent_id))
        else:
            raise PlannerError("Unsupported file. Use Markdown, HTML, "
                               "CSV/TSV, Word .docx, or a zip export.")
        return {"created": [self._summary(p) for p in created]}

    def _import_csv(self, text, delim, title, parent_id):
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        if not rows:
            raise PlannerError("CSV file is empty.")
        header = [h.strip() or f"Column {i+1}"
                  for i, h in enumerate(rows[0])]
        db = self.create_page(title or "Imported table",
                              parent_id=parent_id, kind="database",
                              icon="🗂️")
        props = []
        for h in header:
            low = h.lower()
            ptype = ("status" if "status" in low else
                     "date" if "date" in low else
                     "email" if "email" in low else
                     "number" if any(k in low for k in
                                     ("price", "value", "amount", "views",
                                      "count", "qty")) else "text")
            props.append(_prop(h, ptype))
        db["data"]["properties"] = props
        db["data"]["views"] = [{"id": _id(), "name": "Table",
                                "type": "table"}]
        self._save(db)
        for row in rows[1:]:
            if not any(c.strip() for c in row):
                continue
            vals = {}
            for p, cell in zip(props, row):
                cell = cell.strip()
                if p["type"] == "number":
                    try:
                        cell = float(cell.replace(",", ""))
                        cell = int(cell) if cell == int(cell) else cell
                    except ValueError:
                        pass
                vals[p["id"]] = cell
            self.add_row(db["id"], row[0].strip() or "Untitled", vals)
        return db

    def _docx_text(self, raw):
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
            xml = zf.read("word/document.xml")
        except Exception as exc:
            raise PlannerError("Could not read that Word file.") from exc
        root = ET.fromstring(xml)
        ns = {"w": "http://schemas.openxmlformats.org/"
                   "wordprocessingml/2006/main"}
        lines = []
        for para in root.iter("{%s}p" % ns["w"]):
            style = para.find(".//w:pStyle", ns)
            style = style.get("{%s}val" % ns["w"]) if style is not None else ""
            text = "".join(t.text or "" for t in para.iter("{%s}t" % ns["w"]))
            if not text.strip():
                continue
            if style and "Heading1" in style:
                lines.append(f"# {text}")
            elif style and "Heading2" in style:
                lines.append(f"## {text}")
            else:
                lines.append(text)
        return "\n\n".join(lines)

    def _import_zip(self, raw, parent_id):
        """Notion export zip (md/csv/html inside) and Obsidian vault
        zip (md files in folders) share this path."""
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
        except Exception as exc:
            raise PlannerError("Could not read that zip file.") from exc
        created, folders = [], {}
        names = [n for n in zf.namelist()
                 if not n.endswith("/") and "__MACOSX" not in n]
        if len(names) > 500:
            raise PlannerError("Zip has too many files (max 500).")
        for name in sorted(names):
            low = name.lower()
            if not low.endswith((".md", ".csv", ".html", ".htm")):
                continue
            parts = [p for p in Path(name).parts[:-1] if p not in (".",)]
            parent = parent_id
            path_key = ""
            for part in parts:
                path_key += "/" + part
                if path_key not in folders:
                    folder = self.create_page(part, parent_id=parent,
                                              icon="📁")
                    folders[path_key] = folder["id"]
                    created.append(folder)
                parent = folders[path_key]
            data = zf.read(name)
            if len(data) > 5_000_000:
                continue
            result = self.import_data(
                Path(name).name, base64.b64encode(data).decode(), parent)
            created.extend(self.get(c["id"]) for c in result["created"])
        if not created:
            raise PlannerError("No Markdown, CSV or HTML pages found "
                               "in that zip.")
        return created

    def export_data(self, fmt, page_id=None):
        if fmt == "csv":
            if not page_id:
                raise PlannerError("Choose a database to export as CSV.")
            result = self.query_db(page_id)
            buf = io.StringIO()
            writer = csv.writer(buf)
            props = result["properties"]
            writer.writerow([p["name"] for p in props] or ["Name"])
            for r in result["rows"]:
                writer.writerow([r["title"] if i == 0 else
                                 r["props"].get(p["id"], "")
                                 for i, p in enumerate(props)])
            return {"filename": "planner-export.csv",
                    "content": buf.getvalue(), "mime": "text/csv"}
        pages = [self.get(page_id)] if page_id else \
            [p for p in self._all() if p["kind"] != "row"]
        if fmt == "markdown":
            parts = []
            for p in pages:
                parts.append(f"# {p['title']}\n\n" +
                             blocks_to_markdown(p["data"].get("blocks")))
                if p["kind"] == "database":
                    q = self.query_db(p["id"])
                    for r in q["rows"]:
                        parts.append(f"- {r['title']}")
            return {"filename": "planner-export.md",
                    "content": "\n\n".join(parts), "mime": "text/markdown"}
        if fmt in ("html", "pdf", "portable"):
            body = "\n".join(
                f"<h1>{html.escape(p['title'])}</h1>" +
                blocks_to_html(p["data"].get("blocks")) for p in pages)
            if fmt == "portable":
                return {"filename": "localbotz-planner.html",
                        "content": self._portable_html(),
                        "mime": "text/html"}
            doc = ("<!doctype html><html><head><meta charset=utf-8>"
                   "<title>LocalBotz Planner</title><style>"
                   "body{font-family:system-ui;max-width:760px;margin:40px auto;"
                   "padding:0 20px;line-height:1.6}table{border-collapse:collapse}"
                   "td{border:1px solid #ccc;padding:6px 10px}"
                   ".callout{background:#eef7f2;padding:12px;border-radius:8px}"
                   "@media print{body{margin:0}}</style></head><body>"
                   + body + "</body></html>")
            if fmt == "pdf":
                return {"filename": "planner-export.html", "content": doc,
                        "mime": "text/html",
                        "note": "Open in a browser and Print → Save as PDF."}
            return {"filename": "planner-export.html", "content": doc,
                    "mime": "text/html"}
        if fmt == "backup":
            data = {"pages": self._all(include_trash=True),
                    "exported": _now()}
            return {"filename": "localbotz-planner-backup.json",
                    "content": json.dumps(data, indent=1),
                    "mime": "application/json"}
        raise PlannerError(f"Unknown export format: {fmt}")

    def _portable_html(self):
        data = json.dumps({"pages": self._all()}).replace("</", "<\\/")
        return """<!doctype html><html><head><meta charset=utf-8>
<title>LocalBotz Planner</title><style>
body{font-family:system-ui;margin:0;display:flex;height:100vh}
#side{width:260px;background:#f6f7f5;padding:16px;overflow:auto}
#main{flex:1;padding:32px;overflow:auto;max-width:820px}
button{cursor:pointer} .page{padding:6px;cursor:pointer;border-radius:6px}
.page:hover{background:#e8ece9} textarea{width:100%;min-height:50vh}
</style></head><body>
<div id=side><h3>📒 LocalBotz Planner</h3><div id=list></div>
<p><button onclick=saveFile()>💾 Save notebook</button></p>
<p><small>One file, no account. Edit saves into this file where
your browser allows it, otherwise downloads an updated copy.</small></p></div>
<div id=main><h1 id=title></h1><textarea id=editor></textarea></div>
<script>
let DB=__DATA__;let cur=null;
function md(p){return (p.data.blocks||[]).map(b=>b.text||'').join('\\n')}
function render(){list.innerHTML=DB.pages.filter(p=>p.kind!=='row')
 .map(p=>`<div class=page onclick="openPage('${p.id}')">${p.icon} ${p.title}</div>`).join('')}
function openPage(id){cur=DB.pages.find(p=>p.id===id);
 title.textContent=cur.title;editor.value=md(cur)}
editor.oninput=()=>{if(cur)cur.data.blocks=[{id:'b1',type:'text',text:editor.value}]};
async function saveFile(){const html='<!doctype html>'+document.documentElement.outerHTML
 .replace(/let DB=.*?;let cur/, 'let DB='+JSON.stringify(DB)+';let cur');
 if(window.showSaveFilePicker){try{const h=await showSaveFilePicker(
  {suggestedName:'localbotz-planner.html'});
  const w=await h.createWritable();await w.write(html);await w.close();return}catch(e){}}
 const a=document.createElement('a');
 a.href=URL.createObjectURL(new Blob([html],{type:'text/html'}));
 a.download='localbotz-planner.html';a.click()}
render();if(DB.pages.length)openPage(DB.pages[0].id);
</script></body></html>""".replace("__DATA__", data)

    # -- AI (propose, never apply without approval)
    def ai_propose(self, page_id, prompt):
        page = self.get(page_id)
        current = blocks_to_markdown(page["data"].get("blocks"))
        proposal = None
        if self.sidecar is not None:
            try:
                from service_models import chat_for_task
                result = chat_for_task(self.sidecar, "writing", [
                    {"role": "system", "content":
                     "You edit a planner page. Reply with ONLY the full "
                     "revised page in Markdown. Keep facts, follow the "
                     "user instruction."},
                    {"role": "user", "content":
                     f"Page: {page['title']}\n\n{current}\n\n"
                     f"Instruction: {prompt}"}])
                text = (result or {}).get("text") or \
                    (result or {}).get("content") or ""
                if text.strip():
                    proposal = text.strip()
            except Exception:
                proposal = None
        if proposal is None:
            proposal = current + f"\n\n- [ ] {prompt}"
            note = ("No AI model answered, so this is a simple "
                    "appended to-do proposal. Connect a provider key "
                    "or a local model in Hub/Models for real AI edits.")
        else:
            note = "AI proposal — nothing changes until you allow it."
        return {"page_id": page_id, "current_markdown": current,
                "proposed_markdown": proposal, "note": note}

    def ai_apply(self, page_id, proposed_markdown):
        page = self.get(page_id)
        self._snapshot(page)
        page["data"]["blocks"] = markdown_to_blocks(proposed_markdown)
        return self._save(page)


def planner_routes(store, method, path, query, body):
    body = body or {}
    q = {k: v[0] if isinstance(v, list) else v
         for k, v in (query or {}).items()}
    if path == "/planner/overview" and method == "GET":
        return 200, store.overview()
    if path == "/planner/search" and method == "GET":
        return 200, {"results": store.search(q.get("q", ""))}
    if path == "/planner/page" and method == "GET":
        page = store.get(q.get("id", ""))
        return 200, {"page": page,
                     "breadcrumbs": store.breadcrumbs(page["id"]),
                     "backlinks": store.backlinks(page["id"]),
                     "comments": store.comments(page["id"]),
                     "versions": store.versions(page["id"])}
    if path == "/planner/page" and method == "POST":
        return 200, {"page": store.create_page(
            body.get("title", "Untitled"), body.get("parent_id"),
            body.get("icon", "📄"), body.get("kind", "page"),
            body.get("template"))}
    if path == "/planner/page/update" and method == "POST":
        return 200, {"page": store.update_page(body.get("id", ""), **{
            k: body.get(k) for k in
            ("title", "icon", "parent_id", "favorite", "blocks",
             "props", "properties", "views", "row_templates")})}
    if path == "/planner/block" and method == "POST":
        return 200, store.block_op(
            body.get("page_id", ""), body.get("op", ""),
            body.get("block_id"), body.get("block"),
            body.get("index"), body.get("text"))
    if path == "/planner/trash" and method == "POST":
        return 200, {"page": store.trash(body.get("id", ""),
                                         bool(body.get("restore")))}
    if path == "/planner/delete-forever" and method == "POST":
        return 200, store.delete_forever(body.get("id", ""))
    if path == "/planner/version/restore" and method == "POST":
        return 200, {"page": store.restore_version(
            body.get("page_id", ""), body.get("version_id", ""))}
    if path == "/planner/comment" and method == "POST":
        if body.get("resolve"):
            return 200, store.resolve_comment(body["resolve"])
        return 200, store.add_comment(body.get("page_id", ""),
                                      body.get("text", ""),
                                      body.get("block_id", ""))
    if path == "/planner/db/query" and method == "POST":
        return 200, store.query_db(body.get("id", ""), body.get("view"))
    if path == "/planner/db/row" and method == "POST":
        return 200, {"row": store.add_row(
            body.get("db_id", ""), body.get("title", "Untitled"),
            body.get("props"), body.get("parent_row"),
            body.get("template"))}
    if path == "/planner/db/button" and method == "POST":
        return 200, store.button_action(body.get("db_id", ""),
                                        body.get("row_id", ""),
                                        body.get("prop_id", ""))
    if path == "/planner/import" and method == "POST":
        return 200, store.import_data(body.get("filename", ""),
                                      body.get("content_b64", ""),
                                      body.get("parent_id"))
    if path == "/planner/export" and method == "POST":
        return 200, store.export_data(body.get("format", "markdown"),
                                      body.get("page_id"))
    if path == "/planner/ai/propose" and method == "POST":
        return 200, store.ai_propose(body.get("page_id", ""),
                                     body.get("prompt", ""))
    if path == "/planner/ai/apply" and method == "POST":
        return 200, {"page": store.ai_apply(
            body.get("page_id", ""), body.get("proposed_markdown", ""))}
    return 404, {"error": f"Unknown planner route: {path}"}
