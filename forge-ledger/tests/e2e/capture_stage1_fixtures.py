"""실서버에서 읽은 자료의 익명화 고정 자료를 저장소 밖에 생성한다."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import tests  # noqa: F401

from ledger.flows import Repo
from ledger.migrate_apply import _MARKER_ATTRIBUTE_RE, _TAG_RE, _marker_keys
from ledger.plane import PlaneClient, PlaneSettings
from ledger.work import _first_line, render_next
from ledger.worklog_plane import parse_comment
from tests.fixtures_replay import ReplayPlane

KINDS = ("work_comments", "worklog_comments", "blocked_items", "attribute_markers", "visible_markers")
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")
MONTH = re.compile(r"\d{4}-\d\d")
TAGS = set(
    "p br span div ul ol li strong em b i code pre a h1 h2 h3 h4 h5 h6 table thead tbody tr th td blockquote".split()
)


def marker_shapes(body):
    lines = [text.strip() for text in _TAG_RE.split(body) if text.strip()]
    return bool(_MARKER_ATTRIBUTE_RE.findall(body)), bool(lines and html.unescape(lines[-1]).startswith("fl:"))


def capture(client, *, project_key, codes, worklog_key, month):
    projects = client.list_projects()
    project = next(p for p in projects if p.get("identifier") == project_key)
    worklog = next(p for p in projects if p.get("identifier") == worklog_key)
    selected_projects = [project] if project == worklog else [project, worklog]
    result = {
        "projects": selected_projects,
        "items": {},
        "states": {},
        "labels": {},
        "comments": {},
        "worklog_comments": [],
        "workspace": client._settings.workspace,
    }
    pid = str(project["id"])
    all_items = client.list_items(pid)
    states = client.list_states(pid)
    labels = client.list_labels(pid)
    state_groups = {str(s["id"]): s.get("group") for s in states}
    label_names = {str(label["id"]): label.get("name") for label in labels}
    blocked = [
        i
        for i in all_items
        if i.get("external_source") == "forge-ledger-pmt"
        and _first_line(str(i.get("description_html") or "")).startswith("차단: ")
    ]
    blocked.sort(
        key=lambda i: (
            not (
                state_groups.get(str(i.get("state"))) == "unstarted"
                and "paused" not in {label_names.get(str(x)) for x in i.get("labels") or []}
            )
        )
    )
    selected = {str(i["id"]) for i in all_items if f"{project_key}-{i.get('sequence_id')}" in codes}
    for item in blocked[:3]:
        selected.add(str(item["id"]))
        keys = _first_line(str(item.get("description_html")))[4:].split(",")
        selected.update(str(i["id"]) for i in all_items if i.get("external_id") in {k.strip() for k in keys})
    found = set()
    for item in all_items:
        iid = str(item["id"])
        comments = client.list_comments(pid, iid)
        for comment in comments:
            body = str(comment.get("comment_html") or "")
            for kind, present in zip(("attribute", "visible"), marker_shapes(body)):
                if present and kind not in found:
                    found.add(kind)
                    selected.add(iid)
        result["comments"][iid] = comments
    result["items"][pid] = [i for i in all_items if str(i["id"]) in selected]
    result["comments"] = {k: v for k, v in result["comments"].items() if k in selected}
    result["states"][pid], result["labels"][pid] = states, labels
    wid = str(worklog["id"])
    if wid != pid:
        result["states"][wid], result["labels"][wid] = client.list_states(wid), client.list_labels(wid)
        result["items"][wid] = []
    for item in client.list_items(wid):
        if item.get("external_source") == "forge-ledger-worklog" and str(item.get("external_id", "")).endswith(
            "/" + month
        ):
            result["items"][wid].append(item)
            comments = client.list_comments(wid, str(item["id"]))
            result["comments"][str(item["id"])] = comments
            result["worklog_comments"].extend(comments)
    return result


class Sanitizer:
    def __init__(self, raw):
        self.maps = {}
        stamps = set(ISO.findall(json.dumps(raw, ensure_ascii=False)))

        self.instants = {}
        for value in stamps:
            try:
                self.instants[value] = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue

        ordered = sorted(set(self.instants.values()))
        self.times = {
            value: datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=n) for n, value in enumerate(ordered)
        }

    def mapped(self, category, value, prefix):
        values = self.maps.setdefault(category, {})
        if value not in values:
            values[value] = f"{prefix}{len(values) + 1}"
        return values[value]

    def key(self, value):
        parts = value.split("/")
        result = []
        for part in parts:
            if MONTH.fullmatch(part):
                result.append("2026-01")
            elif part.startswith("pmt:"):
                result.append("pmt:" + self.mapped("key", part[4:], "key-"))
            else:
                result.append(self.mapped("key", part, "key-"))
        return "/".join(result)

    def timestamp(self, value):
        def replace(match):
            old = match.group()
            date = self.instants.get(old)
            if date is None:
                return "글"
            new = self.times[date].isoformat(timespec="seconds")
            return new[:-6] + "Z" if old.endswith("Z") else new

        return ISO.sub(replace, value)

    def text(self, text, references=()):
        original = text
        text = self.timestamp(text)
        old_spaces = [i for i, char in enumerate(original) if char.isspace()]
        new_spaces = [i for i, char in enumerate(text) if char.isspace()]
        positions = dict(zip(old_spaces, new_spaces))
        refs = {positions[start]: (length, reference) for start, length, reference in references}

        def render(start, end):
            result = []
            while start < end:
                if start in refs:
                    length, reference = refs[start]
                    result.append(reference)
                    start += length
                else:
                    result.append(html.escape(text[start], quote=False))
                    start += 1
            return "".join(result)

        if text.startswith("차단: "):
            result = ["차단:"]
            for part in re.finditer(r"[^,]+|,", text[3:]):
                start, end = part.start() + 3, part.end() + 3
                if part.group() == ",":
                    result.append(",")
                    continue
                value = part.group()
                leading = len(value) - len(value.lstrip())
                trailing = len(value.rstrip())
                result.append(render(start, start + leading))
                if leading < trailing:
                    result.append(self.key(value[leading:trailing]))
                    result.append(render(start + trailing, end))
            return "".join(result)
        if text.startswith("[일지] "):
            match = re.fullmatch(r"\[일지\] (\S+) (.+?) (auto|manual)(?: repo=(.+?))?(?: item=(.+))?", text)
            if match and ISO.fullmatch(match.group(1)):
                replacements = [(2, "host", "host-"), (4, "repo", "repo-"), (5, "item", "ITEM-")]
                result = []
                position = 0
                for group, category, prefix in replacements:
                    if match.group(group) is not None:
                        start, end = match.span(group)
                        result.append(render(position, start))
                        result.append(html.escape(self.mapped(category, match.group(group), prefix), quote=False))
                        position = end
                result.append(render(position, len(text)))
                return "".join(result)
        pattern = re.compile(
            r"\[착수 취소\]|\[착수\]|\[인계\]|\[검증\]|\[종료\]|\[일지\]|차단:\s*|fl:[^\s<]+|ref=[^\s<]+|head=[^\s<]+|did:|next:|pmt:[^\s,<]+|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|\+00:00)|\s+|,|[^\s,]+"
        )
        result = []
        for match in pattern.finditer(text):
            part = match.group()
            if part.startswith("fl:"):
                result.append(html.escape("fl:" + self.key(part[3:]), quote=False))
            elif part.startswith("pmt:"):
                result.append(html.escape(self.key(part), quote=False))
            elif part.startswith("ref="):
                result.append(html.escape("ref=" + self.mapped("id", part[4:], "uid-"), quote=False))
            elif part.startswith("head="):
                result.append("head=abcdef0")
            elif (
                part.isspace()
                or part in (",", "[착수 취소]", "[착수]", "[인계]", "[검증]", "[종료]", "[일지]", "did:", "next:")
                or part.startswith("차단:")
                or ISO.fullmatch(part)
            ):
                result.append(render(match.start(), match.end()))
            else:
                result.append("글")
        return "".join(result)

    def html(self, value):
        sanitizer = self

        class Parser(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=False)
                self.out = []
                self.data = []
                self.references = []
                self.length = 0

            def flush(self):
                if self.data:
                    self.out.append(sanitizer.text("".join(self.data), self.references))
                    self.data = []
                    self.references = []
                    self.length = 0

            def handle_starttag(self, tag, attrs):
                self.flush()
                tag = tag if tag in TAGS else "span"
                clean = []
                for key, val in attrs:
                    if key == "class":
                        clean.append('class="editor"')
                    elif key == "data-id":
                        clean.append('data-id="x"')
                    elif key == "data-fl-key" and val is not None:
                        clean.append('data-fl-key="' + html.escape(sanitizer.key(val), quote=True) + '"')
                self.out.append("<" + tag + (" " + " ".join(clean) if clean else "") + ">")

            def handle_startendtag(self, tag, attrs):
                self.handle_starttag(tag, attrs)
                self.out[-1] = self.out[-1][:-1] + "/>"

            def reference(self, reference):
                decoded = html.unescape(reference)
                if decoded.isspace():
                    self.references.append((self.length, len(decoded), reference))
                self.handle_data(decoded)

            def handle_entityref(self, name):
                self.reference("&" + name + ";")

            def handle_charref(self, name):
                self.reference("&#" + name + ";")

            def handle_endtag(self, tag):
                self.flush()
                self.out.append("</" + (tag if tag in TAGS else "span") + ">")

            def handle_data(self, data):
                self.data.append(data)
                self.length += len(data)

            def handle_comment(self, data):
                self.flush()

            def handle_decl(self, decl):
                self.flush()

            def handle_pi(self, data):
                self.flush()

            def unknown_decl(self, data):
                self.flush()

        parser = Parser()
        parser.feed(value)
        parser.close()
        parser.flush()
        return "".join(parser.out)

    def obj(self, obj):
        result = {}
        for key, value in obj.items():
            if value is None and key in ("state", "parent", "assignees", "labels"):
                result[key] = None
            elif key in ("id", "actor", "parent", "state") and isinstance(value, str):
                result[key] = self.mapped("id", value, "uid-")
            elif key in ("assignees", "labels") and isinstance(value, list):
                result[key] = [self.mapped("id", str(v), "uid-") for v in value]
            elif key in ("name", "title", "display_name") and isinstance(value, str):
                if value in ("paused", "failed", "skipped", "blocked"):
                    result[key] = value
                else:
                    suffix = " 2026-01" if re.search(r" \d{4}-\d\d$", value) else ""
                    result[key] = self.mapped("name", value, "이름-") + suffix
            elif key == "identifier":
                result[key] = self.mapped("project", value, "F")
                result[key] = "F" + chr(ord("X") + int(result[key][1:]) - 1)
            elif key == "sequence_id":
                result[key] = value
            elif key == "external_id" and isinstance(value, str):
                result[key] = self.key(value)
            elif key in ("description_html", "comment_html") and isinstance(value, str):
                result[key] = self.html(value)
            elif key in ("created_at", "updated_at") and isinstance(value, str):
                result[key] = self.timestamp(value) if ISO.fullmatch(value) else ""
            elif key == "group":
                result[key] = value
            elif key == "external_source":
                result[key] = value if value in ("forge-ledger-pmt", "forge-ledger-worklog") else "other"
        return result


def sanitize(snapshot):
    s = Sanitizer(snapshot)
    projects = [s.obj(p) for p in snapshot["projects"]]
    items = {}
    for project, rows in snapshot["items"].items():
        mapped = s.mapped("id", project, "uid-")
        items[mapped] = []
        for index, row in enumerate(rows, 1):
            item = s.obj(row)
            item["sequence_id"] = index
            items[mapped].append(item)
    return {
        "projects": projects,
        "items": items,
        "states": {s.mapped("id", k, "uid-"): [s.obj(v) for v in rows] for k, rows in snapshot["states"].items()},
        "labels": {s.mapped("id", k, "uid-"): [s.obj(v) for v in rows] for k, rows in snapshot["labels"].items()},
        "comments": {s.mapped("id", k, "uid-"): [s.obj(v) for v in rows] for k, rows in snapshot["comments"].items()},
        "worklog_comments": [s.obj(v) for v in snapshot["worklog_comments"]],
        "workspace": s.mapped("name", snapshot["workspace"], "이름-"),
    }


def expectations(snapshot):
    replay = ReplayPlane(snapshot)
    comments = [c for rows in snapshot["comments"].values() for c in rows]
    first_lines = {str(c["id"]): _first_line(str(c.get("comment_html") or "")) for c in comments}
    entries = {str(c["id"]): parse_comment(c, snapshot["workspace"]) for c in snapshot["worklog_comments"]}
    markers = {str(c["id"]): sorted(_marker_keys(str(c.get("comment_html") or ""))) for c in comments}
    pid = str(snapshot["projects"][0]["id"])
    states = {str(s["id"]): s.get("group") for s in replay.list_states(pid)}
    labels = {str(label["id"]): label.get("name") for label in replay.list_labels(pid)}
    counts = {
        "work_comments": sum(
            bool(re.match(r"^\[(착수 취소|착수|인계|검증|종료)\](?: |$)", v)) for v in first_lines.values()
        ),
        "worklog_comments": sum(v is not None for v in entries.values()),
        "blocked_items": sum(
            states.get(str(i.get("state"))) == "unstarted"
            and "paused" not in {labels.get(str(x)) for x in i.get("labels") or []}
            and _first_line(str(i.get("description_html") or "")).startswith("차단: ")
            for i in replay.list_items(pid)
        ),
        "attribute_markers": sum(marker_shapes(str(c.get("comment_html") or ""))[0] for c in comments),
        "visible_markers": sum(marker_shapes(str(c.get("comment_html") or ""))[1] for c in comments),
    }
    with tempfile.TemporaryDirectory() as directory:
        next_text = render_next(replay, pid, Repo.at(Path(directory)), datetime.now(timezone.utc), limit=1000000)
    return {
        "first_lines": first_lines,
        "worklog_entries": {k: asdict(v) if v else None for k, v in entries.items()},
        "marker_keys": markers,
        "next_text": next_text,
        "counts": counts,
        "missing": [k for k in KINDS if counts[k] == 0],
    }


def inside_repository(path):
    path = path.expanduser().resolve()
    for parent in (path, *path.parents):
        if (parent / ".git").exists():
            return True
    probe = path
    while not probe.exists():
        probe = probe.parent
    result = subprocess.run(
        ["git", "-C", str(probe), "rev-parse", "--is-inside-work-tree"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return result.returncode == 0 and result.stdout.strip() == "true"


def write_outputs(out, raw, snapshot, expected):
    out = out.expanduser()
    if inside_repository(out) or os.path.lexists(out):
        raise ValueError("사용할 수 없는 출력 폴더입니다")
    out.mkdir(parents=True, mode=0o700)
    out.chmod(0o700)
    for name, data in (("raw.json", raw), ("snapshot.json", snapshot), ("expected.json", expected)):
        path = out / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(data, stream, ensure_ascii=False, indent=2)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--item", action="append", required=True)
    parser.add_argument("--worklog-project", required=True)
    parser.add_argument("--worklog-month", required=True)
    parser.add_argument("--out", type=Path, default=Path("~/.local/state/forge-ledger/fixtures-raw/"))
    args = parser.parse_args(argv)
    if inside_repository(args.out):
        print("저장소 안에는 출력할 수 없습니다", file=sys.stderr)
        return 2
    if os.path.lexists(args.out.expanduser()):
        print("출력 경로가 이미 존재합니다", file=sys.stderr)
        return 2
    client = PlaneClient(PlaneSettings.from_env(os.environ))
    raw = capture(
        client, project_key=args.project, codes=args.item, worklog_key=args.worklog_project, month=args.worklog_month
    )
    snapshot = sanitize(raw)
    expected = expectations(snapshot)
    write_outputs(args.out, raw, snapshot, expected)
    print(json.dumps({"counts": expected["counts"], "missing": expected["missing"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
