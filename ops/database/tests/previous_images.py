"""Create test-only images of the pinned KEL-235 Linux executables, without a registry."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from compatibility import SERVERS


def package(repo, binary):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    program = repo / "target/debug" / binary
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subprocess.run(["strip", "-o", root / binary, program], check=True)
        libraries = subprocess.check_output(["ldd", program], text=True)
        for line in libraries.splitlines():
            path = line.split("=>")[-1].strip().split()[0]
            if path.startswith("/"):
                dest = root / path[1:]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
                dest.chmod(0o755)
        ca = Path("etc/ssl/certs/ca-certificates.crt")
        (root / ca).parent.mkdir(parents=True)
        shutil.copyfile(Path("/") / ca, root / ca)
        (root / "Dockerfile").write_text(f"""FROM scratch
LABEL org.opencontainers.image.revision="{revision}"
COPY . /
USER 65532:65532
ENTRYPOINT ["/{binary}"]
""")
        tag = f"{os.environ['KEL_PREVIOUS_IMAGES']}:{binary}"
        subprocess.run(["docker", "build", "--network=none", "--quiet", "-t", tag, tmp], check=True)
        print(tag, revision, flush=True)


if __name__ == "__main__":
    for service, (binary, _) in SERVERS.items():
        repo = Path(os.environ["KEL_BACKEND_ROOT"]) / service
        if service == "gateway":
            repo = Path(os.environ["KEL_PREVIOUS_GATEWAY"])
        subprocess.run(["cargo", "build", "--locked", "--bin", binary], cwd=repo, check=True)
        package(repo, binary)
