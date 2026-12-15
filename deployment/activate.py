#!/usr/bin/python3 -I
"""Restricted SSH receiver for the existing DrawIOAgent Compose + Nginx host."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile

STATE = Path("/var/lib/drawio-cd")
APP = Path("/www/wwwroot/drawio-agent")
WEB = Path("/www/wwwroot/drawio-web")
LIMITS = {"SHA256SUMS": 1024, "release.json": 16384,
          "drawio-agent.tar.gz": 1024**3, "drawio-web.zip": 64 * 1024**2}
VERSION = re.compile(r"git-([0-9a-f]{40})-([0-9]+)-([0-9]+)")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def log(message):
    print(message, file=sys.stderr, flush=True)


def docker(*args):
    # Do not forward Docker output containing resolved Compose settings to Actions.
    result = subprocess.run(["docker", *args], cwd=APP, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=180)
    require(result.returncode == 0, "Docker failed during " + args[0])
    return result.stdout.decode().strip()


def atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        if path.exists():
            st = path.stat()
            os.fchown(tmp.fileno(), st.st_uid, st.st_gid)
            mode = st.st_mode & 0o777
        os.fchmod(tmp.fileno(), mode)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def receive(stream, folder):
    seen = set()
    sums = {}
    with tarfile.open(fileobj=stream, mode="r|", bufsize=1024 * 1024) as archive:
        for entry in archive:
            name = entry.name
            require(name in LIMITS and name not in seen and entry.isfile()
                    and 0 < entry.size <= LIMITS[name], "Unexpected release archive entry")
            seen.add(name)
            sha = hashlib.sha256()
            with archive.extractfile(entry) as src, (folder / name).open("xb") as dst:
                for block in iter(lambda: src.read(1024 * 1024), b""):
                    dst.write(block)
                    sha.update(block)
            sums[name] = sha.hexdigest()
    require(seen == set(LIMITS), "Incomplete release")
    expected = "".join(f"{sums[name]}  {name}\n" for name in
                       ("drawio-agent.tar.gz", "drawio-web.zip", "release.json"))
    require((folder / "SHA256SUMS").read_bytes() == expected.encode(), "Checksum mismatch")
    meta = json.loads((folder / "release.json").read_bytes())
    match = VERSION.fullmatch(meta["version"])
    require(match and match[1] == meta["commit"], "Invalid version")
    return meta


def validate_image(path, tag):
    # Only a single DrawIOAgent tag may be imported. Never replace another service's tag.
    found = set()
    with tarfile.open(path, "r|gz", bufsize=1024 * 1024) as image:
        for entry in image:
            if entry.name in ("manifest.json", "index.json"):
                require(entry.name not in found and entry.size < 1024 * 1024, "Bad image metadata")
                found.add(entry.name)
                data = json.load(image.extractfile(entry))
                if entry.name == "manifest.json":
                    require(len(data) == 1 and data[0]["RepoTags"] == [tag], "Wrong image tag")
                else:
                    manifest, = data["manifests"]
                    labels = manifest["annotations"]
                    require(labels["io.containerd.image.name"] == "docker.io/library/" + tag and
                            labels["org.opencontainers.image.ref.name"] == tag.split(":")[1],
                            "Wrong OCI image tag")
            elif entry.name == "repositories":
                raise RuntimeError("Legacy Docker archives are not accepted")
    require("manifest.json" in found, "No image manifest")


def web_files(path):
    with zipfile.ZipFile(path) as z:
        require(sum(entry.file_size for entry in z.infolist()) <= 128 * 1024**2,
                "Web bundle too large")
        files = {}
        for entry in z.infolist():
            name = entry.filename
            require(name not in files and (name == "index.html" or
                    re.fullmatch(r"assets/[\w.-]+\.(js|css|webp|png|svg|woff2?)", name)),
                    "Invalid web asset")
            files[name] = z.read(entry)
    refs = re.findall(r'(?:src|href)="/(assets/[^"]+)"', files["index.html"].decode())
    require(refs and all(ref in files and files[ref] for ref in refs), "Web assets missing")
    return files


def replace_image(content, old, new):
    # Keep the production Spring config, group-buy-market tag and all other settings intact.
    pattern = re.compile(r"(?m)(^  drawio-agent:[ \t]*\r?\n(?:^    [^\n]*\n)*?^    image: +)"
                         + re.escape(old) + r"(?=[ \t]*\r?$)")
    updated, count = pattern.subn(lambda m: m[1] + new, content.decode())
    require(count == 1, "Expected exactly one matching DrawIOAgent image in the override")
    return updated.encode()


def get(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with opener.open(request, timeout=4) as response:
        require(response.status == 200, "HTTP health check failed")
        return response.read(4 * 1024**2)


def wait_ready(tag, port, index=None, timeout=120):
    deadline = time.monotonic() + timeout
    while True:
        try:
            running = docker("inspect", "-f", "{{.State.Running}} {{.Config.Image}}", "drawio-agent")
            require(running == "true " + tag, "Unexpected running image")
            for path in ("query_ai_agent_config_list", "credit/query_credit_account/drawio-web-user"):
                body = json.loads(get(f"http://127.0.0.1:{port}/api/v1/{path}"))
                require(body.get("code") == "0000", "Business API not ready")
                if path.startswith("query_ai"):
                    require(body.get("data"), "Agent list empty")
            if index is not None:
                require((WEB / "index.html").read_bytes() == index, "Unexpected web index")
                url_path = STATE / "site-url"
                if url_path.is_file():
                    url = url_path.read_text().strip()
                    require(url.startswith(("https://", "http://")), "Invalid site URL")
                    require(get(url) == index, "Served HTML does not match release")
            return
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            if time.monotonic() >= deadline:
                raise RuntimeError("Application or web health check failed") from None
            time.sleep(3)


def start(project):
    args = ["compose", "-p", project, "-f", "docker-compose.yml", "-f", "docker-compose.override.yml"]
    docker(*args, "config", "-q")
    docker(*args, "up", "-d", "--no-build", "--no-deps", "--pull", "never", "drawio-agent")


def rollback(version):
    require(VERSION.fullmatch(version), "Invalid rollback record")
    saved = STATE / version
    old = json.loads((saved / "previous.json").read_bytes())
    log("Restoring previous backend and frontend")
    atomic(STATE / "pending", version.encode())
    index = (saved / "index.html").read_bytes()
    atomic(WEB / "index.html", index, 0o644)
    atomic(APP / "docker-compose.override.yml", (saved / "override.yml").read_bytes())
    start(old["project"])
    wait_ready(old["image"], old["port"], index)
    atomic(STATE / "current", old["version"].encode())
    (STATE / "pending").unlink()
    log("ROLLBACK OK: " + old["image"])


def deploy(folder, meta):
    version = meta["version"]
    tag = "drawio-agent:" + version
    record = STATE / version
    require(not record.exists(), "Version already attempted; re-run all jobs for a new version")
    config = APP / "docker-compose.override.yml"
    index = WEB / "index.html"
    require(config.is_file() and index.is_file() and (WEB / "assets").is_dir()
            and not (WEB / "assets").is_symlink(), "Expected the existing production layout")
    project, old_tag = docker("inspect", "-f",
        '{{index .Config.Labels "com.docker.compose.project"}} {{.Config.Image}}', "drawio-agent").split()
    require(re.fullmatch("[a-z0-9][a-z0-9_-]*", project) and old_tag.startswith("drawio-agent:")
            and old_tag != tag, "Unexpected Compose project or image")
    previous = (STATE / "current").read_text() if (STATE / "current").exists() else ""
    if previous:
        require(old_tag == "drawio-agent:" + previous, "Production changed outside CD")
    port = int(docker("exec", "drawio-agent", "printenv", "SERVER_PORT"))
    override = config.read_bytes()
    updated = replace_image(override, old_tag, tag)
    old_index = index.read_bytes()
    wait_ready(old_tag, port, old_index, timeout=15)
    require(not docker("image", "ls", "-q", tag), "Tag already exists")
    require(docker("image", "inspect", "-f", "{{.Id}}", old_tag) ==
            docker("inspect", "-f", "{{.Image}}", "drawio-agent"), "Rollback image changed")
    files = web_files(folder / "drawio-web.zip")
    new_index = files.pop("index.html")
    archive = folder / "drawio-agent.tar.gz"
    validate_image(archive, tag)
    log("Importing " + tag)
    docker("image", "load", "-i", str(archive))
    layers = json.loads(docker("image", "inspect", "-f", "{{json .RootFS.Layers}}", tag))
    require(layers == meta["layers"], "Imported layers do not match tested image")
    # Vite files have content hashes. Preserve old assets for rollback and open tabs.
    for name, data in files.items():
        path = WEB / name
        require(not path.is_symlink(), "Asset symlink not allowed")
        if path.exists():
            require(path.read_bytes() == data, "Would overwrite an existing web asset")
        else:
            atomic(path, data, 0o644)
    record.mkdir(mode=0o700)
    (record / "index.html").write_bytes(old_index)
    (record / "override.yml").write_bytes(override)
    (record / "previous.json").write_text(json.dumps({
        "image": old_tag, "project": project, "port": port, "version": previous,
    }))
    atomic(STATE / "pending", version.encode())
    try:
        atomic(config, updated)
        start(project)
        wait_ready(tag, port)
        atomic(index, new_index, 0o644)
        wait_ready(tag, port, new_index, timeout=30)
        atomic(STATE / "current", version.encode())
        (STATE / "pending").unlink()
    except BaseException:
        rollback(version)
        raise


def main():
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = STATE / "pending"
        if pending.exists():
            rollback(pending.read_text())
            if len(sys.argv) == 1:
                raise RuntimeError("Recovered interrupted release. Run deployment again.")
            return
        if sys.argv[1:] == ["--rollback"]:
            rollback((STATE / "current").read_text())
            return
        require(len(sys.argv) == 1, "Invalid arguments")
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            folder = Path(temp)
            meta = receive(sys.stdin.buffer, folder)
            deploy(folder, meta)
            print("DEPLOYED " + meta["version"], flush=True)


def interrupted(signum, frame):
    raise RuntimeError("Deployment interrupted")


if __name__ == "__main__":
    signal.signal(signal.SIGHUP, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except Exception as exc:
        log("Deployment failed: " + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
        if (STATE / "pending").exists():
            log("Recovery pending. Check host services and run drawio-deploy --rollback as root.")
        sys.exit(1)
