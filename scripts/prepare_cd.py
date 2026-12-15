"""Create the one-time receiver installer outside the repository. Never bundle a private key."""
from pathlib import Path
import argparse
import hashlib
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]


def prepare(output):
    key = Path.home() / ".ssh" / "drawio_cd_ed25519"
    public = key.with_suffix(".pub")
    key.parent.mkdir(mode=0o700, exist_ok=True)
    if not key.exists() and not public.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-C", "drawio-cd",
                        "-f", str(key), "-N", ""], check=True)
    actual = subprocess.check_output(["ssh-keygen", "-y", "-P", "", "-f", str(key)])
    fields = public.read_bytes().strip().split()
    if len(fields) != 3 or fields[0] != b"ssh-ed25519" or fields[2] != b"drawio-cd" or actual.split()[:2] != fields[:2]:
        raise ValueError("Check dedicated SSH key pair; existing keys are never overwritten")
    if output.resolve().is_relative_to(ROOT):
        raise ValueError("Choose an installer output directory outside the repository")
    output.mkdir(exist_ok=True, parents=True)
    tar_path = output / "drawio-cd-install.tar.gz"
    with tarfile.open(tar_path, "w:gz") as archive:
        for source in (ROOT / "deployment/install.sh", ROOT / "deployment/activate.py", public):
            if source.is_symlink() or b"PRIVATE KEY" in source.read_bytes():
                raise ValueError("Unexpected installer input")
            archive.add(source, arcname=source.name, recursive=False)
    with tar_path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    print(f"Installer: {tar_path}\nSHA256: {checksum}")
    print(f"Private key stays local: {key}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("E:/DrawIOAgent-Releases/cd-setup"))
    prepare(parser.parse_args().output)
