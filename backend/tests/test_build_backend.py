import hashlib
import ssl
from pathlib import Path

import certifi
from app.platform_target import target_triple
import build_support
import build_browser_lite
import pytest


class TestBuildBackend:
    def test_rejects_stale_or_untrusted_ca_bundle(self, monkeypatch):
        bundle = Path(certifi.where()).read_bytes()
        build_support.validate_ca_bundle(bundle)
        with pytest.raises(RuntimeError, match="differs"):
            build_support.validate_ca_bundle(bundle + b"\n")

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=certifi.where())
        root = context.get_ca_certs(binary_form=True)[0]
        monkeypatch.setattr(
            build_support, "REVOKED_TRUST_ANCHOR", hashlib.sha256(root).hexdigest()
        )
        with pytest.raises(RuntimeError, match="Unsafe certifi"):
            build_support.validate_ca_bundle(bundle)

    def test_target_triple_rejects_intel_macos(self, monkeypatch):
        monkeypatch.setattr(build_support.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(build_support.platform, "machine", lambda: "x86_64")

        with pytest.raises(RuntimeError, match="Apple Silicon only"):
            target_triple()

    def test_command_collects_dynamic_app_imports(self):
        command = build_browser_lite.build_command("audux-lite")

        collected_modules = {
            command[index + 1]
            for index, argument in enumerate(command)
            if argument == "--collect-submodules"
        }
        assert "app" in collected_modules
        assert any(
            value.endswith(f"{build_support.os.pathsep}app/assets")
            for value in command
        )
        assert any(
            value.endswith(
                f"ThirdPartyNotices.txt{build_support.os.pathsep}app/assets/onnxruntime"
            )
            for value in command
        )
        assert command[-1] == "run_browser_lite.py"

        excluded_modules = {
            command[index + 1]
            for index, argument in enumerate(command)
            if argument == "--exclude-module"
        }
        assert excluded_modules == {
            "faster_whisper",
            "ctranslate2",
            "tokenizers",
            "av",
        }

    def test_lite_embeds_release_notice_assets(self, tmp_path):
        notices = tmp_path / "THIRD_PARTY_NOTICES.txt"
        command = build_browser_lite.build_command(
            "audux-lite",
            release_notices=notices,
        )

        assert (
            f"{notices}{build_support.os.pathsep}app/assets/licenses" in command
        )

    def test_browser_lite_embeds_frontend_and_excludes_asr(self):
        command = build_browser_lite.build_command("audux-lite")

        assert "--onefile" in command
        add_data_index = command.index("--add-data")
        assert command[add_data_index + 1].endswith(
            f"{build_browser_lite.os.pathsep}browser_frontend"
        )
        excluded_modules = {
            command[index + 1]
            for index, argument in enumerate(command)
            if argument == "--exclude-module"
        }
        assert excluded_modules == set(build_browser_lite.ASR_MODULES)
        assert command[-1] == "run_browser_lite.py"

    def test_browser_lite_uses_platform_executable_icon(self, monkeypatch):
        for system, icon_name in [
            ("Windows", "icon.ico"),
            ("Darwin", "icon.icns"),
        ]:
            monkeypatch.setattr(build_browser_lite.platform, "system", lambda: system)
            command = build_browser_lite.build_command("audux-lite")

            icon_index = command.index("--icon")
            assert command[icon_index + 1] == str(
                build_browser_lite.ICONS_DIR / icon_name
            )

    def test_browser_lite_skips_embedded_icon_on_linux(self, monkeypatch):
        monkeypatch.setattr(build_browser_lite.platform, "system", lambda: "Linux")
        command = build_browser_lite.build_command("audux-lite")

        assert "--icon" not in command
