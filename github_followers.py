#!/usr/bin/env python3
"""Track GitHub follower changes and see who doesn't follow you back."""

import argparse
import json
import os
import re
import shlex
import sqlite3
import ssl
import sys
from contextlib import closing
from datetime import datetime, timezone
from errno import EADDRINUSE
from getpass import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


API = "https://api.github.com"
ENV_FILE = Path(__file__).resolve().with_name(".env")
UI_DIRECTORY = Path(__file__).resolve().with_name("follower_ui")
UI_ADDRESS = ("127.0.0.1", 8765)
PROGRESS_CONTENT_TYPE = "application/x-ndjson"
SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
    id INTEGER PRIMARY KEY,
    login TEXT NOT NULL,
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS follower (
    id INTEGER PRIMARY KEY,
    login TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS follower_loss (
    follower_id INTEGER NOT NULL,
    login TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    seen_again_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS open_follower_loss
ON follower_loss (follower_id) WHERE seen_again_at IS NULL;
"""


class TrackerError(Exception):
    pass


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def account(payload):
    if isinstance(payload, dict):
        ident, login = payload.get("id"), payload.get("login")
        if type(ident) is int and ident > 0 and isinstance(login, str) and login.strip():
            return ident, login
    raise TrackerError("GitHub returned an invalid account record.")


class GitHub:
    def __init__(self, token=None):
        tls = ssl.create_default_context()
        system_certificates = Path("/etc/ssl/cert.pem")
        if sys.platform == "darwin" and not tls.get_ca_certs() and system_certificates.is_file():
            tls.load_verify_locations(cafile=str(system_certificates))
        self.opener = build_opener(NoRedirects(), HTTPSHandler(context=tls))
        self.headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "github-follower-tracker",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def request(self, url, method="GET"):
        if urlsplit(url)[:2] != ("https", "api.github.com"):
            raise TrackerError("GitHub returned a pagination link outside its API.")
        write_request = method in ("PUT", "DELETE")
        request = Request(url, data=b"" if method == "PUT" else None, headers=self.headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                if write_request and response.status == 204:
                    return None, response.headers
                if method == "GET" and response.status == 200:
                    return json.load(response), response.headers
                raise TrackerError(f"GitHub returned unexpected HTTP {response.status}.")
        except HTTPError as error:
            code = error.code
            limited = error.headers.get("X-RateLimit-Remaining") == "0" or code == 429
            limited = limited or bool(error.headers.get("Retry-After"))
            error.close()
            if limited:
                raise TrackerError("GitHub rate limit reached. Try again later.") from error
            if code == 401:
                raise TrackerError("GitHub rejected the token. Check that it is valid.") from error
            if code == 403:
                permission = "write" if write_request else "read"
                raise TrackerError(
                    f"GitHub denied access. Check the token's Followers permission ({permission})."
                ) from error
            raise TrackerError(f"GitHub returned HTTP {code} for {method} {request.selector}.") from error
        except (URLError, TimeoutError) as error:
            raise TrackerError(f"Could not reach GitHub: {error}") from error
        except ValueError as error:
            raise TrackerError("GitHub returned an unreadable response.") from error

    def profile(self):
        payload, _ = self.request(f"{API}/user")
        return account(payload)

    def accounts(self, path):
        return dict(account(item) for item in self.account_records(path))

    def account_records(self, path):
        url = f"{API}{path}?per_page=100"
        visited = set()
        while url:
            if url in visited:
                raise TrackerError("GitHub returned a repeating pagination link.")
            visited.add(url)
            payload, headers = self.request(url)
            if not isinstance(payload, list):
                raise TrackerError("GitHub returned an invalid list of accounts.")
            yield from payload
            next_page = re.search(r'<([^>]+)>\s*;\s*rel="next"', headers.get("Link", ""))
            url = next_page[1] if next_page else None

    def unfollow(self, login):
        self.request(f"{API}/user/following/{quote(login, safe='')}", method="DELETE")

    def follow(self, login):
        self.request(f"{API}/user/following/{quote(login, safe='')}", method="PUT")


def token_from_env_file():
    try:
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return ""
    except UnicodeError as error:
        raise TrackerError(f"Save {ENV_FILE} as a UTF-8 text file.") from error

    token = ""
    for line_number, line in enumerate(lines, start=1):
        key, separator, value = line.partition("=")
        if not separator or key.strip().removeprefix("export ").strip() != "GITHUB_TOKEN":
            continue
        try:
            fields = shlex.split(value, comments=True)
        except ValueError as error:
            raise TrackerError(f"Invalid GITHUB_TOKEN entry in {ENV_FILE} at line {line_number}.") from error
        if len(fields) > 1:
            raise TrackerError(f"Invalid GITHUB_TOKEN entry in {ENV_FILE} at line {line_number}.")
        token = fields[0].strip() if fields else ""
    return token


def authorized_client():
    token = os.environ.get("GITHUB_TOKEN", "").strip() or token_from_env_file()
    if not token and sys.stdin.isatty():
        token = getpass("GitHub token (input hidden): ").strip()
    if not token:
        raise TrackerError(f"Set GITHUB_TOKEN in {ENV_FILE} or run the command in a terminal to enter it.")
    return GitHub(token)


def open_database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    return closing(sqlite3.connect(path, timeout=30))


def saved_profile(db, account_id=None):
    profile = db.execute("SELECT id, login, checked_at FROM profile").fetchone()
    if account_id is not None and profile and profile[0] != account_id:
        raise TrackerError(f"This database belongs to @{profile[1]}. Use --db for another account.")
    return profile


def check(client, path):
    account_id, login = client.profile()
    with open_database(path) as db:
        db.executescript(SCHEMA)
        # Serialize checks so a slower, older response cannot replace a newer snapshot.
        with db:
            db.execute("BEGIN IMMEDIATE")
            profile = saved_profile(db, account_id)
            previous = dict(db.execute("SELECT id, login FROM follower"))
            current = client.accounts("/user/followers")
            checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            following = client.accounts("/user/following")
            lost = sorted(previous.keys() - current.keys(), key=lambda key: previous[key].lower())
            if profile:
                db.executemany(
                    "INSERT INTO follower_loss VALUES (?, ?, ?, ?, NULL)",
                    ((key, previous[key], profile[2], checked_at) for key in lost),
                )
                db.executemany(
                    """UPDATE follower_loss SET seen_again_at = ?
                       WHERE follower_id = ? AND seen_again_at IS NULL""",
                    ((checked_at, key) for key in current.keys() - previous.keys()),
                )
                db.execute("UPDATE profile SET login = ?, checked_at = ?", (login, checked_at))
            else:
                db.execute("INSERT INTO profile VALUES (?, ?, ?)", (account_id, login, checked_at))
            db.execute("DELETE FROM follower")
            db.executemany("INSERT INTO follower VALUES (?, ?)", current.items())

    if not profile:
        print(f"Saved the first check for @{login}: {len(current)} followers at {checked_at}.")
    else:
        print(f"@{login}: {len(current)} followers, {len(lost)} newly missing at {checked_at}.")
        if lost:
            print(f"Last seen at {profile[2]}:")
            for key in lost:
                print(f"  @{previous[key]}")
    print_non_mutual(login, following, current)


def history(path):
    if not path.is_file():
        print("Run check to start tracking followers.")
        return
    with open_database(path) as db:
        profile = saved_profile(db)
        if not profile:
            print("Run check to start tracking followers.")
            return
        rows = db.execute(
            """SELECT login, last_seen, detected_at, seen_again_at FROM follower_loss
               ORDER BY detected_at DESC, login COLLATE NOCASE"""
        ).fetchall()
    print(f"Follower history for @{profile[1]} (last checked {profile[2]}).")
    if not rows:
        print("No missing followers recorded.")
        return
    width = max(len("Account"), max(len(row[0]) + 1 for row in rows))
    print(f"{'Account':{width}}  {'Last seen (UTC)':25}  {'First missing (UTC)':25}  Seen again (UTC)")
    for login, last_seen, detected_at, seen_again in rows:
        print(f"{('@' + login):{width}}  {last_seen:25}  {detected_at:25}  {seen_again or '—'}")


def non_mutual(client, owner=None):
    if owner:
        path = f"/users/{quote(owner, safe='')}"
        login = owner
    else:
        path = "/user"
        _, login = client.profile()
    following = client.accounts(f"{path}/following")
    followers = client.accounts(f"{path}/followers")
    if owner and not (following or followers):
        print("GitHub returned empty public lists. For a private profile, run non-mutual without --user.")
        return
    print_non_mutual(login, following, followers)


def print_non_mutual(login, following, followers):
    candidates = sorted((following[key] for key in following.keys() - followers.keys()), key=str.lower)
    print(f"@{login} follows {len(candidates)} accounts that do not follow back:")
    for candidate in candidates:
        print(f"  @{candidate}")


def verified_profile(client, path):
    account_id, login = client.profile()
    if path.is_file():
        with open_database(path) as db:
            saved_profile(db, account_id)
    return login


def unfollow(client, path, target):
    login = verified_profile(client, path)
    following = client.accounts("/user/following")
    selected = next((key for key, name in following.items() if name.lower() == target.lower()), None)
    if selected is None:
        print(f"@{target} is already absent from @{login}'s following list.")
        return
    canonical_login = following[selected]
    if selected in client.accounts("/user/followers"):
        raise TrackerError(f"@{canonical_login} currently follows @{login}.")
    client.unfollow(canonical_login)
    print(f"@{login} unfollowed @{canonical_login}.")


def account_profiles(client, endpoint):
    profiles = {}
    for item in client.account_records(endpoint):
        ident, name = account(item)
        avatar = item.get("avatar_url")
        ident = str(ident)
        profiles[ident] = {
            "id": ident,
            "login": name,
            "avatar": avatar if isinstance(avatar, str) else "",
        }
    return profiles


def unmatched_profiles(profiles, others):
    candidates = (profiles[ident] for ident in profiles.keys() - others.keys())
    return {item["id"]: item for item in sorted(candidates, key=lambda item: item["login"].lower())}


def review_accounts(client, path):
    login = verified_profile(client, path)
    following = account_profiles(client, "/user/following")
    followers = account_profiles(client, "/user/followers")
    return login, {
        "unfollow": unmatched_profiles(following, followers),
        "follow": unmatched_profiles(followers, following),
    }


def review_payload(login, sections):
    return {"login": login, "sections": {action: list(accounts.values()) for action, accounts in sections.items()}}


def update_selection(client, path, action, selected, report_removal=None):
    login, sections = review_accounts(client, path)
    candidates = sections[action]
    change = client.follow if action == "follow" else client.unfollow
    skipped = [ident for ident in selected if ident not in candidates]
    removed = []
    failure = None
    for ident in selected:
        if ident not in candidates:
            continue
        name = candidates[ident]["login"]
        if removed:
            sleep(1)
        try:
            change(name)
        except TrackerError as error:
            failure = {"login": name, "message": str(error)}
            break
        removed.append(ident)
        del candidates[ident]
        if report_removal is not None:
            report_removal({"removed_id": ident})
    return {
        **review_payload(login, sections),
        "removed": removed,
        "skipped": skipped,
        "failure": failure,
    }


class FollowerUIHandler(BaseHTTPRequestHandler):
    assets = {
        "/": ("index.html", "text/html"),
        "/styles.css": ("styles.css", "text/css"),
        "/app.js": ("app.js", "text/javascript"),
    }

    def reply_headers(self, content_type, status=200, size=None):
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        if size is None:
            self.send_header("Connection", "close")
        else:
            self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src https://*.githubusercontent.com https://github.com; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()

    def reply(self, body, content_type, status=200):
        self.reply_headers(content_type, status, len(body))
        self.wfile.write(body)

    def reply_json(self, payload, status=200):
        self.reply(json.dumps(payload).encode("utf-8"), "application/json", status)

    def write_progress(self, payload):
        if self.progress_connected:
            try:
                self.wfile.write((json.dumps(payload) + "\n").encode("utf-8"))
                self.wfile.flush()
            except OSError:
                self.progress_connected = False

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            self.reply_json({"error": "Open the local address printed in the terminal."}, 403)
            return
        if self.path in self.assets:
            filename, content_type = self.assets[self.path]
            self.reply((UI_DIRECTORY / filename).read_bytes(), content_type)
        elif self.path == "/api/accounts":
            try:
                with self.server.lock:
                    login, sections = review_accounts(self.server.client, self.server.db_path)
            except (TrackerError, sqlite3.Error) as error:
                self.reply_json({"error": str(error)}, 502)
            else:
                self.reply_json(review_payload(login, sections))
        else:
            self.reply_json({"error": "Page not found."}, 404)

    def do_POST(self):
        if self.headers.get("Host") != self.server.host or self.headers.get("Origin") != self.server.origin:
            self.reply_json({"error": "Submit changes from the local interface."}, 403)
            return
        if self.path not in ("/api/follow", "/api/unfollow"):
            self.reply_json({"error": "Page not found."}, 404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 256 * 1024 or self.headers.get_content_type() != "application/json":
                raise ValueError
            selected = json.loads(self.rfile.read(size))
            if not isinstance(selected, list) or not selected or not all(
                isinstance(ident, str) and re.fullmatch(r"[1-9][0-9]{0,19}", ident) for ident in selected
            ):
                raise ValueError
        except (ValueError, TimeoutError, RecursionError):
            self.reply_json({"error": "Select at least one valid account."}, 400)
            return
        streaming = self.headers.get("Accept") == PROGRESS_CONTENT_TYPE
        if streaming:
            self.progress_connected = True
            self.reply_headers(PROGRESS_CONTENT_TYPE)
        status = 200
        try:
            with self.server.lock:
                action = self.path.rsplit("/", 1)[-1]
                result = update_selection(
                    self.server.client, self.server.db_path, action, dict.fromkeys(selected),
                    self.write_progress if streaming else None,
                )
        except (TrackerError, sqlite3.Error) as error:
            result = {"error": str(error)}
            status = 502
        if streaming:
            self.write_progress(result)
        else:
            self.reply_json(result, status)


class FollowerUIServer(ThreadingHTTPServer):
    allow_reuse_port = False

    def __init__(self, client, db_path):
        host, port = UI_ADDRESS
        self.host = f"{host}:{port}"
        self.origin = f"http://{self.host}"
        try:
            super().__init__(UI_ADDRESS, FollowerUIHandler)
        except OSError as error:
            if error.errno == EADDRINUSE:
                raise TrackerError(f"{self.origin} is already in use.") from error
            raise
        self.client = client
        self.db_path = db_path
        self.lock = Lock()

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address


def serve_ui(client, path):
    with FollowerUIServer(client, path) as server:
        print(f"Open {server.origin} in your browser. Press Ctrl+C to stop.", flush=True)
        server.serve_forever()


def username(value):
    value = value.removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\[bot\])?", value):
        raise argparse.ArgumentTypeError("enter a GitHub username, such as octocat")
    return value


def main(argv=None):
    data_dir = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    default_db = data_dir / "github-follower-tracker" / "followers.sqlite3"
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Copy .env.example to .env beside this script and set GITHUB_TOKEN, "
            "or enter your token when prompted. "
            "A GitHub fine-grained "
            "token needs the account permission Followers: Read for checks or Read and write "
            "for following and unfollowing. The first check establishes the baseline. Repeat checks to narrow "
            "the detection window. History is based on observed follower lists."
        ),
    )
    parser.add_argument("--db", type=Path, default=default_db, help=f"history database (default: {default_db})")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="record follower changes and show who doesn't follow you back")
    commands.add_parser("history", help="show when missing followers were last seen and first detected")
    commands.add_parser("ui", help="review, follow, and unfollow accounts in a local browser interface")
    compare = commands.add_parser("non-mutual", help="show the accounts you follow that do not follow back")
    compare.add_argument("--user", type=username, help="compare a public profile without a token")
    remove = commands.add_parser("unfollow", help="unfollow one account that does not currently follow you")
    remove.add_argument("username", type=username)
    args = parser.parse_args(argv)
    path = args.db.expanduser()
    try:
        if args.command == "history":
            history(path)
        elif args.command == "non-mutual" and args.user:
            non_mutual(GitHub(), args.user)
        else:
            client = authorized_client()
            if args.command == "check":
                check(client, path)
            elif args.command == "non-mutual":
                non_mutual(client)
            elif args.command == "ui":
                serve_ui(client, path)
            else:
                unfollow(client, path, args.username)
    except (TrackerError, EOFError, OSError, sqlite3.Error) as error:
        print(f"Error: {error or 'No input received.'}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
