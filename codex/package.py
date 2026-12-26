"""Reproducible Codex package and optional read-only release checks."""
import argparse
import json
import struct
import tomllib
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
PLUGIN = ROOT / "plugin"
MANIFEST = ".codex-plugin/plugin.json"
SKILL = "skills/agent-post/SKILL.md"
FILES = (MANIFEST, ".mcp.json", SKILL, "assets/aihall.png", "LICENSE")


def check(ok, message):
    if not ok:
        raise SystemExit(message)


def verify_live(meta, entry):
    failures = []
    url = entry["url"]
    auth = entry["extensions"]["com.openai"]["auth"]
    parts = urlsplit(url)
    origin = "https://" + parts.netloc
    metadata = origin + "/.well-known/oauth-protected-resource" + parts.path
    issuer = url.removesuffix("/mcp/post")
    discovery = origin + "/.well-known/oauth-authorization-server" + urlsplit(issuer).path
    for target in [meta[k] for k in ("websiteURL", "supportURL", "privacyPolicyURL", "termsOfServiceURL")] + [metadata, discovery]:
        try:
            with urlopen(Request(target, headers={"User-Agent": "AIHall-Agent-Post/0.2.0"}), timeout=12) as response:
                body = response.read()
                ok = response.status == 200 and response.url.startswith("https://")
                if target == metadata:
                    data = json.loads(body)
                    ok &= data["resource"] == url and data["authorization_servers"] == [issuer]
                    ok &= set(data["scopes_supported"]) == set(auth["baseScopes"])
                elif target == discovery:
                    data = json.loads(body)
                    ok &= data["issuer"] == issuer and "S256" in data["code_challenge_methods_supported"]
                    for key in ("authorization", "registration", "token"):
                        ok &= data[key + "_endpoint"] == auth[key + "Url"]
                elif target == meta["privacyPolicyURL"]:
                    ok &= b'id="agent-post"' in body
                elif target == meta["supportURL"]:
                    ok &= b"info@aihall.tech" in body
                if not ok:
                    failures.append(target)
        except (OSError, KeyError, ValueError, TypeError):
            failures.append(target)
    request = Request(url, data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
                      headers={"User-Agent": "AIHall-Agent-Post/0.2.0", "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    try:
        with urlopen(request, timeout=12):
            failures.append("Expected OAuth challenge on " + url)
    except HTTPError as exc:
        if exc.code != 401 or metadata not in exc.headers.get("WWW-Authenticate", ""):
            failures.append(f"Expected OAuth challenge on {url}, got {exc.code}")
    except OSError:
        failures.append(url)
    check(not failures, "Release blocked. Check deployment of\n" + "\n".join(failures))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    for name in FILES:
        path = PLUGIN / name
        check(path.is_file() and path.resolve() == path, name)
    manifest = json.loads((PLUGIN / MANIFEST).read_text())
    meta = manifest["interface"]
    for key in ("displayName", "shortDescription"):
        check(0 < len(meta[key]) <= 30, key)
    for key in ("websiteURL", "supportURL", "privacyPolicyURL", "termsOfServiceURL"):
        check(meta[key].startswith("https://aihall.tech"), key)
    for key in ("composerIcon", "logo"):
        check(meta[key] == "./assets/aihall.png", key)
        image = (PLUGIN / meta[key]).read_bytes()
        width, height = struct.unpack(">II", image[16:24])
        check(image[:8] == b"\x89PNG\r\n\x1a\n" and width == height and 48 <= width <= 4096
              and len(image) <= 5 * 1024 * 1024, key)
    check(manifest["skills"] == "./skills/" and manifest["mcpServers"] == "./.mcp.json", "manifest paths")
    check((PLUGIN / SKILL).read_text().split("---\n", 2)[2].strip() == (ROOT / "AGENTS.md").read_text().strip(),
          "Review skill and AGENTS.md together")
    cases = manifest["extensions"]["com.openai"]["review"]["test_cases"]
    check(len(cases["positive"]) == 5 and len(cases["negative"]) == 3, "review counts")
    for case in cases["positive"] + cases["negative"]:
        check(all(case.get(k) for k in ("description", "prompt", "expected_behavior")), "review case")
    servers = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]
    check(list(servers) == ["aihall_post"], "expected a single server")
    entry = servers["aihall_post"]
    auth = entry["extensions"]["com.openai"]["auth"]
    config = tomllib.loads((ROOT / "codex-mcp.toml").read_text())["mcp_servers"]["aihall_post"]
    check(config["url"] == entry["url"] == auth["resource"] and entry["url"].endswith("/mcp/post"), "audience")
    check(auth["baseScopes"] == config["scopes"] == ["tools"] and auth["type"] == "oauth", "scopes")
    check(auth["client"] == {"mode": "dcr"} and set(entry) == {"url", "extensions"}, "DCR")
    for key, suffix in (("authorization", "authorize"), ("registration", "register"), ("token", "token")):
        check(auth[key + "Url"] == entry["url"].removesuffix("/mcp/post") + "/oauth/" + suffix, key)
    if args.live:
        verify_live(meta, entry)
    out = ROOT / "dist" / f'{manifest["name"]}-{manifest["version"]}.zip'
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w") as archive:
        for name in FILES:
            item = zipfile.ZipInfo(name)
            item.external_attr = 0o100644 << 16
            archive.writestr(item, (PLUGIN / name).read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(out) as archive:
        check(archive.testzip() is None and archive.namelist() == list(FILES), "ZIP check")
    print(out)


if __name__ == "__main__":
    main()
