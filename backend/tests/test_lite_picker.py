import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app.services import lite_picker
from app.services.errors import ServiceError


def test_linux_picker_requires_a_display_and_has_a_tk_fallback(monkeypatch):
    monkeypatch.setattr(lite_picker.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(lite_picker.shutil, "which", lambda name: f"/bin/{name}")
    assert not lite_picker.picker_available()
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    assert lite_picker._picker_command("folder")[0] == ["/bin/zenity", "--file-selection", "--directory"]
    assert "*.wav" in lite_picker._picker_command("audio")[0][-1]
    monkeypatch.setattr(lite_picker.shutil, "which", {"kdialog": "/bin/kdialog"}.get)
    assert "--getopenfilename" in lite_picker._picker_command("audio")[0]
    assert "--getexistingdirectory" in lite_picker._picker_command("folder")[0]
    monkeypatch.setattr(lite_picker.shutil, "which", {"wish": "/bin/wish"}.get)
    assert not lite_picker.picker_available()
    monkeypatch.setenv("DISPLAY", ":99")
    assert b"tk_chooseDirectory" in lite_picker._picker_command("folder")[1]
    assert b"tk_getOpenFile" in lite_picker._picker_command("audio")[1]


def test_windows_and_mac_commands_are_fixed_and_filter_audio():
    win = lite_picker._windows_command("powershell.exe", "audio")
    assert "-STA" in win and "-NoProfile" in win
    assert "OpenFileDialog" in win[-1]
    assert "FolderBrowserDialog" in lite_picker._windows_command("powershell.exe", "folder")[-1]
    mac = lite_picker._mac_command("/usr/bin/osascript", "audio")
    assert "choose file of type" in mac[-1] and "on error number -128" in mac[-1]
    assert "choose folder" in lite_picker._mac_command("/usr/bin/osascript", "folder")[-1]
    for extension in lite_picker.SUPPORTED_EXTS:
        assert f"*{extension}" in win[-1]
        assert f'"{extension[1:]}"' in mac[-1]


def test_picker_validates_result_and_releases_lock_after_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(lite_picker, "_picker_command", lambda kind: (["picker"], None))
    audio = tmp_path / "试音 1.WAV"
    audio.write_bytes(b"test")
    other = tmp_path / "private.txt"
    other.touch()
    dialog = AsyncMock(side_effect=[str(audio), str(tmp_path), None, str(other), "relative", OSError()])
    monkeypatch.setattr(lite_picker, "_run_dialog", dialog)
    connected = asyncio.Event().wait

    assert asyncio.run(lite_picker.pick_path("audio", connected)) == str(audio)
    assert asyncio.run(lite_picker.pick_path("folder", connected)) == str(tmp_path)
    assert asyncio.run(lite_picker.pick_path("audio", connected)) is None
    for error in ["lite.picker_invalid", "lite.picker_invalid", "lite.picker_unavailable"]:
        with pytest.raises(ServiceError) as caught:
            asyncio.run(lite_picker.pick_path("audio", connected))
        assert caught.value.code == error
        assert not lite_picker.picker_busy()


@pytest.mark.parametrize("disconnected", [True, False])
def test_abandoned_or_timed_out_dialog_is_terminated(monkeypatch, disconnected):
    async def wait_for_exit(_):
        await asyncio.Event().wait()

    child = Mock(returncode=None)
    child.communicate = wait_for_exit
    child.wait = AsyncMock()
    monkeypatch.setattr(lite_picker.asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    monkeypatch.setattr(lite_picker, "_picker_command", lambda kind: (["dialog"], None))
    monkeypatch.setattr(lite_picker, "_TIMEOUT", 2 if disconnected else 0.01)
    wait_for_disconnect = AsyncMock(return_value=None) if disconnected else asyncio.Event().wait
    request = lite_picker.pick_path("folder", wait_for_disconnect)
    if disconnected:
        assert asyncio.run(request) is None
    else:
        with pytest.raises(ServiceError, match="full path"):
            asyncio.run(request)
    child.kill.assert_called_once()
    child.wait.assert_awaited_once()
    assert not lite_picker.picker_busy()
