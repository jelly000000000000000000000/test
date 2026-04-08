from __future__ import annotations

import argparse
import json
import logging
import msvcrt
import os
import re
import smtplib
import ssl
import sys
import time
from copy import deepcopy
from dataclasses import dataclass
from email.message import EmailMessage
from html import unescape
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET


SCRIPT_DIR = Path(__file__).resolve().parent
DOTENV_PATH = SCRIPT_DIR / ".env"
STATE_PATH = SCRIPT_DIR / "repo_watch_state.json"
LOCK_PATH = SCRIPT_DIR / "repo_watch.lock"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}


class SingleInstanceLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle: Any | None = None

    def __enter__(self) -> "SingleInstanceLock":
        self.path.touch(exist_ok=True)
        self.handle = self.path.open("r+", encoding="utf-8")
        try:
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise RuntimeError("监控脚本已经在运行，本次不会重复启动。") from exc

        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(str(os.getpid()))
        self.handle.flush()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if not self.handle:
            return
        try:
            self.handle.seek(0)
            self.handle.truncate()
            self.handle.flush()
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.handle.close()
            self.handle = None


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def read_env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.getenv(name, default)
    if required and not value:
        raise ValueError(f"缺少环境变量: {name}")
    return value or ""


def strip_html(text: str) -> str:
    no_tags = re.sub(r"<[^>]+>", "", text)
    compact = re.sub(r"\s+", " ", unescape(no_tags)).strip()
    return compact


def parse_repo_slug(repo_value: str) -> tuple[str, str]:
    repo_value = repo_value.strip().rstrip("/")
    if repo_value.startswith("https://github.com/"):
        repo_value = repo_value.removeprefix("https://github.com/")
    parts = [part for part in repo_value.split("/") if part]
    if len(parts) != 2:
        raise ValueError("WATCH_REPO 必须是 owner/repo 或完整 GitHub 仓库地址")
    return parts[0], parts[1]


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {
            "initialized": False,
            "repo": {},
            "feeds": {
                "commits": {"last_entry_id": None, "etag": None, "last_modified": None},
                "releases": {"last_entry_id": None, "etag": None, "last_modified": None},
            },
        }
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(path: Path, state: dict[str, Any]) -> None:
    temp_path = path.with_suffix(".tmp")
    temp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_path.replace(path)


def build_headers(github_token: str | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "GitHub-QQ-Mail-Watcher/1.0",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    if extra:
        headers.update(extra)
    return headers


def http_get_text(
    url: str,
    github_token: str | None = None,
    extra_headers: dict[str, str] | None = None,
    allow_404: bool = False,
) -> tuple[int, str, dict[str, str]]:
    request = Request(url, headers=build_headers(github_token, extra_headers))
    try:
        with urlopen(request, timeout=20) as response:
            body = response.read().decode("utf-8")
            return response.status, body, dict(response.headers.items())
    except HTTPError as exc:
        if exc.code == 304:
            return 304, "", dict(exc.headers.items())
        if allow_404 and exc.code == 404:
            return 404, "", dict(exc.headers.items())
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"请求失败 {url} -> HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"网络请求失败 {url}: {exc}") from exc


@dataclass
class FeedEntry:
    entry_id: str
    title: str
    url: str
    updated: str
    author: str
    summary: str
    category: str


@dataclass
class FeedResult:
    status_code: int
    entries: list[FeedEntry]
    etag: str | None
    last_modified: str | None


@dataclass
class AppConfig:
    owner: str
    repo: str
    default_branch: str | None
    recipient_email: str
    sender_email: str
    smtp_auth_code: str
    smtp_host: str
    smtp_port: int
    sender_name: str
    poll_seconds: int
    github_token: str | None

    @property
    def repo_slug(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def repo_url(self) -> str:
        return f"https://github.com/{self.repo_slug}"


def load_config() -> AppConfig:
    load_dotenv(DOTENV_PATH)
    owner, repo = parse_repo_slug(read_env("WATCH_REPO", "Enginex0/TEESimulator-RS"))
    return AppConfig(
        owner=owner,
        repo=repo,
        default_branch=read_env("WATCH_BRANCH") or None,
        recipient_email=read_env("WATCH_RECIPIENT_EMAIL", "2565124475@qq.com"),
        sender_email=read_env("SMTP_SENDER_EMAIL", required=True),
        smtp_auth_code=read_env("SMTP_AUTH_CODE", required=True),
        smtp_host=read_env("SMTP_HOST", "smtp.qq.com"),
        smtp_port=int(read_env("SMTP_PORT", "465")),
        sender_name=read_env("SMTP_SENDER_NAME", "GitHub 更新提醒"),
        poll_seconds=max(30, int(read_env("WATCH_POLL_SECONDS", "60"))),
        github_token=read_env("GITHUB_TOKEN") or None,
    )


def get_repo_metadata(config: AppConfig) -> dict[str, Any]:
    url = f"https://api.github.com/repos/{config.owner}/{config.repo}"
    status_code, body, _ = http_get_text(url, github_token=config.github_token)
    if status_code != 200:
        raise RuntimeError(f"读取仓库信息失败: {config.repo_slug}")
    return json.loads(body)


def parse_atom_entries(xml_text: str, category: str) -> list[FeedEntry]:
    root = ET.fromstring(xml_text)
    entries: list[FeedEntry] = []
    for node in root.findall("atom:entry", ATOM_NS):
        link_node = node.find("atom:link", ATOM_NS)
        content_node = node.find("atom:content", ATOM_NS)
        summary_text = ""
        if content_node is not None and content_node.text:
            summary_text = strip_html(content_node.text)

        entries.append(
            FeedEntry(
                entry_id=(node.findtext("atom:id", default="", namespaces=ATOM_NS) or "").strip(),
                title=(node.findtext("atom:title", default="", namespaces=ATOM_NS) or "").strip(),
                url=link_node.attrib.get("href", "").strip() if link_node is not None else "",
                updated=(node.findtext("atom:updated", default="", namespaces=ATOM_NS) or "").strip(),
                author=(node.findtext("atom:author/atom:name", default="", namespaces=ATOM_NS) or "").strip(),
                summary=summary_text,
                category=category,
            )
        )
    return entries


def fetch_atom_feed(
    url: str,
    category: str,
    github_token: str | None,
    etag: str | None,
    last_modified: str | None,
    allow_404: bool = False,
) -> FeedResult:
    extra_headers: dict[str, str] = {"Accept": "application/atom+xml"}
    if etag:
        extra_headers["If-None-Match"] = etag
    if last_modified:
        extra_headers["If-Modified-Since"] = last_modified

    status_code, body, headers = http_get_text(
        url,
        github_token=github_token,
        extra_headers=extra_headers,
        allow_404=allow_404,
    )
    if status_code == 304:
        return FeedResult(status_code=304, entries=[], etag=etag, last_modified=last_modified)
    if status_code == 404:
        return FeedResult(status_code=404, entries=[], etag=None, last_modified=None)

    return FeedResult(
        status_code=status_code,
        entries=parse_atom_entries(body, category),
        etag=headers.get("ETag"),
        last_modified=headers.get("Last-Modified"),
    )


def pick_new_entries(entries: list[FeedEntry], last_entry_id: str | None) -> list[FeedEntry]:
    if not entries or not last_entry_id:
        return []

    new_entries: list[FeedEntry] = []
    for entry in entries:
        if entry.entry_id == last_entry_id:
            break
        new_entries.append(entry)
    return list(reversed(new_entries))


def build_email_subject(repo_slug: str, entries: list[FeedEntry]) -> str:
    commit_count = sum(1 for entry in entries if entry.category == "commit")
    release_count = sum(1 for entry in entries if entry.category == "release")

    if commit_count and release_count:
        return f"[GitHub更新提醒] {repo_slug} 有 {commit_count} 个新提交，{release_count} 个新Release"
    if commit_count:
        return f"[GitHub更新提醒] {repo_slug} 有 {commit_count} 个新提交"
    return f"[GitHub更新提醒] {repo_slug} 有 {release_count} 个新Release"


def build_email_body(config: AppConfig, entries: list[FeedEntry]) -> str:
    lines = [
        f"监控仓库：{config.repo_slug}",
        f"仓库地址：{config.repo_url}",
        "",
        "检测到以下新内容：",
        "",
    ]

    for index, entry in enumerate(entries, start=1):
        label = "提交" if entry.category == "commit" else "Release"
        lines.extend(
            [
                f"{index}. [{label}] {entry.title or '(无标题)'}",
                f"作者：{entry.author or '未知'}",
                f"时间：{entry.updated or '未知'}",
                f"链接：{entry.url or config.repo_url}",
            ]
        )
        if entry.summary:
            lines.append(f"摘要：{entry.summary}")
        lines.append("")

    lines.extend(
        [
            "这封邮件由本地监控脚本自动发送。",
            "如果你不想再收到提醒，停止这个 Python 脚本即可。",
        ]
    )
    return "\n".join(lines)


def send_email(config: AppConfig, subject: str, body: str) -> None:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = f"{config.sender_name} <{config.sender_email}>"
    message["To"] = config.recipient_email
    message.set_content(body)

    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, context=context, timeout=20) as server:
        server.login(config.sender_email, config.smtp_auth_code)
        server.send_message(message)


def send_test_email(config: AppConfig) -> None:
    now_text = time.strftime("%Y-%m-%d %H:%M:%S")
    subject = f"[GitHub更新提醒] 测试邮件 {now_text}"
    body = (
        "这是一封测试邮件。\n\n"
        f"监控仓库：{config.repo_slug}\n"
        f"收件邮箱：{config.recipient_email}\n"
        "如果你收到了这封邮件，说明 QQ SMTP 配置已经可用。"
    )
    send_email(config, subject, body)


def process_feed(
    feed_name: str,
    feed_result: FeedResult,
    existing_feed_state: dict[str, Any],
    is_initialized: bool,
) -> tuple[list[FeedEntry], dict[str, Any]]:
    next_feed_state = deepcopy(existing_feed_state)
    next_feed_state["etag"] = feed_result.etag
    next_feed_state["last_modified"] = feed_result.last_modified

    if feed_result.status_code in {304, 404} or not feed_result.entries:
        return [], next_feed_state

    latest_entry_id = feed_result.entries[0].entry_id
    previous_entry_id = existing_feed_state.get("last_entry_id")
    notifications = pick_new_entries(feed_result.entries, previous_entry_id) if is_initialized else []
    next_feed_state["last_entry_id"] = latest_entry_id

    logging.info("%s feed 最新条目: %s", feed_name, latest_entry_id)
    return notifications, next_feed_state


def check_updates(config: AppConfig, state: dict[str, Any]) -> tuple[list[FeedEntry], dict[str, Any], str]:
    metadata = get_repo_metadata(config)
    default_branch = config.default_branch or metadata.get("default_branch") or "main"
    repo_url = metadata.get("html_url", config.repo_url)

    commits_feed_url = f"{repo_url}/commits/{default_branch}.atom"
    releases_feed_url = f"{repo_url}/releases.atom"
    next_state = deepcopy(state)
    next_state["repo"] = {"default_branch": default_branch, "repo_url": repo_url}

    commits_result = fetch_atom_feed(
        commits_feed_url,
        "commit",
        config.github_token,
        state["feeds"]["commits"].get("etag"),
        state["feeds"]["commits"].get("last_modified"),
    )
    releases_result = fetch_atom_feed(
        releases_feed_url,
        "release",
        config.github_token,
        state["feeds"]["releases"].get("etag"),
        state["feeds"]["releases"].get("last_modified"),
        allow_404=True,
    )

    commit_notifications, next_commits_state = process_feed(
        "commits",
        commits_result,
        state["feeds"]["commits"],
        state.get("initialized", False),
    )
    release_notifications, next_releases_state = process_feed(
        "releases",
        releases_result,
        state["feeds"]["releases"],
        state.get("initialized", False),
    )

    next_state["feeds"]["commits"] = next_commits_state
    next_state["feeds"]["releases"] = next_releases_state
    next_state["initialized"] = True

    notifications = commit_notifications + release_notifications
    return notifications, next_state, default_branch


def run_once(config: AppConfig, state_path: Path) -> bool:
    state = load_state(state_path)
    notifications, next_state, default_branch = check_updates(config, state)

    if not state.get("initialized", False):
        save_state(state_path, next_state)
        logging.info("首次启动完成，已记录当前状态，默认分支是 %s。首次不会发送提醒。", default_branch)
        return False

    if notifications:
        subject = build_email_subject(config.repo_slug, notifications)
        body = build_email_body(config, notifications)
        send_email(config, subject, body)
        save_state(state_path, next_state)
        logging.info("已发送提醒邮件，共 %s 条更新。", len(notifications))
        return True

    save_state(state_path, next_state)
    logging.info("没有发现新更新。")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="监控 GitHub 仓库更新并发送 QQ 邮件提醒")
    parser.add_argument("--once", action="store_true", help="只检查一次后退出")
    parser.add_argument("--test-email", action="store_true", help="发送一封测试邮件后退出")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        config = load_config()
    except Exception as exc:
        logging.error("%s", exc)
        logging.error("请先复制 .env.example 为 .env，并填入你的 QQ 邮箱和 SMTP 授权码。")
        return 1

    if args.test_email:
        try:
            send_test_email(config)
            logging.info("测试邮件已发送，请检查 %s。", config.recipient_email)
            return 0
        except Exception as exc:
            logging.error("测试邮件发送失败: %s", exc)
            return 1

    try:
        with SingleInstanceLock(LOCK_PATH):
            if args.once:
                run_once(config, STATE_PATH)
                return 0

            logging.info(
                "开始监控 %s，每 %s 秒检查一次，新邮件发送到 %s。",
                config.repo_slug,
                config.poll_seconds,
                config.recipient_email,
            )

            while True:
                try:
                    run_once(config, STATE_PATH)
                except Exception as exc:
                    logging.error("本轮检查失败: %s", exc)
                time.sleep(config.poll_seconds)
    except RuntimeError as exc:
        logging.warning("%s", exc)
        return 0
    except Exception as exc:
        logging.error("检查失败: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
