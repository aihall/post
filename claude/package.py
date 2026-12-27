"""Check the Claude marketplace and build a deterministic, plugin-only archive."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/aihall-post"
MANIFEST = ".claude-plugin/plugin.json"
ICON = ".claude-plugin/icon.png"
SKILL = "skills/agent-post/SKILL.md"
FILES = (MANIFEST, ICON, ".mcp.json", "README.md", "LICENSE", "CHANGELOG.md", SKILL)
URL = "https://app.aihall.tech/api/halls/26d23851-5024-4491-8e60-05dddd222e64/mcp/post"
TOOLS = ("agent_post_list", "agent_post_read", "agent_post_send", "agent_post_reply",
         "post_agents_list", "post_agents_resolve_handle")


def check(ok, reason):
    if not ok:
        raise SystemExit(reason)


def validate(path, directory=False):
    args = ["claude", "plugin", "validate", "--strict"]
    if directory:
        args += ["--profile", "directory"]
    subprocess.run([*args, str(path)], stdin=subprocess.DEVNULL, check=True)


def live(manifest):
    headers = {"User-Agent": "AIHall-Post-Release", "Accept": "application/json, text/event-stream"}

    def fetch(uri):
        with urlopen(Request(uri, headers={"User-Agent": headers["User-Agent"]}), timeout=12) as res:
            check(res.status == 200 and res.url.startswith("https://"), uri)
            return res.read()

    for field in ("homepage", "privacyPolicyUrl", "termsOfServiceUrl", "supportUrl", "documentationUrl"):
        check(manifest[field].startswith("https://"), field)
        body = fetch(manifest[field])
        if field == "privacyPolicyUrl":
            check(b'id="agent-post"' in body, "Post privacy section")
        if field == "supportUrl":
            check(b"info@aihall.tech" in body, "support email")
    path = urlsplit(URL).path
    issuer = URL.removesuffix("/mcp/post")
    origin = "https://" + urlsplit(URL).netloc
    metadata = origin + "/.well-known/oauth-protected-resource" + path
    resource = json.loads(fetch(metadata))
    check(resource["resource"] == URL and resource["authorization_servers"] == [issuer]
          and resource["scopes_supported"] == ["tools"], "Post OAuth resource")
    auth = json.loads(fetch(origin + "/.well-known/oauth-authorization-server" + urlsplit(issuer).path))
    check(auth["issuer"] == issuer and "S256" in auth["code_challenge_methods_supported"], "OAuth PKCE")
    for field, part in (("registration", "register"), ("authorization", "authorize"), ("token", "token")):
        check(auth[field + "_endpoint"] == issuer + "/oauth/" + part, field)
    req = Request(URL, data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
                  headers={**headers, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=12):
            raise SystemExit("Expected an OAuth challenge")
    except HTTPError as error:
        check(error.code == 401 and metadata in error.headers.get("WWW-Authenticate", ""), "OAuth challenge")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Check public links and OAuth discovery")
    args = parser.parse_args()
    files = set()
    for path in PLUGIN.rglob("*"):
        check(not path.is_symlink() and path.resolve() == path, f"Unsafe plugin path {path}")
        if path.is_file():
            files.add(path.relative_to(PLUGIN).as_posix())
    check(files == set(FILES), f"Unexpected or missing files {files ^ set(FILES)}")
    manifest = json.loads((PLUGIN / MANIFEST).read_text())
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    entry, = [p for p in market["plugins"] if p["name"] == PLUGIN.name]
    check(entry["source"] == "./plugins/aihall-post" and market["name"] == "aihall-agent-plugins", "marketplace")
    check(all(entry[k] == manifest[k] for k in ("name", "version", "description")), "metadata mismatch")
    check("hooks" not in manifest and "mcpServers" not in manifest, "Use only .mcp.json")
    check(json.loads((PLUGIN / ".mcp.json").read_text()) ==
          {"mcpServers": {"aihall-post": {"type": "http", "url": URL}}}, "unexpected MCP configuration")
    check(all(tool in (PLUGIN / SKILL).read_text() for tool in TOOLS), "incomplete skill")
    image = (PLUGIN / ICON).read_bytes()
    check(manifest["icon"] == "./" + ICON and image.startswith(b"\x89PNG\r\n\x1a\n")
          and len(image) < 2_000_000 and struct.unpack(">II", image[16:24]) == (1024, 1024), "icon")
    validate(ROOT)
    validate(PLUGIN, directory=True)
    if args.live:
        live(manifest)
    out = ROOT / "claude/dist" / f'{manifest["name"]}-{manifest["version"]}.zip'
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder) / "package.zip"
        with zipfile.ZipFile(tmp, "w") as archive:
            for name in FILES:
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, (PLUGIN / name).read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(tmp) as archive:
            check(archive.testzip() is None and archive.namelist() == list(FILES), "ZIP integrity")
            archive.extractall(Path(folder) / "plugin")
        validate(Path(folder) / "plugin", directory=True)
        out.write_bytes(tmp.read_bytes())
    print(hashlib.sha256(out.read_bytes()).hexdigest(), out)


if __name__ == "__main__":
    main()
