import threading
from queue import Empty, Queue

import pytest
from websockets.sync.server import serve

from home_camera.uploader import CloudError, WebSocketSender


def start_server(handler):
    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)


def test_sends_api_key_and_jpeg_frame():
    received: Queue = Queue()

    def handler(connection):
        received.put(connection.request.headers.get("X-API-Key"))
        received.put(connection.recv(timeout=5))

    server, port, thread = start_server(handler)
    sender = WebSocketSender(f"ws://127.0.0.1:{port}", "secret-key", open_timeout_seconds=5)
    try:
        sender.connect()
        sender.send(b"\xff\xd8fake-jpeg\xff\xd9")
        api_key = received.get(timeout=5)
        frame = received.get(timeout=5)
    finally:
        sender.close()
        stop_server(server, thread)

    assert api_key == "secret-key"
    assert frame == b"\xff\xd8fake-jpeg\xff\xd9"
    assert sender.connected is False


def test_send_without_connection_raises_cloud_error():
    sender = WebSocketSender("ws://127.0.0.1:1/ws/frames", "secret-key")

    with pytest.raises(CloudError):
        sender.send(b"frame")


def test_connect_to_closed_port_raises_cloud_error():
    sender = WebSocketSender("ws://127.0.0.1:1/ws/frames", "secret-key", open_timeout_seconds=1)

    with pytest.raises(CloudError):
        sender.connect()
