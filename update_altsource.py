#!/usr/bin/env python3
"""Refresh altsource.json from each upstream GitHub Release.

Only metadata is touched: version, versionDate, downloadURL, size
(and the `versions` array for apps that ship version history).
Descriptions written by hand are never overwritten.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
TOKEN = os.environ.get("GITHUB_TOKEN", "")
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
ROOT = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(ROOT, "altsource.json")
SOURCES = os.path.join(ROOT, "altsource-sources.json")


def api_get(url):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "altsource-updater"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def head_size(url):
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(
                url, method=method, headers={"User-Agent": "altsource-updater"}
            )
            with urllib.request.urlopen(req, timeout=90) as resp:
                if method == "GET":
                    resp.close()
                length = resp.headers.get("Content-Length")
                if length:
                    return int(length), resp.status
        except Exception:
            continue
    return None, None


def version_from_tag(tag):
    if not tag:
        return None
    match = re.search(r"\d+(?:\.\d+)*", tag.lstrip("vV"))
    return match.group(0) if match else None


def pick_asset(release, pattern):
    regex = re.compile(pattern, re.IGNORECASE)
    for asset in release.get("assets", []):
        name = asset.get("name", "")
        if not name.lower().endswith(".ipa"):
            continue
        if regex.match(name):
            return asset
    return None


def newer(published_at, current):
    def parse(value):
        if not value:
            return None
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            stamp = datetime.fromisoformat(text)
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp

    if not published_at:
        return False
    new_stamp = parse(published_at)
    old_stamp = parse(current)
    if new_stamp is None:
        return False
    if old_stamp is None:
        return True
    return new_stamp > old_stamp


def main():
    with open(SOURCE, encoding="utf-8") as f:
        source = json.load(f)
    with open(SOURCES, encoding="utf-8") as f:
        mapping = json.load(f)

    cache = {}
    changed = []

    for app in source.get("apps", []):
        bundle = app.get("bundleIdentifier")
        rule = mapping.get(bundle)
        if not rule:
            print(f"skip {app.get('name')} ({bundle}): no source mapping")
            continue

        repo = rule["repo"]
        if repo not in cache:
            try:
                cache[repo] = api_get(f"{API}/repos/{repo}/releases/latest")
            except urllib.error.HTTPError as exc:
                print(f"warn {repo}: release lookup failed ({exc.code})")
                cache[repo] = None
            except Exception as exc:  # noqa: BLE001
                print(f"warn {repo}: release lookup failed ({exc})")
                cache[repo] = None

        release = cache[repo]
        if not release:
            continue

        published = release.get("published_at")
        asset = pick_asset(release, rule.get("asset", r".*\.ipa$"))
        if not asset:
            print(f"warn {app.get('name')}: no IPA asset matched in {repo} {release.get('tag_name')}")
            continue

        mode = rule.get("mode", "flat")

        if mode == "versions":
            versions = app.setdefault("versions", [])
            newest = versions[0] if versions else None
            if newest and not newer(published, newest.get("date")):
                print(f"ok   {app.get('name')}: {newest.get('version')} is current")
                continue
            size, status = head_size(asset["browser_download_url"])
            if size is not None and size != asset.get("size"):
                print(f"warn {app.get('name')}: size mismatch {size} vs {asset.get('size')}, skipped")
                continue
            if status != 200:
                print(f"warn {app.get('name')}: HEAD {status}, skipped")
                continue
            entry = {
                "version": version_from_tag(release.get("tag_name")),
                "buildVersion": (release.get("tag_name") or "").lstrip("vV"),
                "date": (published or "")[:10],
                "size": asset["size"],
                "downloadURL": asset["browser_download_url"],
                "minOSVersion": app.get("minOSVersion", "15.0"),
            }
            if versions and versions[0].get("version") == entry["version"]:
                print(f"ok   {app.get('name')}: {entry['version']} already listed")
                continue
            versions.insert(0, entry)
            changed.append(f"{app.get('name')}: +{entry['version']}")
            print(f"new  {app.get('name')}: {entry['version']} ({entry['date']})")
            continue

        if not newer(published, app.get("versionDate")):
            print(f"ok   {app.get('name')}: {app.get('version')} is current")
            continue

        version = version_from_tag(release.get("tag_name")) or app.get("version")
        size, status = head_size(asset["browser_download_url"])
        if status != 200 or size != asset.get("size"):
            print(
                f"warn {app.get('name')}: new asset failed verification "
                f"(status={status}, size={size}, expected={asset.get('size')}), skipped"
            )
            continue

        app["version"] = version
        app["versionDate"] = published
        app["downloadURL"] = asset["browser_download_url"]
        app["size"] = asset["size"]
        changed.append(f"{app.get('name')}: {version}")
        print(f"new  {app.get('name')}: {version} ({published})")

    if not changed:
        print("no updates")
        return 0

    if DRY_RUN:
        print(f"dry run, {len(changed)} change(s) not written")
        return 0

    with open(SOURCE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(source, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"updated {len(changed)} app(s): " + ", ".join(changed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
