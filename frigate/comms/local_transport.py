"""Transport for ZeroMQ sockets shared only by Frigate processes."""

import os

import zmq
from zmq.auth.thread import ThreadAuthenticator

_KEY_ENV = "FRIGATE_IPC_SECRET_KEY"
_DOMAIN = "frigate-local"


def initialize_local_transport() -> None:
    """Create a new transport identity for this Windows process tree."""
    if os.name == "nt":
        _, secret_key = zmq.curve_keypair()
        os.environ[_KEY_ENV] = secret_key.decode("ascii")


def local_endpoint(name: str, port_offset: int) -> str:
    """Choose the local endpoint for the current platform."""
    if os.name != "nt":
        return f"ipc:///tmp/cache/{name}"

    port = int(os.environ.get("FRIGATE_IPC_PORT_BASE", "58971")) + port_offset
    return f"tcp://127.0.0.1:{port}"


class _TrustedClients:
    def __init__(self, public_key: bytes) -> None:
        self.public_key = public_key

    def callback(self, domain: str, key: bytes) -> bool:
        """Accept the credentials inherited by Frigate worker processes."""
        return key == self.public_key


class LocalContext(zmq.Context):
    """Manage the authenticator for Windows local socket listeners."""

    _authenticator: ThreadAuthenticator | None = None

    def bind_local(self, socket: zmq.Socket, endpoint: str) -> None:
        """Bind an internal socket, securing Windows loopback traffic with CURVE."""
        if os.name == "nt":
            secret_key = os.environ[_KEY_ENV].encode("ascii")
            if self._authenticator is None:
                authenticator = ThreadAuthenticator(self)
                authenticator.configure_curve_callback(
                    _DOMAIN, _TrustedClients(zmq.curve_public(secret_key))
                )
                authenticator.start()
                self._authenticator = authenticator

            socket.curve_secretkey = secret_key
            socket.curve_server = True
            socket.zap_domain = _DOMAIN.encode("ascii")

        socket.bind(endpoint)

    def destroy(self, linger: int | None = None) -> None:
        """Stop authentication before closing the ZeroMQ context."""
        if self._authenticator is not None:
            self._authenticator.stop()
            self._authenticator = None
        super().destroy(linger=linger)


def connect_local(socket: zmq.Socket, endpoint: str) -> None:
    """Connect to an internal socket, verifying the Windows listener's identity."""
    if os.name == "nt":
        secret_key = os.environ[_KEY_ENV].encode("ascii")
        public_key = zmq.curve_public(secret_key)
        socket.curve_secretkey = secret_key
        socket.curve_publickey = public_key
        socket.curve_serverkey = public_key

    socket.connect(endpoint)
