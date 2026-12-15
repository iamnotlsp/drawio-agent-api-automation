"""Build a local, immutable release from the running test container and app Git tree."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

WEB = "ai-agent-scaffold-web"
FILES = ("drawio-agent.tar.gz", "drawio-web.zip", "release.json")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def version_for(sha, run, attempt):
    if not (re.fullmatch("[0-9a-f]{40}", sha) and re.fullmatch("[0-9]+", run)
            and re.fullmatch("[0-9]+", attempt)):
        raise ValueError("Invalid commit or workflow run")
    return f"git-{sha}-{run}-{attempt}"


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def check_public(data):
    for key in ("DASHSCOPE_API_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY", "BAIDU_MCP_KEY"):
        value = os.getenv(key, "").strip()
        if value and value.encode() in data:
            raise ValueError("A runtime credential was found in the build")
    if re.search(rb"(?:sk-[a-zA-Z0-9_-]{22,}|[sp]k-lf-[\w-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)", data):
        raise ValueError("Credential-like content in release")


def build_web(app, sha, target):
    # The app repository tracks old dist, node_modules and TypeScript build caches.
    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory) / "sources.zip"
        subprocess.run(["git", "-C", str(app), "archive", "--format=zip", f"--output={archive}",
                        sha, "--", WEB, f":(exclude){WEB}/node_modules", f":(exclude){WEB}/dist",
                        f":(exclude){WEB}/*.tsbuildinfo", f":(exclude){WEB}/vite.config.js",
                        f":(exclude){WEB}/vite.config.d.ts"], check=True)
        with zipfile.ZipFile(archive) as source:
            if any(Path(p).name.startswith(".env") for p in source.namelist()):
                raise ValueError("Do not package frontend environment files")
            source.extractall(directory)
        root = Path(directory) / WEB
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm:
            raise RuntimeError("npm is missing")
        # Do not give npm/Vite the workflow's model, GitHub or tracing secrets.
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP",
            "LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOME", "NODE_EXTRA_CA_CERTS",
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NPM_CONFIG_REGISTRY"
        }}
        for args in (["ci", "--ignore-scripts", "--no-fund", "--no-audit", "--prefer-offline"],
                     ["run", "build", "--ignore-scripts"]):
            subprocess.run([npm, *args], cwd=root, env=env, check=True)
        dist = root / "dist"
        with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as z:
            for item in sorted(dist.rglob("*")):
                if item.is_dir():
                    continue
                name = item.relative_to(dist).as_posix()
                if item.is_symlink() or not (name == "index.html" or re.fullmatch(
                        r"assets/[\w.-]+\.(js|css|svg|png|webp|woff2?)", name)):
                    raise ValueError("Unexpected file in web build")
                data = item.read_bytes()
                check_public(data)
                z.writestr(name, data)
            if "index.html" not in z.namelist() or len(z.namelist()) < 2:
                raise ValueError("Incomplete web build")


def save_image(container, tag, target):
    if not re.fullmatch("[0-9a-f]{64}", container):
        raise ValueError("Invalid test container ID")
    image = output("docker", "inspect", "--type=container", "--format",
                   "{{if .State.Running}}{{.Image}}{{end}}", container)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise RuntimeError("The tested container is no longer running")
    info = json.loads(output("docker", "image", "inspect", image))[0]
    if (info["Os"], info["Architecture"]) != ("linux", "amd64"):
        raise ValueError("Expected linux/amd64")
    check_public(json.dumps(info["Config"]).encode())
    if any(re.search("PASSWORD|SECRET|TOKEN|API_KEY", e.split("=", 1)[0], re.I)
           for e in info["Config"].get("Env", [])):
        raise ValueError("Secrets must be injected at runtime")
    if output("docker", "image", "ls", "-q", tag):
        raise RuntimeError("Release tag already exists")
    subprocess.run(["docker", "image", "tag", image, tag], check=True)
    try:
        with subprocess.Popen(["docker", "image", "save", "--platform=linux/amd64", tag],
                              stdout=subprocess.PIPE) as proc:
            with gzip.open(target, "xb", compresslevel=3) as stream:
                shutil.copyfileobj(proc.stdout, stream, 1024 * 1024)
            if proc.wait():
                raise RuntimeError("docker save failed")
    finally:
        subprocess.run(["docker", "image", "rm", tag], check=True)
    return info["RootFS"]["Layers"]


def package(app, sha, container, root, version):
    if output("git", "-C", str(app), "rev-parse", "HEAD") != sha:
        raise ValueError("App checkout no longer matches the test commit")
    if not root.is_absolute() or root.resolve().is_relative_to(Path.cwd().resolve()):
        raise ValueError("Release root must be an absolute path outside the test checkout")
    dest = root / version
    if dest.exists():
        raise FileExistsError("This run already produced a release")
    root.mkdir(exist_ok=True, parents=True)
    jar = app / "ai-agent-scaffold-app/target/ai-agent-scaffold-app.jar"
    with zipfile.ZipFile(jar) as app_jar:
        for name in app_jar.namelist():
            if name.startswith("BOOT-INF/classes/"):
                check_public(app_jar.read(name))
    with tempfile.TemporaryDirectory(dir=root, prefix=".pack-") as work:
        staging = Path(work)
        build_web(app, sha, staging / FILES[1])
        layers = save_image(container, "drawio-agent:" + version, staging / FILES[0])
        metadata = {"commit": sha, "version": version, "layers": layers}
        (staging / FILES[2]).write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        sums = "".join(f"{digest(staging / f)}  {f}\n" for f in FILES)
        (staging / "SHA256SUMS").write_bytes(sums.encode())
        staging.rename(dest)
    return dest


if __name__ == "__main__":
    env = os.environ
    commit = env["DRAWIO_AGENT_SOURCE_SHA"]
    version = version_for(commit, env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"])
    path = package(Path(env["DRAWIO_AGENT_PROJECT_DIR"]), commit, env["TEST_CONTAINER"],
                   Path(env["RELEASE_ROOT"]), version)
    print(f"Packaged {path}")
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
        print(f"version={version}", file=f)
        print(f"digest={digest(path / 'SHA256SUMS')}", file=f)
        print(f"build_runner={env['RUNNER_NAME']}", file=f)
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
        print(f"### DrawIOAgent release\n\nTested commit \x60{commit}\x60\n\nLocal package \x60{path}\x60", file=f)
