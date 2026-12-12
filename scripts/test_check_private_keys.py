import subprocess

from scripts.check_private_keys import private_key_paths


def test_guard_checks_index_not_worktree(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)

    git("init", "-q")
    (tmp_path / "public.pem").write_text("-----BEGIN PUBLIC KEY-----")
    git("add", "public.pem")
    assert private_key_paths(tmp_path) == []
    (tmp_path / "sensitive-private.pem").write_text("placeholder")
    for kind in ("", "OPENSSH ", "ENCRYPTED ", "RSA ", "EC "):
        (tmp_path / f"{kind.strip()}sample.txt").write_text(
            f"-----BEGIN {kind}PRIVATE KEY-----"
        )
    git("add", "--force", ".")
    (tmp_path / "sample.txt").write_text("changed after staging")
    assert private_key_paths(tmp_path) == [
        "ECsample.txt",
        "ENCRYPTEDsample.txt",
        "OPENSSHsample.txt",
        "RSAsample.txt",
        "sample.txt",
        "sensitive-private.pem",
    ]
