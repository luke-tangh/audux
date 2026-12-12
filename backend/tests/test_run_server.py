from unittest.mock import Mock

import run


def test_api_port_environment_accepts_atomic_ephemeral_binding(monkeypatch):
    monkeypatch.setenv(run.API_PORT_ENV, "0")
    assert run._api_port_from_env() == 0

    class Listener:
        def __init__(self):
            self.calls = []

        def setsockopt(self, *args):
            self.calls.append(("setsockopt", args))

        def bind(self, address):
            self.calls.append(("bind", address))

        def listen(self, backlog):
            self.calls.append(("listen", backlog))

        def close(self):
            self.calls.append(("close",))

    fake_listener = Listener()
    monkeypatch.setattr(run.socket, "socket", lambda *_: fake_listener)
    listener = run._bind_api_listener(0)

    assert listener is fake_listener
    assert ("bind", ("127.0.0.1", 0)) in fake_listener.calls
    assert ("listen", 2048) in fake_listener.calls
    assert ("close",) not in fake_listener.calls


def test_development_server_reports_the_bound_port(monkeypatch, capsys):
    listener = Mock()
    listener.getsockname.return_value = ("127.0.0.1", 49152)
    bind = Mock(return_value=listener)
    server = Mock()
    monkeypatch.setenv(run.API_PORT_ENV, "0")
    monkeypatch.setattr(run, "_bind_api_listener", bind)
    monkeypatch.setattr(run.uvicorn, "Server", lambda config: server)
    run.main()
    bind.assert_called_once_with(0)
    assert "http://127.0.0.1:49152" in capsys.readouterr().out
    server.run.assert_called_once_with(sockets=[listener])
    listener.close.assert_called_once()
