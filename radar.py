from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import html
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, urlopen
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

ARXIV = "https://export.arxiv.org/api/query"
ATOM = "{http://www.w3.org/2005/Atom}"
OPEN = "{http://a9.com/-/spec/opensearch/1.1/}"
SHANGHAI = ZoneInfo("Asia/Shanghai")
PAGE = 100
MAX_RESULTS = 2000
MAX_DOWNLOAD = 10_000_000
ARXIV_ID = re.compile(r"(?:[a-z][a-z0-9.-]*/[0-9]{7}|[0-9]{4}\.[0-9]{4,5})(?:v[1-9][0-9]*)?", re.I)
SURVEY = re.compile(r"\b(?:(?:a|an)\s+(?:(?:comprehensive|systematic|structured|updated)\s+)?(?:survey|review|tutorial)\b(?:\s+(?:of|on|for|over|and)\b|\s*$)|(?:survey|tutorial)\s+(?:of|on)\b|systematic review|scoping review|literature review|meta-analysis)\b", re.I)
EXCLUDE = re.compile(r"\b(?:weapon(?:ization|ized|s)?|munitions?|missile(?:s)?|bioweapons?|exploit development|offensive cyber)\b", re.I)

# Edit topic names, arXiv categories, and labeled phrases in topics.json.
TOPICS = json.loads(Path(__file__).with_name("topics.json").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Paper:
    key: str
    title: str
    abstract: str
    published: datetime
    authors: tuple[str, ...]
    categories: tuple[str, ...]

    @property
    def link(self):
        return f"https://arxiv.org/abs/{self.key}"

    @property
    def is_survey(self):
        return bool(SURVEY.search(self.title))


def normal(s):
    return re.sub(r"[\W_]+", " ", s.casefold(), flags=re.UNICODE).strip()


def compact(s):
    return " ".join(s.split())


def md(s):
    s = html.escape(compact(s), quote=False).replace("@", "＠")
    return "".join("\\" + c if c in r"\`*_[]{}!|" else c for c in s)


def shorten(s, n):
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def term_in(term, normalized):
    return f" {term} " in normalized or (not term.endswith("s") and f" {term}s " in normalized)


def labels(p, topic):
    _, cats, groups = TOPICS[topic]
    if not set(cats).intersection(p.categories) or EXCLUDE.search(p.title + " " + p.abstract):
        return (), 0
    title, whole = " " + normal(p.title) + " ", " " + normal(p.title + " " + p.abstract) + " "
    matched, score = [], 0
    for label, phrases in groups.items():
        counts = [(term_in(x, title), term_in(x, whole)) for x in set(map(normal, phrases))]
        if any(w for _, w in counts):
            matched.append(label)
            score += sum((3 if t else 1) for t, w in counts if w)
    return tuple(matched), score


def parse_feed(raw):
    root = ET.fromstring(raw)
    if root.tag != ATOM + "feed":
        raise ValueError("arXiv did not return an Atom feed")
    total = int(root.findtext(OPEN + "totalResults", default="-1"))
    if total < 0:
        raise ValueError("arXiv response missing count")
    papers = []
    for entry in root.findall(ATOM + "entry"):
        def field(k):
            return compact(entry.findtext(ATOM + k, default=""))

        path = urlsplit(field("id")).path.removeprefix("/abs/")
        if not ARXIV_ID.fullmatch(path):
            raise ValueError("arXiv returned an invalid paper identifier")
        title = field("title")
        if not title:
            raise ValueError("arXiv returned an untitled paper")
        key = re.sub(r"v[1-9][0-9]*$", "", path, flags=re.I)
        published = datetime.fromisoformat(field("published").replace("Z", "+00:00"))
        if published.tzinfo is None:
            raise ValueError("arXiv returned a date without offset")
        authors = tuple(compact(a.findtext(ATOM + "name", default="")) for a in entry.findall(ATOM + "author"))
        cats = tuple(c.get("term", "") for c in entry.findall(ATOM + "category"))
        papers.append(Paper(key, title, field("summary"), published, tuple(filter(None, authors)), cats))
    return total, papers


def query_for(topic, lower, upper):
    _, cats, groups = TOPICS[topic]
    terms = sorted({p for ps in groups.values() for p in ps})
    cs = " OR ".join(f"cat:{c}" for c in cats)
    words = " OR ".join(f'(ti:"{t}" OR abs:"{t}")' for t in terms)
    start, end = (dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M") for dt in (lower, upper))
    return f"({cs}) AND ({words}) AND submittedDate:[{start} TO {end}]"


class Arxiv:
    def __init__(self):
        self.last = 0.0

    def request(self, params):
        url = ARXIV + "?" + urlencode(params)
        for attempt in range(4):
            time.sleep(max(0, 3.1 - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            try:
                with urlopen(Request(url, headers={"User-Agent": "DailyPaperRadar/1.0 (public arXiv metadata digest)"}), timeout=40) as res:
                    raw = res.read(MAX_DOWNLOAD + 1)
                    if len(raw) > MAX_DOWNLOAD:
                        raise ValueError("arXiv response exceeded safe limit")
                return parse_feed(raw)
            except HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt == 3:
                    raise RuntimeError(f"arXiv request failed (HTTP {exc.code})") from None
                retry = exc.headers.get("Retry-After", "")
                time.sleep(min(60, int(retry)) if retry.isdigit() else 5 * 2**attempt)
            except (URLError, TimeoutError, ET.ParseError) as exc:
                if attempt == 3:
                    raise RuntimeError(f"arXiv request failed ({type(exc).__name__})") from None
                time.sleep(5 * 2**attempt)

    def collect(self, lower, upper):
        found = {}
        for topic in TOPICS:
            start = 0
            while True:
                total, page = self.request({
                    "search_query": query_for(topic, lower, upper),
                    "sortBy": "submittedDate", "sortOrder": "descending",
                    "start": start, "max_results": PAGE,
                })
                if total > MAX_RESULTS:
                    raise RuntimeError(f"{topic} matched {total} results; narrow the configured window")
                if not page and start < total:
                    raise RuntimeError(f"arXiv pagination ended unexpectedly for {topic}")
                for p in page:
                    # The upstream range is minute-granular; enforce the actual UTC bounds locally.
                    if lower <= p.published <= upper:
                        found[p.key] = p
                start += len(page)
                if start >= total:
                    print(f"{topic}: {start} upstream results", flush=True)
                    break
        return list(found.values())


def get_state(root):
    p = root / "archive-state.json"
    state = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"seen": {}, "last_success_date": None}
    if not isinstance(state.get("seen"), dict) or "last_success_date" not in state:
        raise ValueError("archive-state.json is invalid; refusing to discard deduplication history")
    return state


def collect_bounds(state, now, overlap):
    if not 1 <= overlap <= 30:
        raise ValueError("lookback days must be 1–30")
    lower = now - timedelta(days=overlap)
    if state["last_success_date"]:
        prev = datetime.fromisoformat(state["last_success_date"]).replace(tzinfo=SHANGHAI)
        lower = max(now - timedelta(days=30), min(lower, prev - timedelta(days=overlap)))
    return lower.astimezone(timezone.utc), now.astimezone(timezone.utc)


def merge_day(papers, state, now):
    today = now.date().isoformat()
    seen = state["seen"]
    for paper in papers:
        if paper.key not in seen:
            matches = [k for k in TOPICS if labels(paper, k)[0]]
            if matches:
                seen[paper.key] = {
                    "day": today, "title": paper.title, "authors": list(paper.authors),
                    "published": paper.published.date().isoformat(),
                    "survey": paper.is_survey, "topics": {k: list(labels(paper, k)[0]) for k in matches},
                    "scores": {k: labels(paper, k)[1] for k in matches},
                    "primary": max(matches, key=lambda k: labels(paper, k)[1]),
                }
    state["last_success_date"] = max(today, state["last_success_date"] or today)
    return {key: p for key, p in seen.items() if p["day"] == today}


def ordered(entries, topic):
    return sorted(
        ((key, p) for key, p in entries.items() if topic in p["topics"]),
        key=lambda row: (row[1]["survey"], row[1]["scores"][topic], row[1]["published"], row[0]),
        reverse=True,
    )


def archive_files(entries, day):
    files = {}
    index = [
        f"# 论文日报 | {day}", "",
        f"共新增 **{len(entries)}** 篇不同论文，其中 **{sum(p['survey'] for p in entries.values())}** 篇标记为综述或教程。",
        "来源：arXiv。日期为北京时间归档日；每篇只设一个主分类，其他分类只列交叉索引。综述标签按标题识别。", "",
    ]
    for slug, (name, _, _) in TOPICS.items():
        rows = ordered(entries, slug)
        primary = [(key, p) for key, p in rows if p["primary"] == slug]
        secondary = [(key, p) for key, p in rows if p["primary"] != slug]
        surveys = sum(p["survey"] for _, p in primary)
        topic_path = f"papers/{slug}/{day}.md"
        index.append(f"- [{name}](../{topic_path})：{len(primary)} 篇（综述/教程 {surveys} 篇），另有交叉索引 {len(secondary)} 篇")
        detail = [f"# {name} | {day}", "", f"主分类新增 {len(primary)} 篇，其中综述或教程 {surveys} 篇。", ""]
        if not rows:
            detail.append("本次未检索到符合筛选条件的新条目。")
        for key, p in primary:
            detail += [f'<a id="paper-{key.replace("/", "-")}"></a>', ""]
            authors = p["authors"]
            author_line = "、".join(md(a) for a in authors[:4]) + (" 等" if len(authors) > 4 else "")
            detail += [
                f"- **{'综述/教程' if p['survey'] else '研究论文'}** [{md(p['title'])}](https://arxiv.org/abs/{key})",
                f"  - 关键词：{'；'.join(p['topics'][slug])}。首投日期：{p['published']}（UTC）。",
                f"  - 作者：{author_line or '未提供'}。",
            ]
        if secondary:
            detail += ["", "## 交叉索引", ""]
            for key, p in secondary:
                other = p["primary"]
                anchor = "paper-" + key.replace("/", "-")
                detail.append(f"- [{md(p['title'])}](../{other}/{day}.md#{anchor}) · 主分类：{TOPICS[other][0]}")
        files[topic_path] = "\n".join(detail) + "\n"
    files[f"digest/{day}.md"] = "\n".join(index) + "\n"
    return files


def make_digest(entries, day, repo_url):
    lines = [f"**论文日报｜{day}**", f"arXiv 新增 {len(entries)} 篇（去重），其中综述/教程 {sum(p['survey'] for p in entries.values())} 篇。"]
    groups = {
        slug: [(key, p) for key, p in ordered(entries, slug) if p["primary"] == slug]
        for slug in TOPICS
    }
    choices = {
        slug: [(key, p) for key, p in rows if p["survey"]][:1]
              + [(key, p) for key, p in rows if not p["survey"]][:1]
        for slug, rows in groups.items()
    }
    # One per nonempty category first, then use leftover slots for a complementary pick.
    remaining = 10 - sum(bool(rows) for rows in choices.values())
    for slug, (name, _, _) in TOPICS.items():
        rows = groups[slug]
        lines.append(f"**{name}：{len(rows)} 篇**")
        eligible = choices[slug]
        picks = eligible[:1]
        if len(eligible) > 1 and remaining > 0:
            picks += eligible[1:2]
            remaining -= 1
        for key, p in picks:
            kind = "综述" if p["survey"] else "论文"
            lines.append(f"> {kind}｜[{md(shorten(p['title'], 64))}](https://arxiv.org/abs/{key})")
    if repo_url:
        lines.append(f"[完整分类归档]({repo_url}/blob/HEAD/digest/{day}.md)")
    message = "\n".join(lines)
    # Remove lower-priority samples until the provider's UTF-8 limit is met.
    while len(message.encode("utf-8")) > 4096:
        i = next((j for j in range(len(lines) - 1, -1, -1) if lines[j].startswith("> ")), None)
        if i is None:
            raise ValueError("WeCom message header exceeds 4096 bytes")
        del lines[i]
        message = "\n".join(lines)
    return message


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send_wecom(url, message):
    if not re.fullmatch(r"https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[A-Za-z0-9_-]+", url):
        raise ValueError("invalid WeCom group webhook (check secure Actions secret)")
    body = json.dumps({"msgtype": "markdown", "markdown": {"content": message}}, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with build_opener(NoRedirect()).open(req, timeout=30) as res:
            response = json.loads(res.read(65_536))
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        # urllib error values may contain the secret URL. Never print them.
        raise RuntimeError(f"WeCom delivery not confirmed ({type(exc).__name__})") from None
    if not isinstance(response, dict) or response.get("errcode") != 0:
        code = response.get("errcode") if isinstance(response, dict) else None
        safe_code = code if isinstance(code, int) else "unknown"
        raise RuntimeError(f"WeCom rejected delivery (errcode {safe_code})")


def set_output(name, value):
    if p := os.getenv("GITHUB_OUTPUT"):
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def iter_run(root, now, overlap, fixture=None):
    state = get_state(root)
    lower, upper = collect_bounds(state, now, overlap)
    day = now.date().isoformat()
    original = json.dumps(state, ensure_ascii=False, sort_keys=True)
    papers = parse_feed(fixture.read_bytes())[1] if fixture else Arxiv().collect(lower, upper)
    entries = merge_day(papers, state, now)
    report = archive_files(entries, day)
    report["archive-state.json"] = json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    for name, content in report.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            path.write_text(content, encoding="utf-8")
    set_output("day", day)
    set_output("changed", "true" if original != json.dumps(state, ensure_ascii=False, sort_keys=True) else "false")
    print(f"{day}: {len(entries)} unique papers archived")


def main():
    cli = argparse.ArgumentParser(description="Archive arXiv papers and optionally notify a WeCom group.")
    sub = cli.add_subparsers(dest="task", required=True)
    run = sub.add_parser("archive")
    run.add_argument("--root", type=Path, default=Path("."))
    run.add_argument("--lookback", type=int, default=7)
    run.add_argument("--fixture", type=Path)
    send = sub.add_parser("notify")
    send.add_argument("--root", type=Path, default=Path("."))
    send.add_argument("--day", required=True)
    send.add_argument("--repo-url", default="")
    send.add_argument("--dry-run", action="store_true")
    args = cli.parse_args()
    if args.task == "archive":
        if args.fixture and os.getenv("GITHUB_ACTIONS") == "true":
            raise ValueError("fixture is for local tests only")
        iter_run(args.root, datetime.now(SHANGHAI), args.lookback, args.fixture)
        return
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.day) or not (args.root / "digest" / (args.day + ".md")).is_file():
        raise ValueError("cannot notify: no archive exists for that day")
    if args.repo_url and not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo_url):
        raise ValueError("invalid GitHub repository link")
    entries = {k: p for k, p in get_state(args.root)["seen"].items() if p["day"] == args.day}
    message = make_digest(entries, args.day, args.repo_url)
    if args.dry_run:
        print(message)
    elif url := os.getenv("WECHAT_BOT_WEBHOOK"):
        send_wecom(url, message)
        print("WeCom accepted delivery")
    else:
        print("No WECHAT_BOT_WEBHOOK secret; group notification skipped")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, ET.ParseError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

