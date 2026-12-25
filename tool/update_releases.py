import json
import urllib.request
import urllib.error
import sys
import os

# GitHub Actions 中自动使用当前仓库，本地运行时默认使用维护分支仓库。
REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "liuchuancong/pure_live")
UPSTREAM_REPOSITORY = "liuchuancong/pure_live"
OUTPUT_FILE = "assets/releases.json"
PAGE_SIZE = 100

def format_size(size):
    return f"{round(size / 1024 / 1024, 2)}mb"

def clean_name(name):
    return (
        name.replace("app-", "")
        .replace(".apk", "")
        .replace("-release", "")
    )

def _is_rate_limit_error(error):
    headers = getattr(error, "headers", None)
    if headers is None:
        return False
    remaining = headers.get("X-RateLimit-Remaining")
    if remaining is not None and str(remaining).strip() == "0":
        return True
    return headers.get("Retry-After") is not None


def _request_json(url, *, use_token):
    headers = {
        "User-Agent": "PureLive-Release-Updater",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")) if use_token else None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    print(f"正在尝试连接服务器: {url}")
    with urllib.request.urlopen(req, timeout=30) as response:
        # 1. 检查 HTTP 状态码
        if response.status != 200:
            print(f"❌ 错误：服务器响应状态码为 {response.status}", file=sys.stderr)
            sys.exit(1)

        raw_data = response.read()

        # 2. 检查返回内容是否为空
        if not raw_data:
            print("❌ 错误：网络请求成功，但返回的内容为空（0字节）", file=sys.stderr)
            sys.exit(1)

        print("解析 JSON 数据中...")
        return json.loads(raw_data.decode("utf-8"))


def fetch_data(url, *, allow_empty=False, allow_anonymous_fallback=False):
    """获取网络数据并进行严格的前置检查"""
    has_token = bool(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
    try:
        try:
            data = _request_json(url, use_token=has_token)
        except urllib.error.HTTPError as e:
            if (
                allow_anonymous_fallback
                and has_token
                and e.code in (401, 403, 404)
                and not _is_rate_limit_error(e)
            ):
                print(
                    f"⚠️ 认证令牌访问 {url} 返回 HTTP {e.code}，改用匿名请求重试公开仓库...",
                    file=sys.stderr,
                )
                e.close()
                data = _request_json(url, use_token=False)
            else:
                raise

        # 3. 验证数据结构是否符合预期
        if not data and not allow_empty:
            print("❌ 错误：获取到的 JSON 数据内容为空列表或空字典", file=sys.stderr)
            sys.exit(1)

        print("网络数据校验通过，成功获取到发布历史。")
        return data

    except urllib.error.HTTPError as e:
        print(f"❌ HTTP 错误：[{e.code}] {e.reason}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"❌ 网络连接失败（可能超时或域名无法解析）: {e.reason}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError:
        print("❌ 错误：成功获取到内容，但内容不是合法的 JSON 格式", file=sys.stderr)
        sys.exit(1)
    except SystemExit:
        raise
    except Exception as e:
        print(f"❌ 未知错误: {str(e)}", file=sys.stderr)
        sys.exit(1)


def fetch_all_releases(repository, *, allow_empty=False, allow_anonymous_fallback=False):
    """Fetch every release page instead of silently dropping old versions."""
    releases = []
    page = 1
    while True:
        url = (
            f"https://api.github.com/repos/{repository}/releases"
            f"?per_page={PAGE_SIZE}&page={page}"
        )
        batch = fetch_data(
            url,
            allow_empty=allow_empty or page > 1,
            allow_anonymous_fallback=allow_anonymous_fallback,
        )
        if not isinstance(batch, list):
            print("❌ 错误：发布历史接口返回了非列表数据", file=sys.stderr)
            sys.exit(1)
        releases.extend(release for release in batch if not release.get("draft"))
        if len(batch) < PAGE_SIZE:
            break
        page += 1
    return releases

def main():
    # 核心修改：网络获取与严格校验。
    # 维护分支尚无自有 Release 时允许为空，继续合并上游发布历史。
    has_upstream = REPOSITORY != UPSTREAM_REPOSITORY
    data = fetch_all_releases(REPOSITORY, allow_empty=has_upstream)

    # 维护分支保留上游旧版本记录；同名标签优先使用当前仓库的 Release。
    if has_upstream:
        if not data:
            print(
                f"当前仓库 {REPOSITORY} 暂无已发布版本，使用上游仓库 {UPSTREAM_REPOSITORY} 的发布历史。"
            )
        upstream_data = fetch_all_releases(
            UPSTREAM_REPOSITORY,
            allow_anonymous_fallback=True,
        )
        current_tags = {release.get("tag_name") for release in data if release.get("tag_name")}
        data.extend(
            release
            for release in upstream_data
            if release.get("tag_name") not in current_tags
        )
        data.sort(key=lambda release: release.get("published_at") or "", reverse=True)

    if isinstance(data, dict):
        data = [data]

    if not data:
        print("❌ 错误：未获取到任何已发布版本数据", file=sys.stderr)
        sys.exit(1)

    result = []
    for release in data:
        author = release.get("author") or {}
        item = {
            "version": (release.get("tag_name") or "").replace("v", ""),
            "title": release.get("name"),
            "date": (release.get("published_at") or "")[:10],
            "github": release.get("html_url"),
            "author": {
                "name": author.get("login"),
                "avatar": author.get("avatar_url"),
                "profile": author.get("html_url")
            },
            "changelog": (release.get("body") or "").strip(),
            "files": []
        }

        for asset in release.get("assets") or []:
            item["files"].append({
                "name": clean_name(asset.get("name") or ""),
                "size": format_size(asset.get("size") or 0),
                "downloads": asset.get("download_count", 0),
                "url": asset.get("browser_download_url")
            })
        result.append(item)

    # 自动创建 assets 文件夹
    output_dir = os.path.dirname(OUTPUT_FILE)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print("生成完成:", OUTPUT_FILE)

if __name__ == "__main__":
    main()
