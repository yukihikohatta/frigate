"""Facilitates communication over zmq proxy."""

import json
import threading
from typing import Generic, TypeVar

import zmq

from frigate.comms.local_transport import LocalContext, connect_local, local_endpoint
from frigate.const import FAST_QUEUE_TIMEOUT

SOCKET_PUB = local_endpoint("proxy_pub", 5)
SOCKET_SUB = local_endpoint("proxy_sub", 6)


class ZmqProxyRunner(threading.Thread):
    def __init__(self, context: LocalContext) -> None:
        super().__init__(name="detection_proxy")
        self.context = context

    def run(self) -> None:
        """Run the proxy."""
        incoming = self.context.socket(zmq.XSUB)
        self.context.bind_local(incoming, SOCKET_PUB)
        outgoing = self.context.socket(zmq.XPUB)
        self.context.bind_local(outgoing, SOCKET_SUB)

        # Blocking: This will unblock (via exception) when we destroy the context
        # The incoming and outgoing sockets will be closed automatically
        # when the context is destroyed as well.
        try:
            zmq.proxy(incoming, outgoing)
        except zmq.ZMQError:
            pass


class ZmqProxy:
    """Proxies video and audio detections."""

    def __init__(self) -> None:
        self.context = LocalContext()
        self.runner = ZmqProxyRunner(self.context)
        self.runner.start()

    def stop(self) -> None:
        # destroying the context will tell the proxy to stop
        self.context.destroy(linger=0)
        self.runner.join()


T = TypeVar("T")


class Publisher(Generic[T]):
    """Publishes messages."""

    topic_base: str = ""

    def __init__(self, topic: str = "") -> None:
        self.topic = f"{self.topic_base}{topic}"
        self.context = zmq.Context()
        self.socket = self.context.socket(zmq.PUB)
        connect_local(self.socket, SOCKET_PUB)

    def publish(self, payload: T, sub_topic: str = "") -> None:
        """Publish message."""
        self.socket.send_string(f"{self.topic}{sub_topic} {json.dumps(payload)}")

    def stop(self) -> None:
        self.socket.close(linger=0)
        self.context.destroy(linger=0)


class Subscriber(Generic[T]):
    """Receives messages."""

    topic_base: str = ""

    def __init__(self, topic: str = "") -> None:
        self.topic = f"{self.topic_base}{topic}"
        self.context = zmq.Context()
        self.socket = self.context.socket(zmq.SUB)
        self.socket.setsockopt_string(zmq.SUBSCRIBE, self.topic)
        connect_local(self.socket, SOCKET_SUB)

    def check_for_update(self, timeout: float | None = FAST_QUEUE_TIMEOUT) -> T | None:
        """Returns message or None if no update."""
        try:
            has_update, _, _ = zmq.select([self.socket], [], [], timeout)

            if has_update:
                parts = self.socket.recv_string(flags=zmq.NOBLOCK).split(maxsplit=1)
                return self._return_object(parts[0], json.loads(parts[1]))
        except zmq.ZMQError:
            pass

        return self._return_object("", None)

    def stop(self) -> None:
        self.socket.close(linger=0)
        self.context.destroy(linger=0)

    def _return_object(self, topic: str, payload: T | None) -> T | None:
        return payload
