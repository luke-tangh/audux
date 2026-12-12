"""Check the Git index for private key names or PEM headers without printing key data."""

import subprocess
from pathlib import Path


def private_key_paths(root: Path) -> list[str]:
    names = (
        subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
        .decode()
        .split("\0")
    )
    flagged = {
        name
        for name in names
        if name.lower().endswith(("-private.pem", ".key", ".p12", ".pfx"))
        or Path(name).name.lower() in {"private.pem", "private_key.pem"}
    }
    result = subprocess.run(
        [
            "git",
            "grep",
            "--cached",
            "-lzE",
            "-e",
            "-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY-----",
        ],
        cwd=root,
        stdout=subprocess.PIPE,
        text=True,
    )
    if result.returncode not in (0, 1):
        result.check_returncode()
    flagged.update(filter(None, result.stdout.split("\0")))
    return sorted(flagged)


if __name__ == "__main__":
    findings = private_key_paths(Path(__file__).resolve().parents[1])
    if findings:
        raise SystemExit(
            "Possible private keys in the Git index:\n" + "\n".join(map(repr, findings))
        )
