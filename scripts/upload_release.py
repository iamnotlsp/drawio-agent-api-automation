"""Transfer a verified release over one host-pinned SSH connection."""
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from package_release import FILES, digest, version_for


def current_main(sha, token):
    import requests

    response = requests.get(
        "https://api.github.com/repos/iamnotlsp/DrawIOAgent/git/ref/heads/main",
        headers={"Authorization": "Bearer " + token, "Cache-Control": "no-cache"},
        timeout=20, allow_redirects=False,
    )
    response.raise_for_status()
    return response.json()["object"]["sha"] == sha


def verify_release(env):
    version = version_for(env["DRAWIO_AGENT_SOURCE_SHA"], env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"])
    if env["RUNNER_NAME"] != env["BUILD_RUNNER"] or env["RELEASE_VERSION"] != version:
        raise ValueError("Expected the build runner and the same run attempt. Re-run all jobs.")
    path = Path(env["RELEASE_ROOT"]) / version
    sums = path / "SHA256SUMS"
    if (not path.is_absolute() or digest(sums) != env["RELEASE_DIGEST"]
            or sums.read_bytes() != "".join(f"{digest(path / f)}  {f}\n" for f in FILES).encode()):
        raise ValueError("Local package checksum mismatch")
    return path


def ssh_command(env, folder):
    host, user = env["SERVER_HOST"], env["SERVER_USER"]
    port = int(env["SERVER_PORT"] or "22")
    if not (re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", host)
            and re.fullmatch(r"[a-z_][a-z0-9_-]*", user) and 0 < port < 65536):
        raise ValueError("Check deployment host, user and port")
    if not env["SERVER_KNOWN_HOSTS"].strip() or not env["SERVER_SSH_KEY"].strip():
        raise ValueError("Missing production SSH credentials")
    if os.name == "nt":
        sid = subprocess.check_output(["whoami.exe", "/user", "/fo", "csv", "/nh"])
        sid = re.search(rb"S-1-[0-9-]+", sid).group().decode()
        subprocess.run(["icacls.exe", str(folder), "/inheritance:r", "/grant:r",
                        f"*{sid}:(OI)(CI)F"], check=True, stdout=subprocess.DEVNULL)
    key, known = folder / "identity", folder / "known_hosts"
    for path, value in [(key, env["SERVER_SSH_KEY"]), (known, env["SERVER_KNOWN_HOSTS"])]:
        path.touch(mode=0o600, exist_ok=False)
        if os.name == "nt":
            # Python 3.13 temp directories can propagate an OWNER RIGHTS entry
            # which Windows OpenSSH rejects even if only the owner has access.
            subprocess.run(["icacls.exe", str(path), "/inheritance:r", "/grant:r",
                            f"*{sid}:F"], check=True, stdout=subprocess.DEVNULL)
        path.write_bytes((value.replace("\r", "").strip() + "\n").encode())
    return [
        "ssh", "-F", "none", "-T", "-i", str(key), "-p", str(port),
        "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
        "-o", "StrictHostKeyChecking=yes", "-o", "GlobalKnownHostsFile=none",
        "-o", f'UserKnownHostsFile="{known.as_posix()}"',
        f"{user}@{host}", "sudo -n /usr/local/sbin/drawio-deploy",
    ]


def send(path, stream):
    # Explicit allowlist: no working tree, .env, logs, Allure output or SSH credentials.
    with tarfile.open(fileobj=stream, mode="w|", bufsize=1024 * 1024) as archive:
        for name in ("SHA256SUMS", *FILES):
            archive.add(path / name, arcname=name, recursive=False)


def main():
    env = os.environ
    path = verify_release(env)
    if not current_main(env["DRAWIO_AGENT_SOURCE_SHA"], env["DRAWIO_READ_TOKEN"]):
        print("::notice::Newer DrawIOAgent main commit detected. Skipping this release.")
        return
    with tempfile.TemporaryDirectory() as folder:
        cmd = ssh_command(env, Path(folder))
        child_env = {k: v for k, v in env.items() if not k.startswith(("SERVER_", "DRAWIO_READ_"))}
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=child_env) as p:
            try:
                with p.stdin:
                    send(path, p.stdin)
            except BrokenPipeError:
                pass
            result = p.stdout.read().decode(errors="replace").strip()
            if p.wait() or result != f"DEPLOYED {path.name}":
                raise RuntimeError("Server did not confirm activation. Check its deployment status.")
    print(f"Deployment verified: {path.name}")


if __name__ == "__main__":
    main()
