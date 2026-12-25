"""A NATS server small enough for a test: the wire protocol on a real socket.

It speaks to the real nats-py client: INFO/CONNECT/PING, subscriptions, and
publishes with a reply subject, answered like JetStream answers them. What it
stored is in ``stored`` as ``(subject, msg_id, payload)``, every copy included.
"""
from __future__ import annotations

import json
import socket
import threading
import time


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Listener:
    """Accepts connections and never answers; ``clients`` are its sockets."""

    def __init__(self, port: int = 0) -> None:
        self._socket = socket.create_server(("127.0.0.1", port))
        self.port = self._socket.getsockname()[1]
        self.url = f"nats://127.0.0.1:{self.port}"
        self.clients: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._socket.accept()
            except OSError:
                return
            self.clients.append(client)
            threading.Thread(target=self._serve_quietly, args=(client,), daemon=True).start()

    def _serve_quietly(self, client: socket.socket) -> None:
        try:
            self.serve(client)
        except (OSError, ValueError):
            pass

    def serve(self, client: socket.socket) -> None:
        """Nothing: the client waits for the greeting."""

    def close(self) -> None:
        self._socket.close()
        for client in self.clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class NatsServer(Listener):
    def __init__(
        self, port: int = 0, *, ack: bool = True, ack_delay: float = 0,
        answer_stream_requests: bool = True,
    ) -> None:
        self.ack = ack
        self.ack_delay = ack_delay
        self.answer_stream_requests = answer_stream_requests
        self.stored: list[tuple[str, str, bytes]] = []
        super().__init__(port)

    def serve(self, client: socket.socket) -> None:
        subscriptions: dict[str, str] = {}
        client.sendall(b"INFO " + json.dumps({
            "server_id": "test", "version": "2.10.0", "proto": 1,
            "headers": True, "max_payload": 1_048_576,
        }).encode() + b"\r\n")
        stream = client.makefile("rb")
        while line := stream.readline():
            verb, *args = line.decode().split()
            if verb == "PING":
                client.sendall(b"PONG\r\n")
            elif verb == "SUB":
                subscriptions[args[0]] = args[-1]
            elif verb in ("PUB", "HPUB"):
                body = stream.read(int(args[-1]) + 2)[:-2]
                headers, payload = b"", body
                if verb == "HPUB":
                    headers, payload = body[: int(args[-2])], body[int(args[-2]):]
                # subject, reply (absent on a plain publish), sizes
                has_reply = len(args) == (4 if verb == "HPUB" else 3)
                if has_reply:
                    self._answer(client, subscriptions, args[0], args[1], headers, payload)

    def _answer(self, client, subscriptions, subject, reply, headers, payload) -> None:
        if subject.startswith("$JS.API."):
            if not self.answer_stream_requests:
                return
            answer = {"error": {"code": 400, "err_code": 10058, "description": "in use"}}
        else:
            msg_id = next(
                (h.split(b":", 1)[1].strip().decode() for h in headers.split(b"\r\n")
                 if h.lower().startswith(b"nats-msg-id:")), "",
            )
            duplicate = any(msg_id == seen for _, seen, _ in self.stored)
            self.stored.append((subject, msg_id, payload))
            if not self.ack:
                return
            time.sleep(self.ack_delay)
            answer = {"stream": "stapel-events", "seq": len(self.stored), "duplicate": duplicate}
        data = json.dumps(answer).encode()
        sid = next(s for pattern, s in subscriptions.items()
                   if reply.startswith(pattern.rstrip("*>")))
        client.sendall(f"MSG {reply} {sid} {len(data)}\r\n".encode() + data + b"\r\n")
